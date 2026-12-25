import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import requests

from data.map_data_service import BalticMapDataService
from data.route_rentals import get_route_rentals


RECEIVED = "2026-12-24T10:02:04+08:00"
QUOTE = {
    "code": "S15", "value": "18,157", "change": "-179",
    "source_report": "Supramax", "received_at": RECEIVED,
}
RENTALS = {"routes": {"S15": QUOTE}, "source_message": {"received_at": RECEIVED}, "fallback": False}


class RentalTests(unittest.TestCase):
    @patch("data.route_rentals.get_latest_available_shipping_source_message", return_value=RENTALS["source_message"])
    @patch("data.route_rentals.build_route_market_snapshot")
    def test_quotes_need_no_map_and_exclude_futures(self, quotes, source):
        quotes.return_value = {
            "S15": QUOTE,
            "P4": dict(QUOTE, source_report="Dry FFA"),
            "Q2": dict(QUOTE, source_report="Dry FFA"),
        }
        with patch("requests.Session.get", side_effect=AssertionError("Unexpected map request")):
            self.assertEqual(get_route_rentals(), RENTALS)

    @patch("data.route_rentals.get_latest_available_shipping_source_message", return_value={"received_at": "2026-12-25T10:00:00+08:00"})
    @patch("data.route_rentals.build_route_market_snapshot", return_value=RENTALS["routes"])
    def test_unusable_new_email_does_not_redate_cache(self, quotes, source):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "route_rentals.json"
            self.assertEqual(get_route_rentals(path)["routes"], {})
            path.write_text(json.dumps(RENTALS), encoding="utf-8")
            self.assertEqual(get_route_rentals(path), dict(RENTALS, fallback=True))

    def test_map_403_reuses_geometry_and_replaces_all_quotes(self):
        service = BalticMapDataService()
        old = {
            "updated_at_beijing": "2026-12-14T23:31:00+08:00", "route_count": 2,
            "segments": [{"indexes": [{"routes": [
                {"code": "S15_63", "market_data": {"value": "13"}, "path_points": [1, 2]},
                {"code": "C3", "market_data": {"value": "123"}},
            ]}]}],
        }
        with patch.object(service.session, "get", side_effect=requests.HTTPError("403")), \
             patch.object(service, "_load_cached_payload", return_value=old):
            result = service.get_map_data(RENTALS)
        self.assertTrue(result["fallback"])
        self.assertFalse(result["quotes_fallback"])
        self.assertEqual(result["geometry_updated_at_beijing"], "2026-12-14T23:31:00+08:00")
        self.assertEqual(result["source_message"], RENTALS["source_message"])
        routes = result["segments"][0]["indexes"][0]["routes"]
        self.assertEqual(routes[0]["market_data"], QUOTE)
        self.assertEqual(routes[0]["path_points"], [1, 2])
        self.assertIsNone(routes[1]["market_data"])

    def test_live_map_and_cached_map_use_the_same_aliases(self):
        service = BalticMapDataService()
        with patch.object(service.session, "get") as fetch:
            fetch.return_value.json.return_value = {
                "segments": [{"indexes": [{"routes": [{"title": "S15_63"}]}]}],
            }
            result = service.get_map_data(RENTALS)
        self.assertFalse(result["fallback"])
        self.assertEqual(result["segments"][0]["indexes"][0]["routes"][0]["market_data"], QUOTE)
