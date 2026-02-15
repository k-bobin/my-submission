from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .data_loader import DataLoader, StandardizedData

SIMPLE_LOOKBACK_DAYS = 90
WINDOW_DAYS = 30
WEIGHT_RECENT_30 = 0.6
WEIGHT_MID_30 = 0.3
WEIGHT_OLD_30 = 0.1


def _month_type(value: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}", value) is None:
        raise argparse.ArgumentTypeError("month must match YYYY-MM")
    return value


def _format_cell(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    return str(value)


def _slug(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", value.strip())
    normalized = normalized.strip("-")
    return normalized or "all"


def _export_result(
    rows: list[dict[str, Any]],
    headers: list[str],
    result_dir: Path,
    filename_base: str,
    result_format: str,
) -> Path:
    result_dir.mkdir(parents=True, exist_ok=True)
    output_path = result_dir / f"{filename_base}.{result_format}"
    if result_format == "json":
        with output_path.open("w", encoding="utf-8") as file:
            json.dump(rows, file, ensure_ascii=False, indent=2)
        return output_path

    with output_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=headers)
        writer.writeheader()
        for row in rows:
            writer.writerow({header: row.get(header) for header in headers})
    return output_path


def _build_result_filename_base(command: str, args: argparse.Namespace) -> str:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if command == "sales":
        return (
            f"sales_channel-{_slug(args.channel)}"
            f"_month-{_slug(args.month or 'all')}"
            f"_product-{_slug(args.product or 'all')}_{timestamp}"
        )
    if command == "inventory":
        return (
            f"inventory_warehouse-{_slug(args.warehouse or 'all')}"
            f"_product-{_slug(args.product or 'all')}_{timestamp}"
        )
    if command == "forecast":
        return (
            f"forecast_warehouse-{_slug(args.warehouse or 'all')}"
            f"_product-{_slug(args.product or 'all')}"
            f"_days-{args.days}_{timestamp}"
        )
    if command == "restock":
        return (
            f"restock_warehouse-{_slug(args.warehouse or 'all')}"
            f"_product-{_slug(args.product or 'all')}"
            f"_safety-{args.safety_days}_{timestamp}"
        )
    return f"alert_days-{args.days}_{timestamp}"


def _print_table(rows: list[dict[str, Any]], headers: list[str]) -> None:
    if not rows:
        print("(no rows)")
        return

    printable_rows = [{header: _format_cell(row.get(header)) for header in headers} for row in rows]
    widths = {}
    for header in headers:
        widths[header] = max(
            len(header),
            *(len(printable_row[header]) for printable_row in printable_rows),
        )

    header_line = " | ".join(header.ljust(widths[header]) for header in headers)
    separator_line = "-+-".join("-" * widths[header] for header in headers)
    print(header_line)
    print(separator_line)
    for printable_row in printable_rows:
        print(" | ".join(printable_row[header].ljust(widths[header]) for header in headers))


def _load_data(data_dir: Path, out_dir: Path) -> StandardizedData:
    loader = DataLoader(data_dir=data_dir)
    data = loader.load_all()
    loader.export_standardized(out_dir=out_dir, data=data)
    return data


def _collect_sales_90d_buckets(
    data: StandardizedData,
) -> tuple[dict[tuple[str, str], dict[str, float]], date | None, date | None]:
    sales_rows = [
        row
        for row in data.fact_order_line
        if row.get("revenue_sign") == 1
        and row.get("is_valid_line") is True
        and row.get("warehouse_id")
        and row.get("product_id")
        and row.get("order_date")
    ]
    if not sales_rows:
        return {}, None, None

    parsed_dates: list[date] = []
    for row in sales_rows:
        try:
            parsed_dates.append(datetime.strptime(row["order_date"], "%Y-%m-%d").date())
        except ValueError:
            continue
    if not parsed_dates:
        return {}, None, None

    reference_date = max(parsed_dates)
    window_start = reference_date - timedelta(days=SIMPLE_LOOKBACK_DAYS - 1)
    recent_start = reference_date - timedelta(days=WINDOW_DAYS - 1)
    mid_start = reference_date - timedelta(days=(2 * WINDOW_DAYS) - 1)

    bucket_totals: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {
            "total_90": 0.0,
            "recent_30": 0.0,
            "mid_30": 0.0,
            "old_30": 0.0,
        }
    )
    for row in sales_rows:
        try:
            order_date = datetime.strptime(row["order_date"], "%Y-%m-%d").date()
        except ValueError:
            continue
        if order_date < window_start or order_date > reference_date:
            continue
        key = (row["warehouse_id"], row["product_id"])
        qty = float(row["qty"])
        bucket_totals[key]["total_90"] += qty
        if order_date >= recent_start:
            bucket_totals[key]["recent_30"] += qty
        elif order_date >= mid_start:
            bucket_totals[key]["mid_30"] += qty
        else:
            bucket_totals[key]["old_30"] += qty

    return dict(bucket_totals), window_start, reference_date


