from __future__ import annotations

import csv
import hashlib
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any


CHANNELS = ("amazon", "tiktok", "shopee", "shopify")

COUNTRY_TO_WAREHOUSE = {
    "PH": "HK",
    "SG": "SG",
    "MY": "SG",
    "US": "US-LA",
}

SHOPEE_FX_TO_USD = {
    "PHP": 0.017,
    "SGD": 0.74,
    "MYR": 0.22,
}

US_STATE_CODES = {
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
}

STATUS_TO_SIGN = {
    "amazon": {
        "shipped": 1,
        "returned": -1,
        "cancelled": -1,
    },
    "tiktok": {
        "completed": 1,
        "refunded": -1,
        "cancelled": -1,
    },
    "shopee": {
        "selesai": 1,
        "dipulangkan": -1,
        "dibatalkan": -1,
    },
    "shopify": {
        "paid": 1,
        "refunded": -1,
        "partially_refunded": -1,
    },
}

EXCLUSION_REASONS = {
    "DUP_ORDERKEY_DATE_MISMATCH",
    "QTY_ZERO",
    "QTY_NEGATIVE",
    "UNKNOWN_STATUS",
    "UNKNOWN_CURRENCY",
    "PRODUCT_MAPPING_FAIL",
    "INVALID_US_STATE",
    "INVALID_ORDER_DATE",
}

DIM_PRODUCT_HEADERS = [
    "product_id",
    "product_name",
    "category",
    "unit_cost",
    "retail_price",
    "sku_amazon",
    "sku_tiktok",
    "sku_shopee",
    "sku_shopify",
]

FACT_ORDER_HEADERS = [
    "order_line_id",
    "channel",
    "order_key",
    "order_date",
    "sku",
    "product_id",
    "product_name",
    "category",
    "qty",
    "unit_price_raw",
    "currency",
    "fx_to_usd",
    "unit_price_usd",
    "line_subtotal_usd",
    "status_raw",
    "revenue_sign",
    "line_discount_usd",
    "line_revenue_usd",
    "ship_country",
    "warehouse_id",
    "is_valid_line",
    "invalid_reason",
    "quality_flags",
    "ingest_source",
    "ingest_row_no",
]

FACT_INVENTORY_HEADERS = [
    "snapshot_date",
    "warehouse_id",
    "sku",
    "product_id",
    "product_name",
    "quantity_on_hand",
    "quantity_reserved",
    "quantity_available_cal",
    "quantity_available_raw",
    "reorder_point",
    "lead_time_days",
    "inventory_flags",
]


@dataclass
class StandardizedData:
    dim_product: list[dict[str, Any]]
    fact_order_line: list[dict[str, Any]]
    fact_inventory_snapshot: list[dict[str, Any]]


