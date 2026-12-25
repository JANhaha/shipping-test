import unittest

from data.attachment_visualization import (
    _extract_route_table,
    _normalize_route_code,
    build_route_market_snapshot_from_categories,
)


class RouteParserTest(unittest.TestCase):
    def test_pdf_footer_is_not_a_quote(self):
        table = _extract_route_table(
            "C16_182 Far East-Atlantic Backhaul 22,311 1,122 "
            "C16 12.5% Baltic Capesize Index23/Dec/2026 13:00"
        )
        self.assertEqual(
            table["rows"],
            [["C16_182", "Far East-Atlantic Backhaul", "22,311", "1,122"]],
        )

    def test_cached_footer_rows_cannot_replace_quotes(self):
        examples = [
            ("Capesize", "C16_182", "C16", "12.5%", "22,311"),
            ("Panamax", "P6_82", "P6_82", "30 %", "19,037"),
            ("Supramax", "S15_63", "S15_63", "10%", "18,157"),
            ("Handysize", "HS7_38", "HS7_38", "20%", "21,825"),
        ]
        for vessel, code, footer_code, weight, value in examples:
            with self.subTest(vessel=vessel):
                rows = [
                    [code, "Test route", value, "-75"],
                    [footer_code, f"{weight} Baltic {vessel} Index23/Dec/2026", "13", "00"],
                ]
                item = {"report_type": vessel, "table": {"rows": rows}}
                snapshot = build_route_market_snapshot_from_categories([{"items": [item]}])
                self.assertEqual(len(snapshot), 1)
                quote = snapshot[_normalize_route_code(code)]
                self.assertEqual(quote["raw_code"], code)
                self.assertEqual(quote["value"], value)

    def test_route_code_aliases_are_specific_to_their_class(self):
        self.assertEqual(_normalize_route_code(" c8_182 "), "C8")
        self.assertEqual(_normalize_route_code("C10_182"), "C10")
        self.assertEqual(_normalize_route_code("HS7_38"), "HS7")
        self.assertEqual(_normalize_route_code("S15_63"), "S15")
        for code in ("P1A_82", "P6_82", "P4_182", "TC1_182", "C3", "C5"):
            self.assertEqual(_normalize_route_code(code), code)

    def test_small_per_tonne_rates_are_retained(self):
        table = _extract_route_table("C5 West Australia to Qingdao 13.000 0.00")
        self.assertEqual(table["rows"][0][2:], ["13.000", "0.00"])
