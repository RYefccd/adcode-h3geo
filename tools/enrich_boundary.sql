-- ============================================================================
-- enrich_boundary.sql —— 边界格富集：多 owner claim 集 + res9 精度下钻
-- 输入: data/h3_cells_res8.parquet(boundary=1 主声明) + data/districts_raw.json(几何)
--       + data/h3_cells_res8.sqlite(admin_names 名称)
-- 输出: 主库 SQLite 新增两表（主表 h3_cells_res8 零改动，兼容性不破坏）:
--   h3_boundary_claims     边界格多 owner 声明集 (h3, adcode, is_primary, votes, source)
--   h3_cells_res9_boundary 边界格 res9 子格精判 (h3_res9 PK, adcode, parent_h3, boundary)
--   dataset_meta += 两行行数
-- 语义:
--   claim = 中心命中(d 格心在县内) ∨ 7 点投票 ≥4(格心+6 顶点, GEOS contains 不含边界)
--   is_primary = claim 的 adcode 与主表 boundary=1 行一致（面积升序先到先得的胜者）
--   res9 子格: 格心 PIP 全县判定（bbox 预筛），未命中 → 继承父格主声明(boundary=1)
-- ============================================================================
.bail on

SET memory_limit = '4GB';
SET threads = 4;
SET temp_directory = 'D:/dataset/adcode-h3geo/tmp';
SET preserve_insertion_order = false;

LOAD h3;
LOAD spatial;
ATTACH 'data/h3_cells_res8.sqlite' AS s (TYPE SQLITE);

-- 可重跑：先清富集表与 meta 行
DROP TABLE IF EXISTS s.h3_boundary_claims;
DROP TABLE IF EXISTS s.h3_cells_res9_boundary;
DELETE FROM s.dataset_meta WHERE key IN ('boundary_claim_rows', 'res9_boundary_rows');

-- ① 边界格主声明（Python 主分支产物为准）
CREATE OR REPLACE TABLE bcells AS
SELECT h3, adcode AS primary_adcode
FROM read_parquet('data/h3_cells_res8.parquet')
WHERE boundary = 1;

-- ② 单元与 parts（同 build_h3_duckdb.sql 的防御路径）
CREATE OR REPLACE TABLE units AS
WITH raw AS (
    SELECT CAST(d.adcode AS VARCHAR) AS adcode,
           st_geomfromgeojson(CAST(d.geometry AS VARCHAR)) AS g
    FROM read_json('data/districts_raw.json',
                   columns = {adcode: 'VARCHAR', name: 'VARCHAR',
                              parent: 'VARCHAR', geometry: 'JSON'}) d
), fixed AS (
    SELECT adcode, CASE WHEN st_isvalid(g) THEN g ELSE st_makevalid(g) END AS geom FROM raw
)
SELECT adcode, geom,
       st_xmin(geom) AS xmin, st_xmax(geom) AS xmax,
       st_ymin(geom) AS ymin, st_ymax(geom) AS ymax
FROM fixed;

CREATE OR REPLACE TABLE parts AS
SELECT u.adcode, p.part.geom AS part_geom,
       st_xmin(p.part.geom) AS pxmin, st_xmax(p.part.geom) AS pxmax,
       st_ymin(p.part.geom) AS pymin, st_ymax(p.part.geom) AS pymax
FROM units u, unnest(st_dump(u.geom)) AS p(part)
WHERE strpos(upper(CAST(st_geometrytype(p.part.geom) AS VARCHAR)), 'POLYGON') > 0;

-- ③ 候选 pair：边界格 × bbox 相交的县 part（cell bbox 用格心 ±0.006° 代理，res8 格跨 ~0.005°）
CREATE OR REPLACE TABLE pairs AS
SELECT DISTINCT b.h3, b.primary_adcode, p.adcode AS claim_adcode
FROM bcells b
JOIN parts p ON p.pxmin <= h3_cell_to_lng(b.h3) + 0.006 AND p.pxmax >= h3_cell_to_lng(b.h3) - 0.006
            AND p.pymin <= h3_cell_to_lat(b.h3) + 0.006 AND p.pymax >= h3_cell_to_lat(b.h3) - 0.006;

-- ④ 7 点样本（格心 + 6 顶点，WKT 第 7 对闭合弃用）+ 中心命中 + 顶点投票
CREATE OR REPLACE TABLE pair_eval AS
WITH v AS (
    SELECT p.h3, p.primary_adcode, p.claim_adcode,
           h3_cell_to_lat(p.h3) AS clat, h3_cell_to_lng(p.h3) AS clng,
           h3_cell_to_boundary_wkt(p.h3) AS bwkt
    FROM pairs p
), pts AS (
    SELECT h3, primary_adcode, claim_adcode, clat, clng,
           list_slice(regexp_extract_all(bwkt, '(-?[0-9.]+) (-?[0-9.]+)'), 1, 6) AS vpairs
    FROM v
), flat AS (
    SELECT h3, primary_adcode, claim_adcode, clng AS px, clat AS py, 1 AS is_center FROM pts
    UNION ALL
    SELECT h3, primary_adcode, claim_adcode,
           CAST(split_part(vp, ' ', 1) AS DOUBLE), CAST(split_part(vp, ' ', 2) AS DOUBLE), 0
    FROM pts, unnest(vpairs) AS u(vp)
), judged AS (
    SELECT f.h3, f.primary_adcode, f.claim_adcode, f.is_center,
           st_contains(u.geom, CAST(st_point(f.px, f.py) AS GEOMETRY)) AS hit
    FROM flat f JOIN units u ON u.adcode = f.claim_adcode
)
SELECT h3, primary_adcode, claim_adcode,
       sum(CASE WHEN is_center AND hit THEN 1 ELSE 0 END) AS center_hit,
       sum(CASE WHEN NOT is_center AND hit THEN 1 ELSE 0 END) AS vertex_votes
