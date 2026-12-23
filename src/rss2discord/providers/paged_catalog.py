"""Read a shop listing that is split into numbered HTML pages."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from rss2discord.fetch_errors import FeedFetchError
from rss2discord.providers.catalog_dedupe import append_unique_products
from rss2discord.transports.paced_scan import PacedScan


@dataclass(frozen=True, slots=True)
class PagedCatalog[ProductT]:
    """How one shop numbers, parses and identifies its listing pages."""

    label: str
    page_url: Callable[[str, int], str]
    parse_products: Callable[[str], Iterable[ProductT]]
    product_id: Callable[[ProductT], str]
    max_products: int
    page_delay: float

    def read(
        self,
        scan: PacedScan,
        base_url: str,
        *,
        max_pages: int,
    ) -> tuple[ProductT, ...]:
        """Return each product once, reading pages until one adds nothing new."""
        products: list[ProductT] = []
        seen: dict[str, ProductT] = {}
        for page_number in range(1, max_pages + 1):
            if page_number > 1:
                scan.pause(self.page_delay)
            try:
                content = scan.fetch(self.page_url(base_url, page_number))
            except FeedFetchError as error:
                # Some shops redirect to page one after the last page.
                if page_number > 1 and error.cause_type == "InvalidRedirect":
                    break
                raise
            known_products = len(products)
            append_unique_products(
                products,
                seen,
                self.parse_products(content.decode("utf-8", errors="replace")),
                key=self.product_id,
                label=self.label,
                mode="keep_first",
            )
            if len(products) > self.max_products:
                raise FeedFetchError(self.label, "ProductLimitExceeded")
            # Others repeat the last page, so a page without new products ends
            # the listing just like an empty one.
            if len(products) == known_products:
                break
        return tuple(products)
