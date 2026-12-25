import json
from pathlib import Path
import re
from copy import deepcopy
from datetime import datetime
from urllib.parse import unquote

from data.gmail_store import list_attachments_for_message_ids
from data.shipping_message_selector import get_latest_target_message


CATEGORY_ORDER = ["指数类", "航线日报", "FFA", "矿石煤焦", "成交报告", "其他"]
ROUTE_CODE_PATTERN = re.compile(r"\b([A-Z]{1,4}\d{1,2}[A-Z]?(?:_[0-9]{2,3})?)\b")
ROUTE_TABLE_COLUMNS = ["航线代码", "航线", "数值", "涨跌"]
# A weighted index footer repeats the last route code before a publication
# time. Its "13:00" can otherwise overwrite the real quote with 13 and 00.
INDEX_FOOTER = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*%\s*Baltic\s*(?:Capesize|Panamax|Supramax|Handysize)\s*Index",
    re.IGNORECASE,
)


def build_attachment_dashboard(limit=300):
    latest_message = get_latest_target_message(limit=100)
    if not latest_message:
        return {"categories": [], "total": 0}

    latest_message_id = latest_message["gmail_message_id"]
    attachments = list_attachments_for_message_ids([latest_message_id]).get(latest_message_id, [])[:limit]

    grouped = {}
    for raw in attachments:
        raw["sender"] = latest_message.get("sender")
        raw["subject"] = latest_message.get("subject")
        raw["received_at"] = latest_message.get("received_at")
        raw["gmail_message_id"] = latest_message_id
        item = _enrich_attachment(raw)
        grouped.setdefault(item["business_category"], []).append(item)

    categories = []
    for name in CATEGORY_ORDER:
        items = grouped.pop(name, [])
        if items:
            categories.append({"name": name, "count": len(items), "items": items})
    for name in sorted(grouped.keys()):
        categories.append({"name": name, "count": len(grouped[name]), "items": grouped[name]})

    return {"categories": categories, "total": len(attachments)}


def build_route_market_snapshot(limit=300):
    dashboard = build_attachment_dashboard(limit=limit)
    gmail_snapshot = build_route_market_snapshot_from_categories(dashboard.get("categories", []))
    static_snapshot = build_route_market_snapshot_from_static_data()
    if static_snapshot and _static_shipping_is_newer_than_gmail():
        return static_snapshot
    return gmail_snapshot or static_snapshot


def build_route_market_snapshot_from_static_data():
    shipping_data = _load_static_shipping_data()
    if not shipping_data:
        return {}
    categories = shipping_data.get("attachment_categories") or []
    source = get_static_shipping_source_message() or {}
    return build_route_market_snapshot_from_categories(
        _categories_with_source_defaults(categories, source)
    )


def get_static_shipping_source_message():
    shipping_data = _load_static_shipping_data()
    if not shipping_data:
        return None
    source = shipping_data.get("source_message") or {}
    if any(source.get(key) for key in ("gmail_message_id", "subject", "received_at", "synced_at")):
        return source
    items = shipping_data.get("items") or []
    if items and isinstance(items[0], dict):
        item = items[0]
        return {
            "gmail_message_id": item.get("gmail_message_id"),
            "subject": item.get("subject"),
            "received_at": item.get("received_at"),
            "synced_at": item.get("synced_at"),
        }
    return None


def get_latest_available_shipping_source_message():
    gmail_message = get_latest_target_message()
    static_message = get_static_shipping_source_message()
    if static_message and _message_sort_time(static_message) >= _message_sort_time(gmail_message):
        return static_message
    return gmail_message or static_message


def build_route_market_snapshot_from_categories(categories):
    snapshot = {}
    for category in categories or []:
        for item in category.get("items", []):
            table = item.get("table") or {}
            rows = table.get("rows") or []
            report_type = str(item.get("report_type") or "")
            filename = str(item.get("display_name") or item.get("filename") or "").lower()
            priority = 2 if "index" in filename else 1
            for row in rows:
                if not isinstance(row, list) or len(row) < 4:
                    continue
                code, route_name, value, change = row[:4]
                if INDEX_FOOTER.match(str(route_name)):
                    continue
                normalized = _normalize_route_code(code)
                if not normalized:
                    continue
                if not re.match(r"^[A-Z]{1,4}\d{1,2}[A-Z]?(?:_[0-9]{2,3})?$", normalized):
                    continue
                if not re.search(r"\d", str(value)) or not re.search(r"[-+]?\d", str(change)):
                    continue
                current = snapshot.get(normalized)
                current_priority = current.get("_priority", -1) if current else -1
                if priority < current_priority:
                    continue
                snapshot[normalized] = {
                    "code": normalized,
                    "raw_code": code,
                    "route_name": route_name,
                    "value": value,
                    "change": change,
                    "source_report": report_type,
                    "received_at": item.get("received_at"),
                    "_priority": priority,
                }
    for item in snapshot.values():
        item.pop("_priority", None)
    return snapshot