def _build_demand_metrics(
    bucket_totals: dict[tuple[str, str], dict[str, float]]
) -> dict[tuple[str, str], dict[str, float]]:
    demand_metrics: dict[tuple[str, str], dict[str, float]] = {}
    for key, bucket in bucket_totals.items():
        simple_daily_avg = bucket["total_90"] / SIMPLE_LOOKBACK_DAYS
        weighted_30d = (
            WEIGHT_RECENT_30 * bucket["recent_30"]
            + WEIGHT_MID_30 * bucket["mid_30"]
            + WEIGHT_OLD_30 * bucket["old_30"]
        )
        weighted_daily_avg = weighted_30d / WINDOW_DAYS
        demand_metrics[key] = {
            "total_90": bucket["total_90"],
            "recent_30": bucket["recent_30"],
            "mid_30": bucket["mid_30"],
            "old_30": bucket["old_30"],
            "simple_daily_avg": simple_daily_avg,
            "weighted_daily_avg": weighted_daily_avg,
        }
    return demand_metrics


def _filter_inventory_rows(
    rows: list[dict[str, Any]],
    warehouse: str | None,
    product: str | None,
) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    product_query = (product or "").strip().lower()
    for row in rows:
        if warehouse and row["warehouse_id"] != warehouse:
            continue
        if product_query:
            name = (row.get("product_name") or "").lower()
            if product_query not in name:
                continue
        filtered.append(row)
    return filtered


def _inject_zero_stock_rows_for_sold_products(
    data: StandardizedData,
    rows: list[dict[str, Any]],
    warehouse: str | None,
) -> list[dict[str, Any]]:
    if not warehouse:
        return list(rows)

    output_rows = list(rows)
    existing_product_ids = {
        row["product_id"]
        for row in output_rows
        if row.get("warehouse_id") == warehouse and row.get("product_id")
    }
    sold_product_ids = {
        row["product_id"]
        for row in data.fact_order_line
        if row.get("warehouse_id") == warehouse
        and row.get("product_id")
        and row.get("is_valid_line") is True
        and row.get("revenue_sign") == 1
    }
    missing_product_ids = sorted(sold_product_ids - existing_product_ids)
    if not missing_product_ids:
        return output_rows

    dim_lookup = {
        product["product_id"]: product
        for product in data.dim_product
        if product.get("product_id")
    }
    snapshot_dates = [
        row.get("snapshot_date")
        for row in output_rows
        if row.get("warehouse_id") == warehouse and row.get("snapshot_date")
    ]
    snapshot_date = max(snapshot_dates) if snapshot_dates else ""

    for product_id in missing_product_ids:
        template_row = next(
            (row for row in output_rows if row.get("product_id") == product_id),
            None,
        )
        dim_product = dim_lookup.get(product_id, {})
        output_rows.append(
            {
                "snapshot_date": snapshot_date,
                "warehouse_id": warehouse,
                "sku": template_row.get("sku", "") if template_row else "",
                "product_id": product_id,
                "product_name": (
                    dim_product.get("product_name")
                    or (template_row.get("product_name") if template_row else "")
                    or "Unknown Product"
                ),
                "quantity_on_hand": 0,
                "quantity_reserved": 0,
                "quantity_available_cal": 0,
                "quantity_available_raw": 0,
                "reorder_point": template_row.get("reorder_point", 0) if template_row else 0,
                "lead_time_days": template_row.get("lead_time_days", 0) if template_row else 0,
                "inventory_flags": "SYNTHETIC_ZERO_STOCK",
            }
        )
    return output_rows


