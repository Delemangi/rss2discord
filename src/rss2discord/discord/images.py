import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Final, Literal, Protocol, final
from urllib.parse import urljoin, urlsplit

from curl_cffi import CurlOpt
from curl_cffi import requests as curl_requests
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from rss2discord.discord.image_retries import (
    ImageRetryBudget,
    RetrySleep,
    is_retryable_image_request_error,
)
from rss2discord.discord.image_urls import ImageSource, canonical_product_image_url

logger = logging.getLogger(__name__)
_UNLOGGABLE: Final = re.compile(r"[^\w/.+-]", re.ASCII)
MAX_LOGGED_VALUE_CHARACTERS: Final = 64

MAX_IMAGE_BYTES: Final = 8 * 1024 * 1024
MAX_IMAGE_REDIRECTS: Final = 3
IMAGE_EXTENSIONS: Final[Mapping[str, str]] = {
    "image/gif": "gif",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}
IMAGE_SIGNATURES: Final[Mapping[str, tuple[bytes, ...]]] = {
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
}
type BrowserImpersonation = Literal["chrome"]
type ContentCallback = Callable[[bytes], int]


@dataclass(frozen=True, slots=True)
class DownloadedImage:
    filename: str
    content_type: str
    content: bytes


class ImageResponse(Protocol):
    @property
    def status_code(self) -> int: ...

    @property
    def headers(self) -> Mapping[str, str]: ...

    @property
    def url(self) -> str: ...


class ImageSession(Protocol):
    def get(
        self,
        url: str,
        *,
        impersonate: BrowserImpersonation,
        timeout: int,
        allow_redirects: bool,
        content_callback: ContentCallback,
        curl_options: Mapping[CurlOpt, int],
    ) -> ImageResponse: ...


class ImageDownloader(Protocol):
    def download(self, url: str) -> DownloadedImage | None: ...


