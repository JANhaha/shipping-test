"""Collect spot quotes independently of Baltic map availability."""
import json
from pathlib import Path
import re

from data.attachment_visualization import (
    build_route_market_snapshot,
    get_latest_available_shipping_source_message,
)

RENTALS_FILE = Path(__file__).resolve().parents[1] / "docs" / "data" / "route_rentals.json"
SPOT_GROUPS = ("Capesize", "Panamax", "Supramax", "Handysize")
ROUTE_CODE = re.compile(r"(?:C|P|S|HS)\d{1,2}[A-Z]?(?:_\d{2,3})?")


def get_route_rentals(cache_path=RENTALS_FILE):
    quotes = build_route_market_snapshot(limit=300)
    source = get_latest_available_shipping_source_message() or {}
    # A new email without usable quotes must not re-date a previous issue.
    latest = source.get("received_at")
    routes = {
        code: quote for code, quote in quotes.items()
        if ROUTE_CODE.fullmatch(code)
        and quote.get("source_report") in SPOT_GROUPS
        and quote.get("received_at") == latest
        and latest
    }
    if not routes:
        try:
            previous = json.loads(cache_path.read_text(encoding="utf-8"))
            if previous.get("routes"):
                return {**previous, "fallback": True}
        except (OSError, ValueError):
            pass
        return {"routes": {}, "source_message": {}, "fallback": True}
    return {
        "routes": routes,
        "source_message": {"received_at": latest},
        "fallback": False,
    }
