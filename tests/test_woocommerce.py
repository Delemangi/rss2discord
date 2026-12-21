from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import JsonValue, ValidationError

from rss2discord.models import SourceMetric
from rss2discord.providers.woocommerce import http as woocommerce_http
from rss2discord.providers.woocommerce import models as woocommerce_models
from rss2discord.providers.woocommerce.models import (
    MAX_WOOCOMMERCE_IMAGES_PER_PRODUCT,
    WooCommerceProduct,
)
from rss2discord.providers.woocommerce.strategy import (
    WooCommerceStrategy,
    woocommerce_product_metrics,
)
from rss2discord.transports import FeedFetchError
from tests.woocommerce_helpers import (
    CATEGORY_URL,
    SHOP_URL,
    RecordingGet,
    StubResponse,
    categories_payload,
    category_payload,
    product_payload,
    products_payload,
)


def test_woocommerce_variable_product_reports_variable_pricing() -> None:
    payload = product_payload(2)
    payload["type"] = "variable"
    product = WooCommerceProduct.model_validate(payload)

    metrics = woocommerce_product_metrics(product)

    assert SourceMetric("Pricing", "Variable") in metrics


def test_woocommerce_strategy_fetches_latest_products_oldest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    get = RecordingGet(
        [
            StubResponse(
                products_payload([product_payload(3), product_payload(2)]),
                headers={"X-WP-Total": "2", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)
    strategy = WooCommerceStrategy()

    # When
    entries, source_title = strategy.fetch_entries(SHOP_URL)
    data = strategy.get_entry_data(entries[0])

    # Then
    assert source_title == "WooCommerce"
    assert strategy.seed_existing_on_first_fetch
    assert strategy.require_entries_for_initialization
    assert [strategy.get_entry_id(entry) for entry in entries] == ["2", "3"]
    assert data.title == "Product 2 – Gaming"
    assert data.link == "https://technosapien.mk/product/product-2/"
    assert data.timestamp is not None
    assert data.image_url == (
        "https://technosapien.mk/wp-content/uploads/product-2-300x300.jpg"
    )
    assert data.categories == ("Графички Карти",)
    assert data.source_metrics == (
        SourceMetric("Price", "1.499 ден."),
        SourceMetric("Original", "1.999 ден."),
        SourceMetric("Stock", "In stock"),
        SourceMetric("SKU", "SKU-2"),
    )
    query = parse_qs(urlsplit(get.urls[0]).query)
    assert query["per_page"] == ["30"]
    assert query["orderby"] == ["date"]
    assert query["order"] == ["desc"]
    assert query["_fields"] == [
        "id,name,permalink,sku,prices,images,categories,is_in_stock,type",
    ]


def test_woocommerce_strategy_resolves_category_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    get = RecordingGet(
        [
            StubResponse(
                categories_payload(
                    [category_payload(100, "SSD/HDD", "ssd-hdd")],
                ),
            ),
            StubResponse(
                products_payload([product_payload(1)]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    # When
    entries, _source_title = WooCommerceStrategy().fetch_entries(CATEGORY_URL)

    # Then
    assert len(entries) == 1
    query = parse_qs(urlsplit(get.urls[1]).query)
    assert query["category"] == ["100"]


def test_woocommerce_strategy_resolves_kategori_category_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    get = RecordingGet(
        [
            StubResponse(
                categories_payload(
                    [category_payload(100, "Rrjete dhe Wi-Fi", "network")],
                ),
            ),
            StubResponse(
                products_payload([product_payload(1)]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    # When
    entries, _source_title = WooCommerceStrategy().fetch_entries(
        "https://technosapien.mk/kategori/network",
    )

    # Then
    assert len(entries) == 1
    query = parse_qs(urlsplit(get.urls[1]).query)
    assert query["category"] == ["100"]


def test_woocommerce_strategy_skips_zero_price_products(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given
    get = RecordingGet(
        [
            StubResponse(
                products_payload(
                    [
                        product_payload(1),
                        product_payload(2, price="0", regular_price="0"),
                    ],
                ),
                headers={"X-WP-Total": "2", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    # When
    entries, _source_title = WooCommerceStrategy().fetch_entries(SHOP_URL)

    # Then
    assert [entry.product.id for entry in entries] == [1]


@pytest.mark.parametrize(
    "url",
    [
        "http://technosapien.mk/",
        "https://user:pass@technosapien.mk/",
        "https://technosapien.mk/product/product-1/",
        "https://technosapien.mk/?query=1",
        "https://127.0.0.1/",
        "https://localhost/",
    ],
)
def test_woocommerce_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(FeedFetchError, match="InvalidUrl"):
        WooCommerceStrategy().fetch_entries(url)


def test_woocommerce_rejects_non_first_party_product_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get = RecordingGet(
        [
            StubResponse(
                products_payload([product_payload(1, host="evil.example")]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    with pytest.raises(FeedFetchError, match="InvalidProductUrl"):
        WooCommerceStrategy().fetch_entries(SHOP_URL)


def test_woocommerce_accepts_a_custom_product_permalink_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = product_payload(
        1,
        permalink="https://technosapien.mk/shop-2/product-1/",
    )
    get = RecordingGet(
        [
            StubResponse(
                products_payload([payload]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    entries, _ = WooCommerceStrategy().fetch_entries(SHOP_URL)

    assert entries[0].product.permalink == "https://technosapien.mk/shop-2/product-1/"


def test_woocommerce_accepts_a_product_with_seventeen_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    images: list[dict[str, JsonValue]] = [
        {
            "id": index,
            "src": f"https://technosapien.mk/wp-content/uploads/image-{index}.jpg",
            "thumbnail": "",
        }
        for index in range(17)
    ]
    payload = product_payload(1, images=images)
    get = RecordingGet(
        [
            StubResponse(
                products_payload([payload]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    entries, _ = WooCommerceStrategy().fetch_entries(SHOP_URL)

    assert len(entries[0].product.images) == 17


def test_woocommerce_rejects_a_same_host_root_product_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = product_payload(1, permalink="https://technosapien.mk/")
    get = RecordingGet(
        [
            StubResponse(
                products_payload([payload]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    with pytest.raises(FeedFetchError, match="InvalidProductUrl"):
        WooCommerceStrategy().fetch_entries(SHOP_URL)


def test_woocommerce_truncates_images_beyond_the_limit() -> None:
    images: list[dict[str, JsonValue]] = [
        {"id": index, "src": "", "thumbnail": ""} for index in range(25)
    ]
    payload = product_payload(1, images=images)

    product = WooCommerceProduct.model_validate(payload)

    assert len(product.images) == MAX_WOOCOMMERCE_IMAGES_PER_PRODUCT


def test_woocommerce_accepts_images_encoded_as_an_object(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = "https://technosapien.mk/wp-content/uploads/image.jpg"
    payload = product_payload(1)
    payload["images"] = {"0": {"id": 1, "src": src, "thumbnail": ""}}
    get = RecordingGet(
        [
            StubResponse(
                products_payload([payload]),
                headers={"X-WP-Total": "1", "X-WP-TotalPages": "1"},
            ),
        ],
    )
    monkeypatch.setattr(woocommerce_http.requests, "get", get)

    entries, _ = WooCommerceStrategy().fetch_entries(SHOP_URL)

    assert [image.src for image in entries[0].product.images] == [src]


def test_woocommerce_rejects_regular_price_below_current_price() -> None:
    with pytest.raises(ValidationError):
        WooCommerceProduct.model_validate(
            product_payload(1, price="200000", regular_price="100000"),
        )


@pytest.mark.parametrize(
    ("url", "accepted"),
    [
        ("https://goblingames.mk/wp-content/uploads/a.jpg", True),
        ("https://goblingames.mk/wp/wp-content/uploads/2026/12/a-150x150.jpg", True),
        ("https://goblingames.mk/a/b/wp-content/uploads/a.jpg", False),
        ("https://goblingames.mk/wp/../wp-content/uploads/a.jpg", False),
        ("https://goblingames.mk/wp/wp-content/themes/a.jpg", False),
        ("https://cdn.example/wp/wp-content/uploads/a.jpg", False),
        ("http://goblingames.mk/wp/wp-content/uploads/a.jpg", False),
    ],
)
def test_woocommerce_accepts_uploads_under_one_wordpress_subdirectory(
    url: str,
    accepted: bool,
) -> None:
    assert woocommerce_models._is_first_party_upload(url, "goblingames.mk") is accepted
