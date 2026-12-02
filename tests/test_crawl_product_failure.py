import importlib.util
import tempfile
import unittest
from pathlib import Path


def load_crawl_product():
    script_path = Path(__file__).resolve().parents[1] / "01_craw_data" / "product" / "crawl_product.py"
    spec = importlib.util.spec_from_file_location("crawl_product_under_test", script_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CrawlProductFailureTests(unittest.TestCase):
    def test_crawl_product_ids_raises_when_all_categories_fail(self):
        mod = load_crawl_product()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod.CATEGORIES_FILE = root / "category.csv"
            mod.INPUT_FILE = root / "product.csv"
            mod.CATEGORIES_FILE.write_text(
                "category_id,name,src,urlKey\n1,Cat A,c1,cat-a\n2,Cat B,c2,cat-b\n",
                encoding="utf-8",
            )

            def always_fail(params, retries=3):
                raise RuntimeError("mock proxy connection refused")

            mod.fetch_listing = always_fail
            with self.assertRaises(RuntimeError):
                mod.crawl_product_ids()

    def test_crawl_product_ids_aborts_early_after_five_consecutive_page1_failures(self):
        mod = load_crawl_product()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod.CATEGORIES_FILE = root / "category.csv"
            mod.INPUT_FILE = root / "product.csv"
            rows = ["category_id,name,src,urlKey"] + [
                f"{i},Cat {i},c{i},cat-{i}" for i in range(1, 11)
            ]
            mod.CATEGORIES_FILE.write_text("\n".join(rows) + "\n", encoding="utf-8")

            calls = 0

            def always_fail(params, retries=3):
                nonlocal calls
                calls += 1
                raise RuntimeError("mock proxy connection refused")

            mod.fetch_listing = always_fail
            with self.assertRaises(RuntimeError):
                mod.crawl_product_ids()
            self.assertEqual(calls, 5)


if __name__ == "__main__":
    unittest.main()