def _run_sales(data: StandardizedData, out_dir: Path, args: argparse.Namespace) -> int:
    _ = out_dir
    rows = data.fact_order_line
    filtered: list[dict[str, Any]] = []
    product_query = (args.product or "").strip().lower()

    for row in rows:
        if not row.get("product_id"):
            continue
        invalid_reason = row.get("invalid_reason") or ""
        if "DUP_ORDERKEY_DATE_MISMATCH" in invalid_reason:
            continue
        if args.channel != "all" and row["channel"] != args.channel:
            continue
        if args.month and not str(row["order_date"]).startswith(args.month):
            continue
        if product_query:
            name = (row.get("product_name") or "").lower()
            if product_query not in name:
                continue
        filtered.append(row)

    if not filtered:
        print("No sales data found for the given filters.")
        headers = [
            "channel",
            "product_id",
            "product_name",
            "category",
            "net_qty",
            "net_line_revenue_usd",
        ]
        if args.save_result:
            output_path = _export_result(
                rows=[],
                headers=headers,
                result_dir=Path("result"),
                filename_base=_build_result_filename_base("sales", args),
                result_format=args.result_format,
            )
            print(f"Result saved: {output_path}")
        return 1

    grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for row in filtered:
        key = (
            row["channel"],
            row.get("product_id") or "UNMAPPED",
            row.get("product_name") or "Unknown Product",
            row.get("category") or "Unknown",
        )
        bucket = grouped.setdefault(
            key,
            {
                "channel": key[0],
                "product_id": key[1],
                "product_name": key[2],
                "category": key[3],
                "net_qty": 0,
                "net_line_revenue_usd": 0.0,
            },
        )
        bucket["net_qty"] += row["qty"] * row["revenue_sign"]
        bucket["net_line_revenue_usd"] = round(
            bucket["net_line_revenue_usd"] + row["line_revenue_usd"], 2
        )

    results = sorted(
        grouped.values(),
        key=lambda item: (item["channel"], item["product_id"]),
    )
    total_row = {
        "channel": "TOTAL",
        "product_id": "",
        "product_name": "",
        "category": "",
        "net_qty": sum(row["net_qty"] for row in results),
        "net_line_revenue_usd": round(
            sum(row["net_line_revenue_usd"] for row in results), 2
        ),
    }
    output_rows = [*results, total_row]
    headers = [
        "channel",
        "product_id",
        "product_name",
        "category",
        "net_qty",
        "net_line_revenue_usd",
    ]

    print(f"Sales summary ({len(results)} rows)")
    _print_table(output_rows, headers)
    if args.save_result:
        output_path = _export_result(
            rows=output_rows,
            headers=headers,
            result_dir=Path("result"),
            filename_base=_build_result_filename_base("sales", args),
            result_format=args.result_format,
        )
        print(f"Result saved: {output_path}")
    return 0


def _run_inventory(data: StandardizedData, out_dir: Path, args: argparse.Namespace) -> int:
    _ = out_dir
    rows = _inject_zero_stock_rows_for_sold_products(
        data=data,
        rows=data.fact_inventory_snapshot,
        warehouse=args.warehouse,
    )
    filtered: list[dict[str, Any]] = []
    product_query = (args.product or "").strip().lower()

    for row in rows:
        if args.warehouse and row["warehouse_id"] != args.warehouse:
            continue
        if product_query:
            name = (row.get("product_name") or "").lower()
            if product_query not in name:
                continue
        stock_status = "OK"
        if row["quantity_available_cal"] < 0:
            stock_status = "OVERSOLD"
        elif row["quantity_available_cal"] <= row["reorder_point"]:
            stock_status = "LOW"
        row_copy = dict(row)
        row_copy["stock_status"] = stock_status
        filtered.append(row_copy)

    headers = [
        "snapshot_date",
        "warehouse_id",
        "product_id",
        "product_name",
        "quantity_on_hand",
        "quantity_reserved",
        "quantity_available_cal",
        "reorder_point",
        "lead_time_days",
        "stock_status",
    ]
    if not filtered:
        print("No inventory data found for the given filters.")
        if args.save_result:
            output_path = _export_result(
                rows=[],
                headers=headers,
                result_dir=Path("result"),
                filename_base=_build_result_filename_base("inventory", args),
                result_format=args.result_format,
            )
            print(f"Result saved: {output_path}")
        return 1

    filtered.sort(key=lambda row: ((row.get("product_id") or ""), row["warehouse_id"]))
    print(f"Inventory summary ({len(filtered)} rows)")
    _print_table(filtered, headers)
    if args.save_result:
        output_path = _export_result(
            rows=filtered,
            headers=headers,
            result_dir=Path("result"),
            filename_base=_build_result_filename_base("inventory", args),
            result_format=args.result_format,
        )
        print(f"Result saved: {output_path}")
    return 0