def _safe_strip(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _to_int(value: Any) -> int:
    raw = _safe_strip(value)
    if not raw:
        return 0
    return int(float(raw))


def _to_float(value: Any) -> float:
    raw = _safe_strip(value)
    if not raw:
        return 0.0
    return float(raw)


def _parse_date(raw_value: str) -> date | None:
    value = _safe_strip(raw_value)
    if not value:
        return None

    formats = (
        "%Y-%m-%d",
        "%m/%d/%Y",
        "%d-%m-%Y",
        "%Y-%m-%dT%H:%M:%SZ",
    )
    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _round_money(value: float) -> float:
    return round(value + 1e-12, 2)


def _hash_id(channel: str, order_key: str, sku: str, row_no: int) -> str:
    payload = f"{channel}|{order_key}|{sku}|{row_no}".encode("utf-8")
    digest = hashlib.md5(payload).hexdigest()[:16]
    return f"ol_{digest}"


def _write_csv(path: Path, rows: list[dict[str, Any]], headers: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow({header: row.get(header) for header in headers})


class DataLoader:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir

    def load_all(self) -> StandardizedData:
        dim_product = self._load_dim_product()
        fact_order_line = self._build_fact_order_line(dim_product)
        fact_inventory_snapshot = self._build_fact_inventory_snapshot(dim_product)
        return StandardizedData(
            dim_product=dim_product,
            fact_order_line=fact_order_line,
            fact_inventory_snapshot=fact_inventory_snapshot,
        )

    def export_standardized(self, out_dir: Path, data: StandardizedData) -> None:
        _write_csv(out_dir / "dim_product.csv", data.dim_product, DIM_PRODUCT_HEADERS)
        _write_csv(
            out_dir / "fact_order_line.csv", data.fact_order_line, FACT_ORDER_HEADERS
        )
        _write_csv(
            out_dir / "fact_inventory_snapshot.csv",
            data.fact_inventory_snapshot,
            FACT_INVENTORY_HEADERS,
        )

    def _read_csv(self, filename: str) -> list[tuple[int, dict[str, str]]]:
        path = self.data_dir / filename
        with path.open("r", newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            return [(idx, row) for idx, row in enumerate(reader, start=2)]

    def _load_dim_product(self) -> list[dict[str, Any]]:
        rows = self._read_csv("products.csv")
        dim_product: list[dict[str, Any]] = []
        for _, raw in rows:
            dim_product.append(
                {
                    "product_id": _safe_strip(raw.get("product_id")),
                    "product_name": _safe_strip(raw.get("product_name")),
                    "category": _safe_strip(raw.get("category")),
                    "unit_cost": _to_float(raw.get("unit_cost")),
                    "retail_price": _to_float(raw.get("retail_price")),
                    "sku_amazon": _safe_strip(raw.get("sku_amazon")),
                    "sku_tiktok": _safe_strip(raw.get("sku_tiktok")),
                    "sku_shopee": _safe_strip(raw.get("sku_shopee")),
                    "sku_shopify": _safe_strip(raw.get("sku_shopify")),
                }
            )
        return dim_product

    def _build_product_lookup(
        self, dim_product: list[dict[str, Any]]
    ) -> dict[str, dict[str, dict[str, Any]]]:
        fields = {
            "amazon": "sku_amazon",
            "tiktok": "sku_tiktok",
            "shopee": "sku_shopee",
            "shopify": "sku_shopify",
        }
        lookup: dict[str, dict[str, dict[str, Any]]] = {channel: {} for channel in CHANNELS}
        for product in dim_product:
            for channel, field in fields.items():
                sku = _safe_strip(product.get(field)).upper()
                if sku:
                    lookup[channel][sku] = product
        return lookup

    def _build_inventory_product_lookup(
        self, dim_product: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        lookup: dict[str, dict[str, Any]] = {}
        for product in dim_product:
            sku = _safe_strip(product.get("sku_shopify")).upper()
            if sku:
                lookup[sku] = product
        return lookup

    def _collect_duplicate_date_mismatch_keys(
        self, channel: str, rows: list[tuple[int, dict[str, str]]]
    ) -> set[str]:
        key_field = {
            "amazon": "order_id",
            "tiktok": "order_no",
            "shopee": "pesanan_id",
            "shopify": "order_number",
        }[channel]
        date_field = {
            "amazon": "order_date",
            "tiktok": "created_at",
            "shopee": "tarikh",
            "shopify": "created",
        }[channel]

        seen_dates: dict[str, set[str]] = defaultdict(set)
        for _, row in rows:
            order_key = _safe_strip(row.get(key_field))
            parsed_date = _parse_date(_safe_strip(row.get(date_field)))
            if parsed_date is not None:
                seen_dates[order_key].add(parsed_date.isoformat())
            else:
                seen_dates[order_key].add("")
        return {order_key for order_key, dates in seen_dates.items() if len(dates) > 1}

    def _resolve_country_and_warehouse(
        self,
        channel: str,
        row: dict[str, str],
        reasons: list[str],
        flags: list[str],
    ) -> tuple[str | None, str | None]:
        if channel == "amazon":
            state = _safe_strip(row.get("customer_state")).upper()
            if state not in US_STATE_CODES:
                reasons.append("INVALID_US_STATE")
            return "US", "US-LA"

        if channel == "shopify":
            return None, "US-LA"

        if channel == "tiktok":
            ship_country = _safe_strip(row.get("ship_country")).upper()
            if not ship_country:
                flags.append("MISSING_COUNTRY_FOR_WAREHOUSE")
                return None, None
            warehouse = COUNTRY_TO_WAREHOUSE.get(ship_country)
            if warehouse is None:
                flags.append("MISSING_COUNTRY_FOR_WAREHOUSE")
            return ship_country, warehouse

        ship_country = _safe_strip(row.get("negara")).upper()
        if not ship_country:
            flags.append("MISSING_COUNTRY_FOR_WAREHOUSE")
            return None, None
        warehouse = COUNTRY_TO_WAREHOUSE.get(ship_country)
        if warehouse is None:
            flags.append("MISSING_COUNTRY_FOR_WAREHOUSE")
        return ship_country, warehouse

    def _build_fact_order_line(self, dim_product: list[dict[str, Any]]) -> list[dict[str, Any]]:
        channel_config = {
            "amazon": {
                "filename": "amazon/amazon_orders.csv",
                "order_key": "order_id",
                "date": "order_date",
                "sku": "sku",
                "qty": "quantity",
                "price": "unit_price",
                "status": "status",
            },
            "tiktok": {
                "filename": "tiktok/tiktok_orders.csv",
                "order_key": "order_no",
                "date": "created_at",
                "sku": "item_sku",
                "qty": "qty",
                "price": "price",
                "status": "order_status",
            },
            "shopee": {
                "filename": "shopee/shopee_orders.csv",
                "order_key": "pesanan_id",
                "date": "tarikh",
                "sku": "sku_produk",
                "qty": "kuantiti",
                "price": "harga",
                "status": "status",
            },
            "shopify": {
                "filename": "shopify/shopify_orders.csv",
                "order_key": "order_number",
                "date": "created",
                "sku": "line_item_sku",
                "qty": "line_item_quantity",
                "price": "line_item_price",
                "status": "financial_status",
            },
        }

        product_lookup = self._build_product_lookup(dim_product)
        fact_rows: list[dict[str, Any]] = []

        for channel in CHANNELS:
            config = channel_config[channel]
            source_rows = self._read_csv(config["filename"])
            mismatch_keys = self._collect_duplicate_date_mismatch_keys(channel, source_rows)

            for row_no, raw in source_rows:
                reasons: list[str] = []
                flags: list[str] = []

                order_key = _safe_strip(raw.get(config["order_key"]))
                raw_date = _safe_strip(raw.get(config["date"]))
                parsed_date = _parse_date(raw_date)
                order_date = parsed_date.isoformat() if parsed_date is not None else ""
                if parsed_date is None:
                    reasons.append("INVALID_ORDER_DATE")

                sku = _safe_strip(raw.get(config["sku"])).upper()
                qty = _to_int(raw.get(config["qty"]))
                unit_price_raw = _to_float(raw.get(config["price"]))
                if qty == 0:
                    reasons.append("QTY_ZERO")
                elif qty < 0:
                    reasons.append("QTY_NEGATIVE")

                if unit_price_raw < 0:
                    flags.append("NEGATIVE_PRICE_ABS_APPLIED")

                status_raw = _safe_strip(raw.get(config["status"]))
                revenue_sign = STATUS_TO_SIGN[channel].get(status_raw.lower())
                if revenue_sign is None:
                    reasons.append("UNKNOWN_STATUS")
                    revenue_sign = 0

                ship_country, warehouse_id = self._resolve_country_and_warehouse(
                    channel, raw, reasons, flags
                )

                if channel == "shopee":
                    currency = _safe_strip(raw.get("mata_wang")).upper()
                    fx_to_usd = SHOPEE_FX_TO_USD.get(currency)
                    if fx_to_usd is None:
                        reasons.append("UNKNOWN_CURRENCY")
                        fx_to_usd = 1.0
                else:
                    currency = "USD"
                    fx_to_usd = 1.0

                product = product_lookup[channel].get(sku)
                if product is None:
                    reasons.append("PRODUCT_MAPPING_FAIL")
                    product_id = None
                    product_name = None
                    category = None
                else:
                    product_id = product["product_id"]
                    product_name = product["product_name"]
                    category = product["category"]

                if order_key in mismatch_keys:
                    reasons.append("DUP_ORDERKEY_DATE_MISMATCH")

                unit_price_usd = abs(unit_price_raw) * fx_to_usd
                line_subtotal_usd = _round_money(qty * unit_price_usd)

                if channel == "shopify":
                    discount_amount = abs(_to_float(raw.get("discount_amount")))
                    if line_subtotal_usd > 0:
                        promo_rate = discount_amount / line_subtotal_usd
                    else:
                        promo_rate = 0.0
                    line_discount_usd = _round_money(line_subtotal_usd * promo_rate)
                else:
                    line_discount_usd = 0.0

                line_revenue_usd = _round_money(
                    (line_subtotal_usd - line_discount_usd) * revenue_sign
                )

                unique_reasons = sorted(set(reasons))
                is_valid = not any(reason in EXCLUSION_REASONS for reason in unique_reasons)

                fact_rows.append(
                    {
                        "order_line_id": _hash_id(channel, order_key, sku, row_no),
                        "channel": channel,
                        "order_key": order_key,
                        "order_date": order_date,
                        "sku": sku,
                        "product_id": product_id,
                        "product_name": product_name,
                        "category": category,
                        "qty": qty,
                        "unit_price_raw": round(unit_price_raw, 4),
                        "currency": currency,
                        "fx_to_usd": round(fx_to_usd, 4),
                        "unit_price_usd": round(unit_price_usd, 4),
                        "line_subtotal_usd": line_subtotal_usd,
                        "status_raw": status_raw,
                        "revenue_sign": revenue_sign,
                        "line_discount_usd": line_discount_usd,
                        "line_revenue_usd": line_revenue_usd,
                        "ship_country": ship_country,
                        "warehouse_id": warehouse_id,
                        "is_valid_line": is_valid,
                        "invalid_reason": ";".join(unique_reasons) if unique_reasons else "",
                        "quality_flags": ";".join(sorted(set(flags))) if flags else "",
                        "ingest_source": Path(config["filename"]).name,
                        "ingest_row_no": row_no,
                    }
                )

        fact_rows.sort(key=lambda row: (row["channel"], row["order_date"], row["order_key"]))
        return fact_rows

    def _build_fact_inventory_snapshot(
        self, dim_product: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        rows = self._read_csv("inventory_snapshot.csv")
        product_lookup = self._build_inventory_product_lookup(dim_product)
        snapshots: list[dict[str, Any]] = []

        for _, raw in rows:
            sku = _safe_strip(raw.get("sku")).upper()
            product = product_lookup.get(sku)
            quantity_on_hand = _to_int(raw.get("quantity_on_hand"))
            quantity_reserved = _to_int(raw.get("quantity_reserved"))
            quantity_available_raw = _to_int(raw.get("quantity_available"))
            quantity_available_cal = quantity_on_hand - quantity_reserved
            flags: list[str] = []
            if quantity_available_cal < 0:
                flags.append("NEGATIVE_AVAILABLE_CAL")

            snapshots.append(
                {
                    "snapshot_date": _safe_strip(raw.get("snapshot_date")),
                    "warehouse_id": _safe_strip(raw.get("warehouse")),
                    "sku": sku,
                    "product_id": product["product_id"] if product else None,
                    "product_name": product["product_name"]
                    if product
                    else _safe_strip(raw.get("product_name")),
                    "quantity_on_hand": quantity_on_hand,
                    "quantity_reserved": quantity_reserved,
                    "quantity_available_cal": quantity_available_cal,
                    "quantity_available_raw": quantity_available_raw,
                    "reorder_point": _to_int(raw.get("reorder_point")),
                    "lead_time_days": _to_int(raw.get("lead_time_days")),
                    "inventory_flags": ";".join(flags) if flags else "",
                }
            )

        snapshots.sort(key=lambda row: (row["warehouse_id"], row["product_name"]))
        return snapshots
