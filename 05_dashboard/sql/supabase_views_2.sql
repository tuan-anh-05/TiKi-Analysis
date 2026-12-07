-- =============================================================================
-- Bổ sung cho dashboard_v2 (giai đoạn 2): chạy 1 lần trong Supabase → SQL Editor, SAU supabase_views.sql.
-- Chỉ tạo view / materialized view mới, không sửa hay xóa bảng gốc. Chạy lại nhiều lần vẫn an toàn.
--   1) vw_dash_product_prev   : số liệu sản phẩm ở snapshot THÁNG ĐẦU (để lọc theo tháng và so sánh giữa các tháng)
--   2) vw_dash_seller_cmp     : so sánh giá Tiki Trading (1P) với người bán khác (3P) trên cùng một sản phẩm
--   3) mv_dash_review_trust   : độ tin cậy đánh giá (đã mua hàng, có hình ảnh) theo số sao, danh mục, tháng
--   4) mv_dash_price_cat_day  : giá niêm yết và mức giảm giá theo danh mục × ngày (phát hiện "tăng giá trước sale")
-- =============================================================================

-- 1) Snapshot tháng đầu của từng sản phẩm (tháng mới nhất đã có trong vw_dash_product).
create or replace view public.vw_dash_product_prev as
select d.product_id,
       coalesce(d.all_time_quantity_sold, 0) as all_time_quantity_sold,
       coalesce(d.rating_average, 0)         as rating_average,
       coalesce(d.review_count, 0)           as review_count,
       d.crawl_date                          as ym,
       (select max(crawl_date) from public.product_detail) as cur_ym
from public.product_detail d
where d.crawl_date = (select min(crawl_date) from public.product_detail);

-- 2) Giá 1P so với 3P: với mỗi sản phẩm vừa có Tiki Trading (seller_id = 1) vừa có người bán khác ở snapshot mới nhất,
--    so giá thấp nhất của người bán khác với giá Tiki Trading. gap_pct > 0 nghĩa là người bán khác đắt hơn Tiki Trading.
--    Dòng category_id IS NULL là tổng toàn bộ danh mục. Chọn danh mục theo quy tắc của vw_dash_product.
create or replace view public.vw_dash_seller_cmp as
with m as (select max(crawl_date) as ym from public.product_seller),
s as (
  select ps.product_id, ps.seller_id, ps.seller_price
  from public.product_seller ps, m
  where ps.crawl_date = m.ym and ps.seller_price > 0
),
one as (select product_id, min(seller_price) as p1 from s where seller_id = 1  group by product_id),
oth as (select product_id, min(seller_price) as p3 from s where seller_id <> 1 group by product_id),
cur_cat as (
  select distinct on (l.product_id) l.product_id, l.category_id
  from public.dim_product_listing l
  order by l.product_id, l.crawl_date desc, l.category_id
)
select c.category_id,
       max(k.name)                                                              as category_name,
       count(*)                                                                 as n_pairs,
       count(*) filter (where oth.p3 < one.p1)                                  as n_3p_cheaper,
       count(*) filter (where oth.p3 > one.p1)                                  as n_3p_dearer,
       round((percentile_cont(0.5) within group
              (order by (oth.p3::numeric / one.p1 - 1) * 100))::numeric, 2)     as gap_pct
from one
join oth     on oth.product_id = one.product_id
join cur_cat c on c.product_id = one.product_id
left join public.dim_category k on k.category_id = c.category_id
where c.category_id <> 11312
group by grouping sets ((c.category_id), ());