def _categories_with_source_defaults(categories, source):
    if not source:
        return categories
    cloned = deepcopy(categories)
    for category in cloned or []:
        for item in category.get("items", []) or []:
            item.setdefault("subject", source.get("subject"))
            item.setdefault("received_at", source.get("received_at"))
            item.setdefault("gmail_message_id", source.get("gmail_message_id"))
    return cloned


def _load_static_shipping_data():
    target = Path(__file__).resolve().parents[1] / "docs" / "data" / "shipping_data.json"
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None


def _static_shipping_is_newer_than_gmail():
    static_message = get_static_shipping_source_message()
    if not static_message:
        return False
    gmail_message = get_latest_target_message()
    return _message_sort_time(static_message) >= _message_sort_time(gmail_message)


def _message_sort_time(message):
    if not message:
        return datetime.min
    for key in ("received_at", "synced_at"):
        value = message.get(key)
        if not value:
            continue
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            continue
    return datetime.min


def _enrich_attachment(item):
    text = _clean_text(item.get("parsed_text") or "")
    filename = unquote(item.get("filename") or "")
    return {
        "display_name": filename,
        "filename": filename,
        "mime_type": item.get("mime_type"),
        "size_bytes": item.get("size_bytes"),
        "subject": item.get("subject"),
        "received_at": item.get("received_at"),
        "business_category": _business_category(filename, text),
        "report_type": _report_type(filename, text),
        "headline_metrics": _headline_metrics(filename, text),
        "table": _extract_table(filename, text),
        "selected_cards": _selected_cards(filename, text),
        "summary": _summary_from_metrics(filename, text),
    }


def _business_category(filename, text):
    name = filename.lower()
    lower = text.lower()
    if "fixture" in name:
        return "成交报告"
    if "ffa" in name or "freight futures" in lower:
        return "FFA"
    if "metals" in name or "coking coal" in lower or "iron ore" in lower:
        return "矿石煤焦"
    if "report" in name and any(word in name for word in ["capesize", "panamax", "handysize", "supramax", "dry cargo"]):
        return "航线日报"
    if "index" in name or "baltic" in name:
        return "指数类"
    return "其他"


def _report_type(filename, text):
    name = filename.lower()
    if "capesize" in name:
        return "Capesize"
    if "panamax" in name:
        return "Panamax"
    if "handysize" in name:
        return "Handysize"
    if "supramax" in name:
        return "Supramax"
    if "fixture" in name:
        return "Fixtures"
    if "metals" in name:
        return "Metals & Coking Coal"
    if "ffa" in name:
        return "Dry FFA"
    if "dry cargo" in name:
        return "Dry Cargo"
    if "baltic" in name and "index" in name:
        return "Baltic Index"
    return "General"


