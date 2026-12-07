"""
Xuất dữ liệu cho Dashboard từ Supabase PostgREST API bằng Python thuần túy.
Thay thế export_data_supabase.ps1 và supabase_client.ps1.
"""

from datetime import datetime, timedelta
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import time
import requests

VOUCHER = 11312  # danh mục Voucher luôn bị loại khỏi phân tích (không phải hàng hóa)


def read_dotenv(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy {path}. Sao chép .env.example thành .env và điền SUPABASE_URL, SUPABASE_KEY.")
    cfg = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, val = line.partition("=")
        if sep:
            cfg[key.strip()] = val.strip().strip("\"'")
    for k in ["SUPABASE_URL", "SUPABASE_KEY"]:
        if not cfg.get(k):
            raise ValueError(f"Thiếu {k} trong {path}")
    return cfg


def get_supabase_rows(cfg: dict, table: str, query: str, page_size: int = 1000) -> list:
    base_url = cfg["SUPABASE_URL"].rstrip("/") + f"/rest/v1/{table}?{query}"
    headers = {
        "apikey": cfg["SUPABASE_KEY"],
        "Prefer": "count=exact",
    }
    rows = []
    offset = 0
    total = None

    while True:
        url = f"{base_url}&limit={page_size}&offset={offset}"
        resp = None
        for attempt in range(1, 4):
            try:
                resp = requests.get(url, headers=headers, timeout=120)
                resp.raise_for_status()
                break
            except Exception as e:
                if attempt >= 3:
                    raise RuntimeError(f"Lỗi khi tải bảng '{table}' từ Supabase: {e}")
                time.sleep(2 * attempt)

        page = resp.json()
        n = len(page)
        if n > 0:
            rows.extend(page)

        cr = resp.headers.get("Content-Range", "")
        m = re.search(r"/(\d+)$", cr)
        if m:
            total = int(m.group(1))

        offset += n
        if n == 0 or (total is not None and offset >= total):
            break

    if total is not None and len(rows) != total:
        print(f"[CẢNH BÁO] '{table}': nhận {len(rows)} dòng nhưng server báo tổng {total}")
    return rows


def export_data_supabase():
    t0 = time.time()
    dash_dir = Path(__file__).resolve().parents[1]
    env_file = dash_dir / ".env"
    cfg = read_dotenv(env_file)
    out_file = dash_dir / "data.json"

    d_from = cfg.get("DAILY_FROM") or (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    d_to = cfg.get("DAILY_TO") or datetime.now().strftime("%Y-%m-%d")

    print("[Supabase] 1. Đang tải dữ liệu sản phẩm (vw_dash_product)...")
    prod = get_supabase_rows(cfg, "vw_dash_product", f"select=*&category_id=neq.{VOUCHER}&order=product_id")

    cats, cat_idx = [], {}
    brands, brand_idx = [], {}
    p_flat = []
    names = []
    pid_idx = {}

    for i, r in enumerate(prod):
        cid = str(r["category_id"]) if r.get("category_id") is not None else ""
        if cid not in cat_idx:
            cat_idx[cid] = len(cats)
            cats.append(r.get("category_name") or "")

        b = str(r.get("brand_name") or "").strip() or "OEM"
        if b not in brand_idx:
            brand_idx[b] = len(brands)
            brands.append(b)

        sold = float(r.get("all_time_quantity_sold") or 0)
        rc = float(r.get("review_count") or 0)
        ra = float(r.get("rating_average") or 0.0)

        p_flat.extend([
            cat_idx[cid],
            int(r["seller_group"]) if r.get("seller_group") is not None else 2,
            round(float(r["seller_price"])) if r.get("seller_price") is not None else -1,
            sold,
            round(ra, 1),
            int(rc),
            brand_idx[b],
            int(r.get("created_year") or 0),
        ])

        nm = str(r.get("product_name") or "")
        if len(nm) > 90:
            nm = nm[:88] + "…"
        names.append(nm if (sold > 0 or rc > 0) else "")

        pid_idx[str(r["product_id"])] = i

    print("[Supabase] 2. Đang tải chuỗi giá theo ngày (mv_dash_daily_series)...")
    dy_flat = []
    dy_products = 0
    dd_json = None
    use_series = False

    try:
        ser = get_supabase_rows(cfg, "mv_dash_daily_series", "select=product_id,d0,nd,series&order=product_id")
        n_days = 0
        d0 = ""
        for r in ser:
            pk = str(r["product_id"])
            if pk not in pid_idx:
                continue
            n_days = int(r["nd"])
            d0 = str(r["d0"])
            series_tokens = [int(x) for x in str(r["series"]).split(",") if x.strip()]
            if len(series_tokens) != n_days:
                raise ValueError(f"Chuỗi của sản phẩm {pk} không đủ {n_days} ngày")
            dy_flat.append(pid_idx[pk])
            dy_flat.extend(series_tokens)
            dy_products += 1

        if dy_products > 0:
            dd_json = {"d0": d0[:10], "n": n_days}
            use_series = True
    except Exception as e:
        print(f"[CẢNH BÁO] Bỏ qua chuỗi giá theo ngày từ Supabase: {e}")

    # Fallback cửa sổ cố định nếu không có series
    d_flat = []
    seen_daily = set()
    if not use_series:
        print("[Supabase] 3. Tải dữ liệu giá cố định (vw_daily_price_analysis)...")
        daily = get_supabase_rows(
            cfg,
            "vw_daily_price_analysis",
            f"select=product_id,seller_product_id,category_id,crawl_date,discount_rate,all_time_quantity_sold,inventory_status&crawl_date=in.({d_from},{d_to})&category_id=neq.{VOUCHER}&order=id"
        )
        a, z = {}, {}
        for r in daily:
            k = f"{r['product_id']}_{r['seller_product_id']}"
            if r["crawl_date"] == d_from:
                a[k] = r
            elif r["crawl_date"] == d_to:
                z[k] = r

        for k in sorted(z.keys()):
            r = z[k]
            pk = str(r["product_id"])
            if pk not in pid_idx or pk in seen_daily:
                continue
            seen_daily.add(pk)
            delta = -1
            if k in a:
                q0 = float(a[k].get("all_time_quantity_sold") or 0)
                q1 = float(r.get("all_time_quantity_sold") or 0)
                if q0 > 0 and q1 >= q0 and (q1 - q0) < 5000:
                    delta = int(q1 - q0)
            oos = 1 if str(r.get("inventory_status") or "").strip().lower() == "out_of_stock" else 0
            disc = round(float(r.get("discount_rate") or 0))
            d_flat.extend([pid_idx[pk], disc, delta, oos])

    print("[Supabase] 4. Đang tải số sao đánh giá (mv_dash_review_stars)...")
    rs_flat = []
    rs_products = 0
    try:
        stars = get_supabase_rows(cfg, "mv_dash_review_stars", "select=product_id,r1,r2,r3,r4,r5&order=product_id")
        for r in stars:
            pk = str(r["product_id"])
            if pk not in pid_idx:
                continue
            rs_flat.extend([
                pid_idx[pk],
                int(r.get("r1") or 0),
                int(r.get("r2") or 0),
                int(r.get("r3") or 0),
                int(r.get("r4") or 0),
                int(r.get("r5") or 0),
            ])
            rs_products += 1
    except Exception as e:
        print(f"[CẢNH BÁO] Không tải được review stars: {e}")

    print("[Supabase] 5. Đang tải khía cạnh phàn nàn (mv_dash_review_aspect)...")
    asp_flat = []
    asp_products = 0
    try:
        asp = get_supabase_rows(cfg, "mv_dash_review_aspect", "select=product_id,neg_total,a1,a2,a3,a4,a5,a6,a7&order=product_id")
        for r in asp:
            pk = str(r["product_id"])
            if pk not in pid_idx:
                continue
            asp_flat.extend([
                pid_idx[pk],
                int(r.get("neg_total") or 0),
                int(r.get("a1") or 0),
                int(r.get("a2") or 0),
                int(r.get("a3") or 0),
                int(r.get("a4") or 0),
                int(r.get("a5") or 0),
                int(r.get("a6") or 0),
                int(r.get("a7") or 0),
            ])
            asp_products += 1
    except Exception as e:
        print(f"[INFO] Bỏ qua khía cạnh phàn nàn: {e}")

    # ---- Các nguồn bổ sung (sql/supabase_views_2.sql). Mỗi nguồn là tuỳ chọn: chưa tạo view thì bỏ qua, giao diện hiện khung "Chờ dữ liệu". ----
    def num(v, nd=2):
        if v is None or str(v) == "":
            return 0
        x = round(float(v), nd)
        return int(x) if x == int(x) else x

    # Snapshot THÁNG ĐẦU của từng sản phẩm: [chỉ số SP, đã bán, điểm, lượt đánh giá]; mo = {prev, cur}
    pm_flat, mo_json = [], None
    try:
        prev = get_supabase_rows(cfg, "vw_dash_product_prev", "select=product_id,all_time_quantity_sold,rating_average,review_count,ym,cur_ym&order=product_id")
        ym_prev = ym_cur = ""
        for r in prev:
            pk = str(r["product_id"])
            if pk not in pid_idx:
                continue
            ym_prev, ym_cur = str(r["ym"]), str(r["cur_ym"])
            pm_flat.extend([pid_idx[pk], float(r.get("all_time_quantity_sold") or 0), round(float(r.get("rating_average") or 0), 1), int(r.get("review_count") or 0)])
        if pm_flat and ym_prev and ym_cur and ym_prev != ym_cur:
            mo_json = {"prev": ym_prev, "cur": ym_cur}
        else:
            pm_flat = []
    except Exception as e:
        print(f"[INFO] Bỏ qua snapshot tháng đầu: {e}")

    # Giá Tiki Trading (1P) so với người bán khác (3P); n rỗng = tổng tất cả danh mục
    sc_list = []
    try:
        for r in get_supabase_rows(cfg, "vw_dash_seller_cmp", "select=category_id,category_name,n_pairs,n_3p_cheaper,n_3p_dearer,gap_pct&order=n_pairs.desc"):
            sc_list.append({"n": "" if r.get("category_id") is None else str(r.get("category_name") or ""), "np": int(r["n_pairs"]),
                            "ch": int(r["n_3p_cheaper"]), "de": int(r["n_3p_dearer"]), "g": float(r["gap_pct"]) if r.get("gap_pct") is not None else 0})
    except Exception as e:
        print(f"[INFO] Bỏ qua so sánh 1P/3P: {e}")

    # Độ tin cậy của đánh giá: bucket 1 = 1-2 sao, 2 = 3 sao, 3 = 4-5 sao; mỗi dòng [..., số đánh giá, đã mua hàng, có hình ảnh]
    rt_json = None
    try:
        rt = get_supabase_rows(cfg, "mv_dash_review_trust", "select=category_id,ym,bucket,g_cat,g_ym,n,n_purchased,n_photo&order=category_id,ym,bucket")
        r_cat, r_mon, r_all = [], [], []
        for r in rt:
            tail = [int(r["n"]), int(r["n_purchased"]), int(r["n_photo"])]
            if int(r["g_cat"]) == 0:
                ck = str(r["category_id"])
                if ck in cat_idx:
                    r_cat.append([cat_idx[ck], int(r["bucket"])] + tail)
            elif int(r["g_ym"]) == 0:
                r_mon.append([str(r["ym"]), int(r["bucket"])] + tail)
            else:
                r_all.append([int(r["bucket"])] + tail)
        if rt:
            rt_json = {"cat": r_cat, "mon": r_mon, "all": r_all}
    except Exception as e:
        print(f"[INFO] Bỏ qua độ tin cậy đánh giá: {e}")

    # Giá niêm yết x danh mục x ngày; rows phẳng 9 số/dòng: [chỉ số danh mục, chỉ số ngày, n, % giảm hiển thị, % giảm thực,
    # chỉ số giá niêm yết, chỉ số giá bán, số SP nâng giá niêm yết >= 3%, số SP đang giảm giá]
    pc_json = None
    try:
        pc = get_supabase_rows(cfg, "mv_dash_price_cat_day", "select=category_id,category_name,crawl_date,n,disc_listed,disc_vs_base,list_idx,price_idx,n_list_up,n_disc&order=category_id,crawl_date")
        if pc:
            pd0 = min(str(r["crawl_date"])[:10] for r in pc)
            pd0_dt = datetime.strptime(pd0, "%Y-%m-%d")
            pc_cats, pc_idx, rows = [], {}, []
            for r in pc:
                ck = str(r["category_id"])
                if ck not in pc_idx:
                    pc_idx[ck] = len(pc_cats)
                    pc_cats.append(str(r.get("category_name") or ""))
                day = (datetime.strptime(str(r["crawl_date"])[:10], "%Y-%m-%d") - pd0_dt).days
                rows.extend([pc_idx[ck], day, int(r["n"]), num(r.get("disc_listed")), num(r.get("disc_vs_base")), num(r.get("list_idx")),
                             num(r.get("price_idx")), int(r["n_list_up"]), int(r["n_disc"])])
            pc_json = {"d0": pd0, "cats": pc_cats, "rows": rows}
    except Exception as e:
        print(f"[INFO] Bỏ qua giá niêm yết theo danh mục: {e}")

    data = {
        "cats": cats,
        "brands": brands,
        "names": names,
        "p": p_flat,
        "d": d_flat,
        "rs": rs_flat,
        "asp": asp_flat,
        "dd": dd_json,
        "dy": dy_flat,
        "pm": pm_flat,
        "mo": mo_json,
        "sc": sc_list,
        "rt": rt_json,
        "pc": pc_json,
    }

    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    file_size_mb = out_file.stat().st_size / (1024 * 1024)
    print(f"\n[SUPABASE HOÀN TẤT] products={len(prod)} cats={len(cats)} brands={len(brands)} daily_series={dy_products} review_stars={rs_products} aspect={asp_products} prev_month={len(pm_flat) // 4} seller_cmp={len(sc_list)} review_trust={0 if rt_json is None else len(rt_json["cat"]) + len(rt_json["mon"]) + len(rt_json["all"])} price_cat_day={0 if pc_json is None else len(pc_json["rows"]) // 9} size={file_size_mb:.2f}MB (trong {time.time()-t0:.2f}s)")


if __name__ == "__main__":
    export_data_supabase()
