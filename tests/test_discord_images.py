import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest
from curl_cffi import CurlOpt
from curl_cffi.curl import CURL_WRITEFUNC_ERROR

from rss2discord.discord.images import (
    BrowserImpersonation,
    ContentCallback,
    DownloadedImage,
    ImageResponse,
    ProductImageDownloader,
)

IMAGE_URL = "https://www.anhoch.com/storage/media/product.jpg"
CATALOG_IMAGE_URL = "https://www.anhoch.com/images/product.jpg"


@dataclass(frozen=True, slots=True)
class StubImageResponse:
    chunks: tuple[bytes, ...]
    status_code: int = 200
    headers: Mapping[str, str] = field(
        default_factory=lambda: {"content-type": "image/jpeg"},
    )
    url: str = IMAGE_URL


@dataclass(frozen=True, slots=True)
class RecordingImageSession:
    response: StubImageResponse
    calls: list[tuple[str, str, int, bool, Mapping[CurlOpt, int]]] = field(
        default_factory=list,
    )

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
        self.calls.append((url, impersonate, timeout, allow_redirects, curl_options))
        for chunk in self.response.chunks:
            result = content_callback(chunk)
            if result == CURL_WRITEFUNC_ERROR:
                break
            assert result == len(chunk)
        return self.response


@dataclass(frozen=True, slots=True)
class SequenceImageSession:
    responses: list[StubImageResponse]
    calls: list[str] = field(default_factory=list)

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
        del impersonate, timeout, allow_redirects, curl_options
        self.calls.append(url)
        response = self.responses.pop(0)
        for chunk in response.chunks:
            result = content_callback(chunk)
            if result == CURL_WRITEFUNC_ERROR:
                break
            assert result == len(chunk)
        return response


def test_anhoch_image_downloader_returns_bounded_jpeg() -> None:
    # Given
    session = RecordingImageSession(
        StubImageResponse(chunks=(b"\xff\xd8\xffimage", b"-bytes")),
    )

    # When
    image = ProductImageDownloader(session, source="anhoch").download(IMAGE_URL)

    # Then
    assert image == DownloadedImage(
        filename="product-image.jpg",
        content_type="image/jpeg",
        content=b"\xff\xd8\xffimage-bytes",
    )
    assert session.calls == [
        (IMAGE_URL, "chrome", 30, False, {CurlOpt.TIMEOUT_MS: 30_000}),
    ]


def test_anhoch_image_downloader_accepts_catalog_image_path() -> None:
    # Given
    response = StubImageResponse(
        chunks=(b"\xff\xd8\xffimage",),
        url=CATALOG_IMAGE_URL,
    )
    session = RecordingImageSession(response)

    # When
    image = ProductImageDownloader(session, source="anhoch").download(
        CATALOG_IMAGE_URL,
    )

    # Then
    assert image is not None
    assert session.calls == [
        (CATALOG_IMAGE_URL, "chrome", 30, False, {CurlOpt.TIMEOUT_MS: 30_000}),
    ]


def test_anhoch_image_downloader_rejects_html_response() -> None:
    # Given
    response = StubImageResponse(
        chunks=(b"blocked",),
        headers={"Content-Type": "text/html"},
    )

    # When
    image = ProductImageDownloader(
        RecordingImageSession(response),
        source="anhoch",
    ).download(IMAGE_URL)

    # Then
    assert image is None


def test_anhoch_image_downloader_rejects_cross_origin_redirect() -> None:
    # Given
    response = StubImageResponse(
        chunks=(b"image",),
        url="https://example.test/product.jpg",
    )

    # When
    image = ProductImageDownloader(
        RecordingImageSession(response),
        source="anhoch",
    ).download(IMAGE_URL)

    # Then
    assert image is None


def test_anhoch_image_downloader_rejects_oversized_content() -> None:
    # Given
    response = StubImageResponse(
        chunks=(b"",),
        headers={"Content-Type": "image/jpeg", "Content-Length": "8388609"},
    )

    # When
    image = ProductImageDownloader(
        RecordingImageSession(response),
        source="anhoch",
    ).download(IMAGE_URL)

    # Then
    assert image is None


def test_anhoch_image_downloader_aborts_unknown_length_oversize() -> None:
    # Given
    response = StubImageResponse(chunks=(b"x" * (8 * 1024 * 1024 + 1),))

    # When
    image = ProductImageDownloader(
        RecordingImageSession(response),
        source="anhoch",
    ).download(IMAGE_URL)

    # Then
    assert image is None


def test_anhoch_image_downloader_does_not_request_untrusted_url() -> None:
    # Given
    session = RecordingImageSession(StubImageResponse(chunks=(b"image",)))

    # When
    image = ProductImageDownloader(session, source="anhoch").download(
        "https://example.test/storage/media/product.jpg",
    )

    # Then
    assert image is None
    assert session.calls == []


