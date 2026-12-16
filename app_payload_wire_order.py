"""Group comparable JSON object members within the gzip sliding window."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

_T = TypeVar("_T")
_LISTS = ("fees", "features", "facts", "eligibility", "constraints")


def grouped_products(products: Mapping[str, _T], details: Mapping[str, Any]) -> dict[str, _T]:
    """Reorder only the product map. Preserve every row, pointer and array index.

    Adjacent products from the same brand and category often share long blocks
    of text. Group similar disclosure sizes together without another JSON pass
    over the full document. Neither grouping label is an offer identifier.
    """
    def order(key: str) -> tuple[str, str, int, str]:
        detail = details.get(key)
        data = detail if isinstance(detail, Mapping) else {}
        identity = data.get("displayIdentity")

        def label(name: str) -> str:
            value = identity.get(name) if isinstance(identity, Mapping) else None
            return value if isinstance(value, str) else ""

        entry = products[key]
        size = len(entry) if isinstance(entry, str) else sum(
            len(data[field]) for field in _LISTS if isinstance(data.get(field), list)
        )
        return label("provider"), label("productCategory"), size, key

    return {key: products[key] for key in sorted(products, key=order)}