class _ImageUnavailableError(Exception):
    """Why one product image could not be used, for the delivery log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _BoundedImageContent:
    """Accumulate response bytes within one download-wide size boundary."""

    def __init__(self) -> None:
        self.content = bytearray()
        self.exceeded_limit = False
        self._remaining_bytes = MAX_IMAGE_BYTES

    def start_response(self) -> None:
        self.content.clear()
        self.exceeded_limit = False

    def write(self, chunk: bytes) -> int:
        if len(chunk) > self._remaining_bytes:
            self.exceeded_limit = True
            return CURL_WRITEFUNC_ERROR
        self._remaining_bytes -= len(chunk)
        self.content.extend(chunk)
        return len(chunk)


class _CurlCffiImageResponse:
    def __init__(self, response: curl_requests.Response) -> None:
        self._response = response

    @property
    def status_code(self) -> int:
        return self._response.status_code

    @property
    def headers(self) -> Mapping[str, str]:
        return {
            name: value
            for name, value in self._response.headers.items()
            if value is not None
        }

    @property
    def url(self) -> str:
        return self._response.url


class _CurlCffiImageSession:
    def get(
        self,
        url: str,
        *,
        impersonate: BrowserImpersonation,
        timeout: int,
        allow_redirects: bool,
        content_callback: ContentCallback,
        curl_options: Mapping[CurlOpt, int],
    ) -> ImageResponse:
        return _CurlCffiImageResponse(
            curl_requests.get(
                url,
                impersonate=impersonate,
                timeout=timeout,
                allow_redirects=allow_redirects,
                content_callback=content_callback,
                curl_options=dict(curl_options),
            ),
        )


@final
class ProductImageDownloader:
    def __init__(
        self,
        session: ImageSession | None = None,
        sleep: RetrySleep | None = None,
        monotonic_clock: Callable[[], float] = monotonic,
        *,
        source: ImageSource,
    ) -> None:
        self._session: ImageSession = (
            session if session is not None else _CurlCffiImageSession()
        )
        self._sleep = sleep
        self._monotonic = monotonic_clock
        self._source: ImageSource = source

    def download(self, url: str) -> DownloadedImage | None:
        try:
            return self._download(url)
        except _ImageUnavailableError as error:
            # The host and reason explain a missing thumbnail without logging
            # the full product URL.
            logger.info(
                "Product image unavailable host=%s reason=%s",
                _host(url),
                error.reason,
            )
            return None

    def _download(self, url: str) -> DownloadedImage:
        current_url = canonical_product_image_url(url, self._source)
        if current_url is None:
            raise _ImageUnavailableError("unsupported URL")

        retry_budget = ImageRetryBudget(self._sleep, self._monotonic)
        response_content = _BoundedImageContent()
        redirects_remaining = MAX_IMAGE_REDIRECTS
        while True:
            response, content = self._request_current_url(
                current_url,
                retry_budget,
                response_content,
            )
            if response.status_code in {408, 429} or 500 <= response.status_code < 600:
                retry_after = _header(response.headers, "retry-after")
                if not retry_budget.wait_for_retry(retry_after):
                    raise _ImageUnavailableError(f"HTTP {response.status_code}")
                continue
            if not 300 <= response.status_code < 400:
                return _read_image(response, content, self._source)
            redirected_url = self._redirected_image_url(
                response,
                current_url,
                redirects_remaining,
            )
            if redirected_url is None:
                raise _ImageUnavailableError(f"redirect HTTP {response.status_code}")
            current_url = redirected_url
            redirects_remaining -= 1

    def _redirected_image_url(
        self,
        response: ImageResponse,
        current_url: str,
        redirects_remaining: int,
    ) -> str | None:
        if redirects_remaining == 0:
            return None
        location = _header(response.headers, "location")
        if location is None:
            return None
        try:
            redirected_url = urljoin(current_url, location)
        except ValueError:
            return None
        return canonical_product_image_url(redirected_url, self._source)

    def _request_current_url(
        self,
        current_url: str,
        retry_budget: ImageRetryBudget,
        content: _BoundedImageContent,
    ) -> tuple[ImageResponse, bytes]:
        while True:
            timeout_ms = retry_budget.transfer_timeout_ms()
            if timeout_ms is None:
                raise _ImageUnavailableError("timed out")
            content.start_response()
            try:
                response = self._session.get(
                    current_url,
                    impersonate="chrome",
                    timeout=30,
                    allow_redirects=False,
                    content_callback=content.write,
                    curl_options={CurlOpt.TIMEOUT_MS: timeout_ms},
                )
            except curl_requests.RequestsError as error:
                if content.exceeded_limit:
                    raise _ImageUnavailableError("too large") from None
                if (
                    not is_retryable_image_request_error(error)
                    or not retry_budget.wait_for_retry()
                ):
                    raise _ImageUnavailableError(type(error).__name__) from None
                continue
            if not retry_budget.has_time_remaining():
                raise _ImageUnavailableError("timed out")
            if content.exceeded_limit:
                raise _ImageUnavailableError("too large")
            if canonical_product_image_url(response.url, self._source) != current_url:
                raise _ImageUnavailableError("unexpected final URL")
            return response, bytes(content.content)


def _read_image(
    response: ImageResponse,
    content: bytes,
    source: ImageSource,
) -> DownloadedImage:
    if response.status_code != 200:
        raise _ImageUnavailableError(f"HTTP {response.status_code}")
    if canonical_product_image_url(response.url, source) is None:
        raise _ImageUnavailableError("unexpected final URL")
    content_type = (
        (_header(response.headers, "content-type") or "").partition(";")[0].lower()
    )
    if content_type not in IMAGE_EXTENSIONS:
        raise _ImageUnavailableError(f"content type {_loggable(content_type)}")
    declared_length = _header(response.headers, "content-length")
    if declared_length is not None:
        try:
            too_large = int(declared_length) > MAX_IMAGE_BYTES
        except ValueError:
            raise _ImageUnavailableError("invalid content length") from None
        if too_large:
            raise _ImageUnavailableError("too large")

    if not content:
        raise _ImageUnavailableError("empty body")
    # Some shops label a JPEG as PNG, so the content decides the format.
    actual_type = _image_type(content)
    if actual_type is None:
        raise _ImageUnavailableError(
            f"not an image ({content_type}, {len(content)} bytes, "
            f"starts {content[:12].hex()})",
        )
    return DownloadedImage(
        filename=f"product-image.{IMAGE_EXTENSIONS[actual_type]}",
        content_type=actual_type,
        content=content,
    )


def _image_type(content: bytes) -> str | None:
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    return next(
        (
            content_type
            for content_type, signatures in IMAGE_SIGNATURES.items()
            if content.startswith(signatures)
        ),
        None,
    )


def _loggable(value: str) -> str:
    """Bound a server-chosen value before it reaches the log."""
    return _UNLOGGABLE.sub("", value)[:MAX_LOGGED_VALUE_CHARACTERS] or "missing"


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or "unknown"
    except ValueError:
        return "unknown"


def _header(headers: Mapping[str, str], name: str) -> str | None:
    folded_name = name.casefold()
    return next(
        (value for key, value in headers.items() if key.casefold() == folded_name),
        None,
    )