def _run_alert(data: StandardizedData, out_dir: Path, args: argparse.Namespace) -> int:
    _ = out_dir
    bucket_totals, window_start, reference_date = _collect_sales_90d_buckets(data=data)
    demand_metrics = _build_demand_metrics(bucket_totals)
    headers = [
        "warehouse_id",
        "product_id",
        "product_name",
        "current_stock",
        "daily_avg",
        "days_left",
        "status",
    ]

    alerts: list[dict[str, Any]] = []
    for inventory_row in data.fact_inventory_snapshot:
        product_id = inventory_row.get("product_id")
        if not product_id:
            continue

        warehouse_id = inventory_row["warehouse_id"]
        metric = demand_metrics.get((warehouse_id, product_id), {})
        daily_avg = metric.get("simple_daily_avg", 0.0)
        current_stock = inventory_row["quantity_available_cal"]

        if current_stock <= 0:
            days_left = 0.0
            status = "OUT_OF_STOCK"
        elif daily_avg == 0:
            days_left = float("inf")
            status = "NO_SALES"
        else:
            days_left = round(current_stock / daily_avg, 2)
            status = "WARNING" if days_left <= args.days else "SAFE"

        alerts.append(
            {
                "warehouse_id": warehouse_id,
                "product_id": product_id,
                "product_name": inventory_row["product_name"],
                "current_stock": current_stock,
                "daily_avg": round(daily_avg, 2),
                "days_left": days_left,
                "status": status,
            }
        )

    alerts.sort(key=lambda row: (row["warehouse_id"], row["product_id"]))
    if window_start is not None and reference_date is not None:
        print(
            f"Alert summary within {args.days} days "
            f"(method=simple, 90-day sales window: {window_start} ~ {reference_date})"
        )
    else:
        print(f"Alert summary within {args.days} days (method=simple)")
    _print_table(alerts, headers)

    if args.save_result:
        output_path = _export_result(
            rows=alerts,
            headers=headers,
            result_dir=Path("result"),
            filename_base=_build_result_filename_base("alert", args),
            result_format=args.result_format,
        )
        print(f"Result saved: {output_path}")
    return 0


def _run_forecast(data: StandardizedData, out_dir: Path, args: argparse.Namespace) -> int:
    _ = out_dir
    bucket_totals, window_start, reference_date = _collect_sales_90d_buckets(data=data)
    demand_metrics = _build_demand_metrics(bucket_totals)
    inventory_rows = _filter_inventory_rows(
        rows=data.fact_inventory_snapshot,
        warehouse=args.warehouse,
        product=args.product,
    )

    headers = [
        "warehouse_id",
        "product_id",
        "product_name",
        "current_stock",
        "simple_daily_avg",
        "simple_forecast_qty",
    ]

    if not inventory_rows:
        print("No inventory data found for the given filters.")
        if args.save_result:
            output_path = _export_result(
                rows=[],
                headers=headers,
                result_dir=Path("result"),
                filename_base=_build_result_filename_base("forecast", args),
                result_format=args.result_format,
            )
            print(f"Result saved: {output_path}")
        return 1

    forecast_rows: list[dict[str, Any]] = []
    for inventory_row in inventory_rows:
        product_id = inventory_row.get("product_id")
        if not product_id:
            continue
        warehouse_id = inventory_row["warehouse_id"]
        metric = demand_metrics.get((warehouse_id, product_id), {})
        simple_daily_avg = metric.get("simple_daily_avg", 0.0)
        simple_forecast_qty = round(simple_daily_avg * args.days, 2)

        row = {
            "warehouse_id": warehouse_id,
            "product_id": product_id,
            "product_name": inventory_row["product_name"],
            "current_stock": inventory_row["quantity_available_cal"],
            "simple_daily_avg": round(simple_daily_avg, 2),
            "simple_forecast_qty": simple_forecast_qty,
        }
        forecast_rows.append(row)

    forecast_rows.sort(key=lambda row: (row["warehouse_id"], row["product_id"]))
    if window_start is not None and reference_date is not None:
        print(
            f"Forecast summary for next {args.days} days "
            f"(method=simple, 90-day sales window: {window_start} ~ {reference_date})"
        )
    else:
        print(f"Forecast summary for next {args.days} days (method=simple)")
    _print_table(forecast_rows, headers)

    if args.save_result:
        output_path = _export_result(
            rows=forecast_rows,
            headers=headers,
            result_dir=Path("result"),
            filename_base=_build_result_filename_base("forecast", args),
            result_format=args.result_format,
        )
        print(f"Result saved: {output_path}")
    return 0