def test_anhoch_image_downloader_does_not_request_ddstore_url() -> None:
    # Given
    session = RecordingImageSession(StubImageResponse(chunks=(b"image",)))

    # When
    image = ProductImageDownloader(session, source="anhoch").download(
        "https://ddstore.mk/media/catalog/product/product.jpg",
    )

    # Then
    assert image is None
    assert session.calls == []


def test_anhoch_image_downloader_follows_same_origin_redirect() -> None:
    # Given
    redirected_url = "https://www.anhoch.com/storage/media/redirected.jpg"
    session = SequenceImageSession(
        responses=[
            StubImageResponse(
                chunks=(),
                status_code=302,
                headers={"Location": "/storage/media/redirected.jpg"},
            ),
            StubImageResponse(chunks=(b"\xff\xd8\xffimage",), url=redirected_url),
        ],
    )

    # When
    image = ProductImageDownloader(session, source="anhoch").download(IMAGE_URL)

    # Then
    assert image is not None
    assert session.calls == [IMAGE_URL, redirected_url]


def test_anhoch_image_downloader_rejects_cross_provider_redirect() -> None:
    # Given
    ddstore_image_url = "https://ddstore.mk/media/catalog/product/product.jpg"
    session = SequenceImageSession(
        responses=[
            StubImageResponse(
                chunks=(),
                status_code=302,
                headers={"Location": ddstore_image_url},
            ),
            StubImageResponse(
                chunks=(b"\xff\xd8\xffimage",),
                url=ddstore_image_url,
            ),
        ],
    )

    # When
    image = ProductImageDownloader(session, source="anhoch").download(IMAGE_URL)

    # Then
    assert image is None
    assert session.calls == [IMAGE_URL]


def test_anhoch_image_downloader_rejects_alternate_port_before_request() -> None:
    # Given
    session = RecordingImageSession(StubImageResponse(chunks=(b"image",)))

    # When
    image = ProductImageDownloader(session, source="anhoch").download(
        "https://www.anhoch.com:444/storage/media/product.jpg",
    )

    # Then
    assert image is None
    assert session.calls == []


def test_anhoch_image_downloader_rejects_encoded_traversal_before_request() -> None:
    # Given
    session = RecordingImageSession(StubImageResponse(chunks=(b"image",)))

    # When
    image = ProductImageDownloader(session, source="anhoch").download(
        "https://www.anhoch.com/storage/media/%2e%2e/admin",
    )

    # Then
    assert image is None
    assert session.calls == []


@pytest.mark.parametrize(
    ("content", "content_type", "filename"),
    [
        (b"\xff\xd8\xff\xe0photo", "image/jpeg", "product-image.jpg"),
        (b"\x89PNG\r\n\x1a\nphoto", "image/png", "product-image.png"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp", "product-image.webp"),
        (b"GIF89aphoto", "image/gif", "product-image.gif"),
    ],
)
@pytest.mark.parametrize("label", ["image/png", "image/jpeg"])
def test_an_image_is_named_after_its_content_not_its_label(
    label: str,
    content: bytes,
    content_type: str,
    filename: str,
) -> None:
    # Given
    session = RecordingImageSession(
        StubImageResponse(chunks=(content,), headers={"Content-Type": label}),
    )

    # When
    image = ProductImageDownloader(session, source="anhoch").download(IMAGE_URL)

    # Then
    assert image == DownloadedImage(filename, content_type, content)


def test_anhoch_image_downloader_rejects_content_that_is_not_an_image() -> None:
    # Given
    session = RecordingImageSession(StubImageResponse(chunks=(b"not-a-jpeg",)))

    # When
    image = ProductImageDownloader(session, source="anhoch").download(IMAGE_URL)

    # Then
    assert image is None


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (
            StubImageResponse(
                chunks=(b"blocked",),
                headers={"Content-Type": "text/html"},
            ),
            "content type text/html",
        ),
        (
            StubImageResponse(
                chunks=(b"x",),
                headers={"Content-Type": "text/html\u202e<script>" + "a" * 100},
            ),
            "content type text/htmlscript" + "a" * 49,
        ),
        (StubImageResponse(chunks=(b"",), status_code=404), "HTTP 404"),
        (
            StubImageResponse(chunks=(b"not-a-jpeg",)),
            "not an image (image/jpeg, 10 bytes, starts 6e6f742d612d6a706567)",
        ),
    ],
)
def test_unavailable_image_logs_its_host_and_reason(
    caplog: pytest.LogCaptureFixture,
    response: StubImageResponse,
    reason: str,
) -> None:
    # Given
    caplog.set_level(logging.INFO, logger="rss2discord.discord.images")

    # When
    image = ProductImageDownloader(
        RecordingImageSession(response),
        source="anhoch",
    ).download(IMAGE_URL)

    # Then
    assert image is None
    assert caplog.messages == [
        f"Product image unavailable host=www.anhoch.com reason={reason}",
    ]