FROM judged GROUP BY h3, primary_adcode, claim_adcode;

-- ⑤ claim 集：中心命中 ∨ 顶点投票 ≥4；**主表行 UNION 保底**（主声明按构造成立，
--    DuckDB GEOS 重算可能因版本差漏掉个别投票——实测 6 例）；is_primary = 与主表一致
CREATE OR REPLACE TABLE claim_union AS
SELECT h3, adcode, max(is_primary) AS is_primary,
       max(center_hit) AS center_hit, max(vertex_votes) AS vertex_votes
FROM (
    SELECT e.h3, e.claim_adcode AS adcode,
           CASE WHEN e.claim_adcode = e.primary_adcode THEN 1 ELSE 0 END AS is_primary,
           e.center_hit, e.vertex_votes
    FROM pair_eval e
    WHERE e.center_hit >= 1 OR e.vertex_votes >= 4
    UNION ALL
    SELECT h3, primary_adcode AS adcode, 1 AS is_primary, NULL, NULL FROM bcells
) GROUP BY h3, adcode;

CREATE OR REPLACE TABLE s.h3_boundary_claims AS
SELECT h3, adcode,
       CAST(is_primary AS INTEGER) AS is_primary,
       CAST(center_hit AS INTEGER) AS center_hit,
       CAST(vertex_votes AS INTEGER) AS vertex_votes,
       1 AS boundary
FROM claim_union;

-- ⑥ res9 子格：7 子格/边界格，格心 PIP 全县判定（bbox 预筛），未命中继承父主声明
CREATE OR REPLACE TABLE res9_kids AS
SELECT b.h3 AS parent_h3, b.primary_adcode,
       CAST(k AS BIGINT) AS h9,
       h3_cell_to_lat(CAST(k AS BIGINT)) AS lat, h3_cell_to_lng(CAST(k AS BIGINT)) AS lng
FROM bcells b, unnest(h3_cell_to_children(b.h3, 9)) AS t(k);

CREATE OR REPLACE TABLE res9_hit AS
SELECT h9, parent_h3, primary_adcode, hit_adcode FROM (
    SELECT k.h9, k.parent_h3, k.primary_adcode, u.adcode AS hit_adcode,
           row_number() OVER (PARTITION BY k.h9 ORDER BY u.adcode) AS rn
    FROM res9_kids k JOIN units u
      ON u.xmin <= k.lng AND u.xmax >= k.lng AND u.ymin <= k.lat AND u.ymax >= k.lat
    WHERE st_contains(u.geom, CAST(st_point(k.lng, k.lat) AS GEOMETRY))
) WHERE rn = 1;   -- 相邻县多边形边界微重叠时一子格双命中 → 按区划码字典序取一（确定性）

CREATE OR REPLACE TABLE s.h3_cells_res9_boundary AS
SELECT k.h9 AS h3, COALESCE(h.hit_adcode, k.primary_adcode) AS adcode,
       k.parent_h3, k.primary_adcode AS parent_adcode,
       CAST(CASE WHEN h.hit_adcode IS NOT NULL THEN 0 ELSE 1 END AS INTEGER) AS boundary
FROM res9_kids k LEFT JOIN res9_hit h ON k.h9 = h.h9;

-- ⑦ 统计
SELECT '=== 边界格富集统计 ===' AS note;
SELECT (SELECT count(*) FROM bcells) AS boundary_cells,
       (SELECT count(*) FROM s.h3_boundary_claims) AS claim_rows,
       (SELECT count(*) FROM s.h3_boundary_claims WHERE is_primary = 1) AS primary_rows,
       (SELECT count(*) FROM s.h3_boundary_claims WHERE is_primary = 0) AS alt_owner_rows,
       (SELECT count(*) FROM s.h3_cells_res9_boundary) AS res9_rows,
       (SELECT count(*) FROM s.h3_cells_res9_boundary WHERE boundary = 1) AS res9_unresolved;

INSERT INTO s.dataset_meta VALUES ('boundary_claim_rows',
    (SELECT CAST(count(*) AS VARCHAR) FROM s.h3_boundary_claims));
INSERT OR REPLACE INTO s.dataset_meta VALUES ('res9_boundary_rows',
    (SELECT CAST(count(*) AS VARCHAR) FROM s.h3_cells_res9_boundary));