def _run_restock(data: StandardizedData, out_dir: Path, args: argparse.Namespace) -> int:
    _ = out_dir
    bucket_totals, window_start, reference_date = _collect_sales_90d_buckets(data=data)
    demand_metrics = _build_demand_metrics(bucket_totals)
    inventory_rows = _filter_inventory_rows(
        rows=data.fact_inventory_snapshot,
        warehouse=args.warehouse,
        product=args.product,
    )

    headers = [
        "warehouse_id",
        "product_id",
        "product_name",
        "current_stock",
        "daily_avg",
        "lead_time_days",
        "safety_days",
        "lead_time_demand",
        "safety_stock",
        "target_stock",
        "need_restock",
        "order_qty",
    ]
    if not inventory_rows:
        print("No inventory data found for the given filters.")
        if args.save_result:
            output_path = _export_result(
                rows=[],
                headers=headers,
                result_dir=Path("result"),
                filename_base=_build_result_filename_base("restock", args),
                result_format=args.result_format,
            )
            print(f"Result saved: {output_path}")
        return 1

    restock_rows: list[dict[str, Any]] = []
    for inventory_row in inventory_rows:
        product_id = inventory_row.get("product_id")
        if not product_id:
            continue
        warehouse_id = inventory_row["warehouse_id"]
        current_stock = inventory_row["quantity_available_cal"]
        lead_time_days = inventory_row["lead_time_days"]
        metric = demand_metrics.get((warehouse_id, product_id), {})
        daily_avg = metric.get("simple_daily_avg", 0.0)
        lead_time_demand = round(daily_avg * lead_time_days, 2)
        safety_stock = round(daily_avg * args.safety_days, 2)
        target_stock = round(lead_time_demand + safety_stock, 2)
        need_restock = current_stock <= target_stock
        order_qty = round(max(0.0, target_stock - current_stock), 2)

        restock_rows.append(
            {
                "warehouse_id": warehouse_id,
                "product_id": product_id,
                "product_name": inventory_row["product_name"],
                "current_stock": current_stock,
                "daily_avg": round(daily_avg, 2),
                "lead_time_days": lead_time_days,
                "safety_days": args.safety_days,
                "lead_time_demand": lead_time_demand,
                "safety_stock": safety_stock,
                "target_stock": target_stock,
                "need_restock": need_restock,
                "order_qty": order_qty,
            }
        )

    restock_rows.sort(key=lambda row: (-row["order_qty"], row["warehouse_id"], row["product_id"]))

    if not restock_rows:
        if window_start is not None and reference_date is not None:
            print(
                "No restock recommendations were found "
                f"(method=simple, 90-day sales window: {window_start} ~ {reference_date})."
            )
        else:
            print("No restock recommendations were found.")
        if args.save_result:
            output_path = _export_result(
                rows=[],
                headers=headers,
                result_dir=Path("result"),
                filename_base=_build_result_filename_base("restock", args),
                result_format=args.result_format,
            )
            print(f"Result saved: {output_path}")
        return 0

    if window_start is not None and reference_date is not None:
        print(
            "Restock recommendations "
            f"(method=simple, 90-day sales window: {window_start} ~ {reference_date})"
        )
    else:
        print("Restock recommendations (method=simple)")
    _print_table(restock_rows, headers)

    if args.save_result:
        output_path = _export_result(
            rows=restock_rows,
            headers=headers,
            result_dir=Path("result"),
            filename_base=_build_result_filename_base("restock", args),
            result_format=args.result_format,
        )
        print(f"Result saved: {output_path}")
    return 0


