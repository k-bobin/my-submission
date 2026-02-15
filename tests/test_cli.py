from __future__ import annotations

import contextlib
import csv
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from src.cli import main
from src.data_loader import DataLoader


class GlowCliTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.repo_root = Path(__file__).resolve().parents[1]
        cls.data_dir = cls.repo_root / "data"

    def _run_cli(self, args: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        original_cwd = Path.cwd()
        try:
            if cwd is not None:
                os.chdir(cwd)
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                try:
                    exit_code = main(args)
                except SystemExit as system_exit:
                    exit_code = int(system_exit.code)
        finally:
            os.chdir(original_cwd)
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def test_data_loader_reads_channel_subdirectories(self) -> None:
        loader = DataLoader(data_dir=self.data_dir)
        data = loader.load_all()

        self.assertGreater(len(data.dim_product), 0)
        self.assertGreater(len(data.fact_order_line), 0)
        self.assertGreater(len(data.fact_inventory_snapshot), 0)

        ingest_sources = {row["ingest_source"] for row in data.fact_order_line}
        self.assertSetEqual(
            ingest_sources,
            {
                "amazon_orders.csv",
                "shopee_orders.csv",
                "shopify_orders.csv",
                "tiktok_orders.csv",
            },
        )

    def test_sales_output_headers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            out_dir = Path(temp_dir) / "out"
            code, stdout, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "sales",
                    "--channel",
                    "amazon",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("net_qty", stdout)
        self.assertIn("net_line_revenue_usd", stdout)
        self.assertNotIn("order_lines", stdout)

    def test_alert_uses_simple_method_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            out_dir = Path(temp_dir) / "out"
            code, stdout, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "alert",
                    "--days",
                    "14",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("method=simple", stdout)

    def test_alert_invalid_days(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            out_dir = Path(temp_dir) / "out"
            code, _, stderr = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "alert",
                    "--days",
                    "0",
                ]
            )
        self.assertEqual(code, 2)
        self.assertIn("--days must be greater than 0", stderr)

    def test_forecast_runs_with_filters(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            out_dir = Path(temp_dir) / "out"
            code, stdout, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "forecast",
                    "--days",
                    "14",
                    "--warehouse",
                    "SG",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("Forecast summary for next 14 days", stdout)
        self.assertIn("simple_forecast_qty", stdout)

    def test_restock_runs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            out_dir = Path(temp_dir) / "out"
            code, stdout, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "restock",
                ]
            )
        self.assertEqual(code, 0)
        self.assertTrue(
            ("Restock recommendations" in stdout)
            or ("No restock recommendations were found" in stdout)
        )

    def test_inventory_fills_zero_stock_for_sold_products_missing_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            temp_data_dir = temp_path / "data"
            shutil.copytree(self.data_dir, temp_data_dir)

            inventory_path = temp_data_dir / "inventory_snapshot.csv"
            with inventory_path.open("r", encoding="utf-8", newline="") as file:
                reader = csv.DictReader(file)
                fieldnames = reader.fieldnames or []
                rows = list(reader)

            removed = False
            remaining_rows = []
            for row in rows:
                if (
                    not removed
                    and row.get("warehouse") == "US-LA"
                    and row.get("sku") == "GLOW-VCS-001"
                ):
                    removed = True
                    continue
                remaining_rows.append(row)
            self.assertTrue(removed)

            with inventory_path.open("w", encoding="utf-8", newline="") as file:
                writer = csv.DictWriter(file, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(remaining_rows)

            out_dir = temp_path / "out"
            code, _, _ = self._run_cli(
                [
                    "--data-dir",
                    str(temp_data_dir),
                    "--out-dir",
                    str(out_dir),
                    "inventory",
                    "--warehouse",
                    "US-LA",
                    "--save-result",
                ],
                cwd=temp_path,
            )
            self.assertEqual(code, 0)

            result_files = sorted(
                (temp_path / "result").glob("inventory_warehouse-US-LA_product-*_*.csv")
            )
            self.assertGreaterEqual(len(result_files), 1)
            with result_files[-1].open("r", encoding="utf-8", newline="") as file:
                rows = list(csv.DictReader(file))

            zero_stock_row = next((row for row in rows if row.get("product_id") == "GLOW-001"), None)
            self.assertIsNotNone(zero_stock_row)
            self.assertEqual(zero_stock_row["quantity_on_hand"], "0")
            self.assertEqual(zero_stock_row["quantity_reserved"], "0")
            self.assertEqual(zero_stock_row["quantity_available_cal"], "0")

    def test_save_result_files_for_forecast_and_restock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            out_dir = temp_path / "out"

            forecast_code, _, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "forecast",
                    "--save-result",
                ],
                cwd=temp_path,
            )
            self.assertEqual(forecast_code, 0)

            restock_code, _, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "restock",
                    "--save-result",
                    "--result-format",
                    "json",
                ],
                cwd=temp_path,
            )
            self.assertEqual(restock_code, 0)

            result_files = list((temp_path / "result").glob("*"))
            self.assertTrue(
                any(path.name.startswith("forecast_") and path.suffix == ".csv" for path in result_files)
            )
            self.assertTrue(
                any(path.name.startswith("restock_") and path.suffix == ".json" for path in result_files)
            )

    def test_alert_save_result_filename_uses_default_simple_method(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            out_dir = temp_path / "out"

            code, _, _ = self._run_cli(
                [
                    "--data-dir",
                    str(self.data_dir),
                    "--out-dir",
                    str(out_dir),
                    "alert",
                    "--days",
                    "14",
                    "--save-result",
                ],
                cwd=temp_path,
            )
            self.assertEqual(code, 0)
            result_files = list((temp_path / "result").glob("alert_days-14_*.csv"))
            self.assertGreaterEqual(len(result_files), 1)


if __name__ == "__main__":
    unittest.main()