def _headline_metrics(filename, text):
    metrics = []
    patterns = [
        ("BDI", r"\bBDI\b\s*[: ]\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("BCI", r"\bBCI\b(?:\s*\d+)?\s*[: ]\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("BPI", r"\bBPI\b\s*[: ]\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("BSI", r"\bBSI\b\s*[: ]\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("BHSI", r"\bBHSI\b(?:\d+)?\s*[: ]\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("BCTI", r"\bBCTI\b\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("BDTI", r"\bBDTI\b\s*([0-9,]+)(?:\s*([-+][0-9.,]+))?"),
        ("Brent", r"Brent(?: Crude Oil| UK Oil)?\s*[: ]\s*([0-9.,]+)(?:\s*([-+][0-9.,]+))?"),
        ("Iron Ore", r"Iron Ore(?: TSI 62%)?\s*[: ]\s*([0-9.,-]+)(?:\s*([-+][0-9.,]+))?"),
        ("SOFR", r"S\.?O\.?F\.?R\.?\s*([0-9.,]+)(?:\s*([-+][0-9.,]+))?"),
        ("USD/RMB", r"USD/RMB\s*([0-9.,]+)(?:\s*([-+][0-9.,%]+))?"),
        ("USD/JPY", r"USD/JPY\s*([0-9.,]+)(?:\s*([-+][0-9.,%]+))?"),
        ("GBP/USD", r"GBP/USD\s*([0-9.,]+)(?:\s*([-+][0-9.,%]+))?"),
    ]
    for label, pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            metrics.append({"label": label, "value": match.group(1), "change": match.group(2) if match.lastindex and match.lastindex >= 2 else None})

    unique = []
    seen = set()
    for metric in metrics:
        key = (metric["label"], metric["value"], metric.get("change"))
        if key not in seen:
            seen.add(key)
            unique.append(metric)
    return unique[:10]


def _extract_table(filename, text):
    lower = filename.lower()
    if "baltic" in lower and "index" in lower:
        return _extract_route_table(text)
    if "dry cargo" in lower:
        return _extract_futures_table(text)
    if "metals" in lower:
        return _extract_metals_table(text)
    if "fixture" in lower:
        return _extract_fixtures_table(text)
    return _extract_route_table(text)


def _extract_route_table(text):
    rows = []
    seen = set()
    matches = list(ROUTE_CODE_PATTERN.finditer(text))
    stop_markers = [
        "Timecharter Average",
        "Weighted Timecharter Average",
        "The following routes",
        "The Baltic",
        "Baltic Exchange",
        "vessel for Timecharter routes",
        "Route Description",
    ]
    for index, match in enumerate(matches):
        code = match.group(1)
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        segment = text[start:end].strip()
        if not segment:
            continue
        for marker in stop_markers:
            marker_pos = segment.find(marker)
            if marker_pos >= 0:
                segment = segment[:marker_pos].strip()
        parsed = _parse_route_segment(code, segment)
        if not parsed:
            continue
        key = tuple(parsed)
        if key not in seen:
            seen.add(key)
            rows.append(parsed)

    if not rows:
        return None
    return {
        "title": "航线明细",
        "columns": ROUTE_TABLE_COLUMNS,
        "rows": rows,
    }


def _parse_route_segment(code, segment):
    segment = re.sub(r"\s+", " ", segment).strip()
    if not segment or INDEX_FOOTER.match(segment):
        return None

    number_pattern = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")
    numbers = list(number_pattern.finditer(segment))
    if len(numbers) < 2:
        return None

    value_match = numbers[-2]
    change_match = numbers[-1]
    route_part = segment[:value_match.start()].strip(" -")

    size_patterns = [
        r"\b\d{2,3},\d{3}\s+or\s+\d{2,3},\d{3}\s+(?:MT|mt)\b",
        r"\b\d{2,3},\d{3}\s+(?:MT|mt)\b",
        r"\b\d{2,3},\d{3}\b",
    ]
    for pattern in size_patterns:
        route_part = re.sub(pattern + r"\s*$", "", route_part).strip()

    if not route_part or "Timecharter Average" in route_part or route_part == code:
        return None

    return [code, route_part, value_match.group(0), change_match.group(0)]


def _normalize_route_code(value):
    code = str(value or "").strip().upper()
    if not code:
        return ""
    code = re.sub(r"\s+", "", code)
    if code.endswith("_38") or code.endswith("_63"):
        return code[:-3]
    if re.fullmatch(r"C\d{1,2}[A-Z]?_182", code):
        return code[:-4]
    return code


def _extract_futures_table(text):
    instruments = [
        ("Capesize (180k dwt) 5 TC", "Capesize 5TC"),
        ("Panamax (82k dwt) 5 TC", "Panamax 5TC"),
        ("Supramax (63.5k dwt) 11 TC", "Supramax 11TC"),
        ("Handysize (38k dwt) 7 TC", "Handysize 7TC"),
    ]
    rows = []
    for marker, label in instruments:
        block = _slice_block(text, marker)
        if not block:
            continue
        for tenor in ["Mar 26", "Apr 26", "May 26", "Jun 26", "Q2 26", "Q3 26", "Cal 27"]:
            match = re.search(re.escape(tenor) + r"\s+([0-9,]+)\s+([0-9,]+)", block, flags=re.IGNORECASE)
            if match:
                rows.append([label, tenor, match.group(1), match.group(2)])
    if not rows:
        return None
    return {
        "title": "FFA / Freight Futures",
        "columns": ["品种", "期限", "上期", "本期"],
        "rows": rows,
    }


def _extract_metals_table(text):
    rows = []
    for tenor in ["Mar 26", "Apr 26", "May 26", "Jun 26"]:
        match = re.search(
            re.escape(tenor) + r"\s+([0-9.]+)\s+[0-9.]+\s+([0-9.]+)\s+[0-9.]+\s+([0-9.]+)\s+[0-9.]+\s+([0-9,]+)\s+0\s+([0-9.]+)",
            text,
            flags=re.IGNORECASE,
        )
        if match:
            rows.append([tenor, match.group(1), match.group(2), match.group(3), match.group(4), match.group(5)])
    if not rows:
        return None
    return {
        "title": "矿石与煤焦月度报价",
        "columns": ["月份", "62% Iron Ore", "Lump Premium", "MBIOI65%", "US HRC", "Coking Coal"],
        "rows": rows,
    }


def _extract_fixtures_table(text):
    rows = []
    pattern = re.compile(
        r"'([^']+)'\s+(\d{4})\s+([0-9]{4,6})\s+dwt\s+dely\s+(.+?)\s+\$([0-9,]+(?:\+[0-9,]+bb)?)",
        flags=re.IGNORECASE,
    )
    for match in pattern.finditer(text):
        rows.append([match.group(1), match.group(3), match.group(4).strip(), match.group(5)])
    if not rows:
        return None
    return {
        "title": "成交样本",
        "columns": ["船名", "载重吨", "航次/区域", "成交水平"],
        "rows": rows,
    }


def _selected_cards(filename, text):
    lower = filename.lower()
    if "capesize" in lower:
        return _extract_market_cards(text, [("Pacific", "Pacific"), ("Atlantic", "Atlantic"), ("Market Comments", "Market Comments")])
    if "panamax" in lower:
        return _extract_market_cards(text, [("Atlantic", "Atlantic"), ("Pacific", "Pacific"), ("MID EAST", "Mid East"), ("Market Comments", "Market Comments")])
    if "handysize" in lower or "supramax" in lower:
        return _extract_market_cards(text, [("ATLANTIC", "Atlantic"), ("PACIFIC", "Pacific"), ("Market Comments", "Market Comments")])
    if "dry cargo" in lower:
        return _extract_market_cards(text, [("Exchange Rates", "Exchange Rates"), ("Freight Futures", "Freight Futures"), ("Bunker Prices", "Bunker Prices")])
    return []


def _extract_market_cards(text, markers):
    cards = []
    for index, (marker, title) in enumerate(markers):
        start_match = re.search(re.escape(marker) + r"\s*:?\s*", text, flags=re.IGNORECASE)
        if not start_match:
            continue
        start = start_match.end()
        end = len(text)
        for next_marker, _ in markers[index + 1:]:
            next_match = re.search(re.escape(next_marker) + r"\s*:?\s*", text[start:], flags=re.IGNORECASE)
            if next_match:
                end = start + next_match.start()
                break
        content = text[start:end].strip(" :-")
        if content:
            cards.append({"title": title, "content": _compress_text(content, limit=560)})
    return cards[:4]


def _slice_block(text, marker):
    start = text.find(marker)
    if start < 0:
        return ""
    tail = text[start:]
    nearest = len(tail)
    for next_marker in ["Panamax (82k dwt) 5 TC", "Supramax (63.5k dwt) 11 TC", "Handysize (38k dwt) 7 TC", "Bunker Prices"]:
        if next_marker == marker:
            continue
        pos = tail.find(next_marker)
        if pos > 0:
            nearest = min(nearest, pos)
    return tail[:nearest]


def _summary_from_metrics(filename, text):
    metrics = _headline_metrics(filename, text)
    if metrics:
        parts = []
        for metric in metrics[:4]:
            suffix = f" ({metric['change']})" if metric.get("change") else ""
            parts.append(f"{metric['label']} {metric['value']}{suffix}")
        return " / ".join(parts)
    cards = _selected_cards(filename, text)
    if cards:
        return " / ".join(f"{card['title']}: {card['content'][:80]}" for card in cards[:2])
    return _compress_text(text, limit=220)


def _compress_text(text, limit=220):
    value = re.sub(r"\s+", " ", text).strip()
    return value[:limit] + ("..." if len(value) > limit else "")


def _clean_text(text):
    text = text.replace("\u00a1", " ")
    text = text.replace("\ufb00", "ff").replace("\ufb01", "fi").replace("\ufb02", "fl")
    replacements = {
        "Inde x": "Index",
        "P anamax": "Panamax",
        "Kam sarm ax": "Kamsarmax",
        "Rout e": "Route",
        "da y": "day",
        "Paciﬁc": "Pacific",
        "oﬀ": "off",
        "ﬁxing": "fixing",
        "ﬁxed": "fixed",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return re.sub(r"\s+", " ", text).strip()