def _add_result_output_args(subparser: argparse.ArgumentParser) -> None:
    subparser.add_argument(
        "--save-result",
        action="store_true",
        help="Save command result into the result directory",
    )
    subparser.add_argument(
        "--result-format",
        choices=["csv", "json"],
        default="csv",
        help="Result file format when --save-result is used (default: csv)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="glow.py",
        description="GLOW inventory intelligence CLI",
    )
    parser.add_argument(
        "--data-dir",
        default="data",
        help="Directory containing raw CSV files (default: data)",
    )
    parser.add_argument(
        "--out-dir",
        default="out",
        help="Directory where standardized and report CSV files are written (default: out)",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    sales_parser = subparsers.add_parser("sales", help="Show sales summary")
    sales_parser.add_argument(
        "--channel",
        choices=["all", "amazon", "tiktok", "shopee", "shopify"],
        default="all",
        help="Channel filter",
    )
    sales_parser.add_argument("--month", type=_month_type, help="Month filter (YYYY-MM)")
    sales_parser.add_argument("--product", help="Product name contains filter")
    _add_result_output_args(sales_parser)

    inventory_parser = subparsers.add_parser("inventory", help="Show inventory summary")
    inventory_parser.add_argument("--warehouse", help="Warehouse filter (US-LA/SG/HK)")
    inventory_parser.add_argument("--product", help="Product name contains filter")
    _add_result_output_args(inventory_parser)

    alert_parser = subparsers.add_parser("alert", help="Show stockout alerts")
    alert_parser.add_argument(
        "--days",
        type=int,
        default=14,
        help="Alert threshold in days (default: 14)",
    )
    _add_result_output_args(alert_parser)

    forecast_parser = subparsers.add_parser("forecast", help="Show demand forecast")
    forecast_parser.add_argument(
        "--days",
        type=int,
        default=30,
        help="Forecast horizon in days (default: 30)",
    )
    forecast_parser.add_argument("--warehouse", help="Warehouse filter (US-LA/SG/HK)")
    forecast_parser.add_argument("--product", help="Product name contains filter")
    _add_result_output_args(forecast_parser)

    restock_parser = subparsers.add_parser("restock", help="Show restock recommendations")
    restock_parser.add_argument("--warehouse", help="Warehouse filter (US-LA/SG/HK)")
    restock_parser.add_argument("--product", help="Product name contains filter")
    restock_parser.add_argument(
        "--safety-days",
        type=int,
        default=7,
        help="Safety buffer days added on top of lead time (default: 7)",
    )
    _add_result_output_args(restock_parser)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "alert" and args.days <= 0:
        parser.error("--days must be greater than 0")
    if args.command == "forecast" and args.days <= 0:
        parser.error("--days must be greater than 0")
    if args.command == "restock" and args.safety_days < 0:
        parser.error("--safety-days must be greater than or equal to 0")

    data_dir = Path(args.data_dir)
    out_dir = Path(args.out_dir)
    if not data_dir.exists():
        parser.error(f"data directory not found: {data_dir}")

    data = _load_data(data_dir=data_dir, out_dir=out_dir)

    if args.command == "sales":
        return _run_sales(data=data, out_dir=out_dir, args=args)
    if args.command == "inventory":
        return _run_inventory(data=data, out_dir=out_dir, args=args)
    if args.command == "alert":
        return _run_alert(data=data, out_dir=out_dir, args=args)
    if args.command == "forecast":
        return _run_forecast(data=data, out_dir=out_dir, args=args)
    if args.command == "restock":
        return _run_restock(data=data, out_dir=out_dir, args=args)
    parser.error(f"Unknown command: {args.command}")
    return 2