-- 3) Độ tin cậy của đánh giá. Bỏ trùng review_id giữa các seller_product_id.
--    bucket: 1 = 1–2★, 2 = 3★, 3 = 4–5★. Có 3 kiểu dòng: theo danh mục (g_cat = 0), theo tháng (g_ym = 0), toàn bộ (cả hai = 1).
--    ym = 'khong-ro' khi đánh giá không có ngày tạo.
create materialized view if not exists public.mv_dash_review_trust as
with r as (
  select distinct on (review_id, product_id)
         review_id, product_id, rating, purchased, is_photo,
         coalesce(to_char(review_created_at, 'YYYY-MM'), 'khong-ro') as ym
  from public.fact_review
  order by review_id, product_id
),
cur_cat as (
  select distinct on (l.product_id) l.product_id, l.category_id
  from public.dim_product_listing l
  order by l.product_id, l.crawl_date desc, l.category_id
)
select c.category_id, r.ym,
       case when r.rating <= 2 then 1 when r.rating = 3 then 2 else 3 end as bucket,
       grouping(c.category_id) as g_cat,
       grouping(r.ym)          as g_ym,
       count(*)                                  as n,
       count(*) filter (where r.purchased)       as n_purchased,
       count(*) filter (where r.is_photo)        as n_photo
from r
left join cur_cat c on c.product_id = r.product_id
group by grouping sets ((c.category_id, (case when r.rating <= 2 then 1 when r.rating = 3 then 2 else 3 end)),
                        (r.ym,          (case when r.rating <= 2 then 1 when r.rating = 3 then 2 else 3 end)),
                        ((case when r.rating <= 2 then 1 when r.rating = 3 then 2 else 3 end)));

-- 4) Giá niêm yết theo danh mục × ngày. Mỗi sản phẩm chỉ lấy một seller_product_id (nhỏ nhất), như mv_dash_daily_series.
--    Mốc so sánh (lp0, p0) là giá niêm yết / giá bán của chính sản phẩm đó ở ngày đầu tiên có dữ liệu.
--      list_idx    : giá niêm yết trung bình so với ngày đầu (100 = không đổi; > 100 = người bán nâng giá niêm yết)
--      price_idx   : giá bán trung bình so với ngày đầu
--      disc_listed : % giảm giá hiển thị trung bình (discount_rate)
--      disc_vs_base: % giảm giá THỰC so với giá niêm yết ngày đầu — thấp hơn disc_listed khi giá niêm yết đã bị nâng lên
--      n_list_up   : số sản phẩm có giá niêm yết cao hơn ngày đầu từ 3% trở lên
create materialized view if not exists public.mv_dash_price_cat_day as
with pick as (
  select distinct on (product_id) product_id, seller_product_id
  from public.fact_daily_price
  order by product_id, seller_product_id
),
f as (
  select f.product_id, f.crawl_date, f.category_id, f.price, f.list_price, f.discount_rate,
         first_value(f.list_price) over w as lp0,
         first_value(f.price)      over w as p0
  from public.fact_daily_price f
  join pick p on p.product_id = f.product_id and p.seller_product_id = f.seller_product_id
  where f.category_id <> 11312 and f.price > 0 and f.list_price > 0
  window w as (partition by f.product_id order by f.crawl_date)
)
select f.category_id,
       max(k.name)                                                         as category_name,
       f.crawl_date,
       count(*)                                                            as n,
       round(avg(f.discount_rate)::numeric, 3)                             as disc_listed,
       round(avg(100.0 * (1 - f.price::numeric / f.lp0))::numeric, 3)      as disc_vs_base,
       round(avg(100.0 * f.list_price / f.lp0)::numeric, 3)                as list_idx,
       round(avg(100.0 * f.price / f.p0)::numeric, 3)                      as price_idx,
       count(*) filter (where f.list_price > f.lp0 * 1.03)                 as n_list_up,
       count(*) filter (where f.discount_rate > 0)                         as n_disc
from f
left join public.dim_category k on k.category_id = f.category_id
group by f.category_id, f.crawl_date;

create unique index if not exists ux_mv_dash_price_cat_day on public.mv_dash_price_cat_day (category_id, crawl_date);

grant select on public.vw_dash_product_prev   to anon, authenticated;
grant select on public.vw_dash_seller_cmp     to anon, authenticated;
grant select on public.mv_dash_review_trust   to anon, authenticated;
grant select on public.mv_dash_price_cat_day  to anon, authenticated;

-- Làm mới sau mỗi lần nạp dữ liệu mới:
--   refresh materialized view public.mv_dash_review_trust;
--   refresh materialized view concurrently public.mv_dash_price_cat_day;
