import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "04_orchestration" / "airflow" / "scripts"))
import minio_task


def load_module(name: str, relative_path: str):
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / relative_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakePaginator:
    def __init__(self, objects):
        self.objects = objects

    def paginate(self, Bucket, Prefix):
        contents = [{"Key": k, "Size": len(v)} for k, v in self.objects.items() if k.startswith(Prefix)]
        yield {"Contents": contents} if contents else {}


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_paginator(self, operation):
        return FakePaginator(self.objects)

    def head_object(self, Bucket, Key):
        return {"Metadata": {}}

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key])


class PipelineHardeningTests(unittest.TestCase):
    def test_process_product_keeps_all_valid_months_and_drops_invalid_dates(self):
        mod = load_module("process_product_under_test", "02_process_raw_data/product/process_product.py")
        df = pd.DataFrame({"product_id": [1, 2, 3, 4], "crawl_date": ["2026-10", "2026-11", "2026-12", "invalid"]})

        result = mod.filter_valid_months(df.copy())
        self.assertEqual(result["crawl_date"].tolist(), ["2026-10", "2026-11", "2026-12"])

    def test_minio_review_task_never_uploads_product_files_and_skip_modules_protects_product(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            data_root = Path(tmp)
            prod_dir = data_root / "01_craw_data" / "product"
            rev_dir = data_root / "01_craw_data" / "review"
            prod_dir.mkdir(parents=True)
            rev_dir.mkdir(parents=True)
            local_prod = prod_dir / "product_detail.csv"
            local_prod.write_text("in-progress-monthly-write", encoding="utf-8")
            (rev_dir / "product_review.csv").write_text("reviews", encoding="utf-8")

            with patch.object(minio_task, "DATA_ROOT", data_root):
                uploaded_rel = {p.relative_to(data_root).as_posix() for p in minio_task.tracked_paths("review")}
            self.assertEqual(uploaded_rel, {"01_craw_data/review/product_review.csv"})

            s3 = FakeS3({
                "current/bronze/product/product_detail.csv": b"old-minio-product",
                "current/bronze/daily_price/daily_price_history.csv": b"fresh-price",
            })
            with (
                patch.object(minio_task, "DATA_ROOT", data_root),
                patch.dict(os.environ, {"TIKI_SKIP_MODULES": "product"}),
            ):
                minio_task.download_current(s3, "preprocess")

            self.assertEqual(local_prod.read_text(encoding="utf-8"), "in-progress-monthly-write")
            self.assertEqual(
                (data_root / "01_craw_data" / "daily_price" / "daily_price_history.csv").read_text(encoding="utf-8"),
                "fresh-price",
            )

    def test_crawl_review_exits_nonzero_and_aborts_early_on_consecutive_network_errors(self):
        mod = load_module("crawl_review_under_test", "01_craw_data/review/crawl_review.py")
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            root = Path(tmp)
            prod_dir = root / "01_craw_data" / "product"
            prod_dir.mkdir(parents=True)
            rows = ["product_id,review_count,crawl_date"] + [f"{i},10,2026-11" for i in range(1, 25)]
            (prod_dir / "product_detail.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
            seller_rows = ["product_id,seller_product_id,seller_id,is_current_seller"] + [
                f"{i},{i*10},1,true" for i in range(1, 25)
            ]
            (prod_dir / "product_seller.csv").write_text("\n".join(seller_rows) + "\n", encoding="utf-8")

            calls = 0

            def always_error(session, params):
                nonlocal calls
                calls += 1
                return None, "error"

            with (
                patch.object(mod, "fetch_reviews_page", side_effect=always_error),
                patch.object(mod.time, "sleep"),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    mod.crawl_reviews(root)
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(calls, 15)

    def test_postgres_ddl_does_not_drop_views_cascade(self):
        ddl = (PROJECT_ROOT / "03_push_to_sql" / "create_tables_postgres.sql").read_text(encoding="utf-8")
        self.assertNotIn("DROP VIEW", ddl.upper())
        self.assertIn("CREATE OR REPLACE VIEW vw_product_performance", ddl)

    def test_process_product_appends_new_months_and_deduplicates_existing_keys(self):
        mod = load_module("process_product_append_test", "02_process_raw_data/product/process_product.py")
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            root = Path(tmp)
            raw_listing = root / "raw_product.csv"
            silver_listing = root / "silver_product.csv"

            # Lượt 1: tháng 2026-10
            raw_listing.write_text(
                "product_id,seller_product_id,category_id,crawl_date\n101,1001,10,2026-10\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TIKI_RUN_DATE": "2026-10-15"}):
                added_oct = mod.clean_product_listing(raw_listing, silver_listing)
            self.assertEqual(len(added_oct), 1)

            # Lượt 2: tháng 2026-11 -> phải giữ nguyên 2026-10 và nối thêm 2026-11
            raw_listing.write_text(
                "product_id,seller_product_id,category_id,crawl_date\n"
                "101,1001,10,2026-10\n"
                "101,1001,10,2026-11\n"
                "102,1002,10,2026-11\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TIKI_RUN_DATE": "2026-11-15"}):
                added_nov = mod.clean_product_listing(raw_listing, silver_listing)
            self.assertEqual(len(added_nov), 2)

            # Lượt 3: chạy lại có cả tháng cũ bị thiếu (2026-10), dòng đã có (2026-11) và tháng mới (2026-12)
            # -> phải nối thêm TẤT CẢ dòng chưa có ở mọi tháng (2026-10, 2026-11, 2026-12), không trùng khóa
            raw_listing.write_text(
                "product_id,seller_product_id,category_id,crawl_date\n"
                "101,1001,10,2026-10\n"
                "104,1004,10,2026-10\n"
                "101,1001,10,2026-11\n"
                "102,1002,10,2026-11\n"
                "103,1003,10,2026-11\n"
                "105,1005,10,2026-12\n",
                encoding="utf-8",
            )
            added_mixed = mod.clean_product_listing(raw_listing, silver_listing)
            self.assertEqual(len(added_mixed), 3)

            result = pd.read_csv(silver_listing, dtype=str)
            self.assertEqual(len(result), 6)
            self.assertEqual(sorted(result["crawl_date"].unique().tolist()), ["2026-10", "2026-11", "2026-12"])
            self.assertEqual(
                len(result.drop_duplicates(subset=["product_id", "seller_product_id", "category_id", "crawl_date"])),
                6,
            )


if __name__ == "__main__":
    unittest.main()
