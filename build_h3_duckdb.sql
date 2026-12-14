-- ============================================================================
-- build_h3_duckdb.sql —— DuckDB 分支构建（对比实验：与 build_h3.py 语义对齐）
-- 分支: duckdb-build    输出: data/h3_cells_res8_duckdb.parquet（不覆盖 Python 产物）
--
-- 忠实复刻 build_h3.py 的语义要点（stage-1 中心判定换 GEOS 平面语义）：
--   ① 单元按平面面积升序处理，格先到先得 → SQL: 每格取 area_rank 最小的 claim
--      （planar st_area ≙ shapely g.area；平局按 JSON 原序 unit_seq）
--   ② stage-1 中心判定 = GEOS st_contains（平面直边语义，替换 libh3 CENTER 的球面解释）
--      候选集 = libh3 overlap ∪ ring1 扩展（召回补偿）→ GEOS 逐格精判
--   ③ 7 点投票（格心 + 6 顶点，GEOS contains 不含边界点）≥4 → boundary=1
--      投票顶点已走全精度通道（WKB→st_astext；6 位小数旧版曾致 6 格投票翻转）
--   ✦ 两分支行级等价（2026-12-14 终局验证 diff=0，13,917,432 格逐行一致）：
--      center 判定同 GEOS st_contains + 投票点全精度通道 + force 网格同款地理步进
--      （⑧ 已对齐；此前 21×21 截断漏采样曾致澳门 820003 格 1 处残差）
--   ④ 零格单元密集采样（div=20，contains 点）强制归属，boundary=1，REPLACE 覆盖
-- 输入: data/districts_raw.json（DataV 县级 GeoJSON, GCJ-02）
-- ============================================================================
.bail on

SET memory_limit = '4GB';
SET threads = 4;
SET temp_directory = 'D:/dataset/adcode-h3geo/tmp';
SET preserve_insertion_order = false;

LOAD h3;
LOAD spatial;

-- ① 单元表（make_valid + 平面面积升序名次；平局按 JSON 原序）
CREATE OR REPLACE TABLE units AS
WITH raw AS (
    SELECT CAST(d.adcode AS VARCHAR) AS adcode,
           CAST(d.name AS VARCHAR) AS name,
           st_geomfromgeojson(CAST(d.geometry AS VARCHAR)) AS g,
           row_number() OVER () AS unit_seq
    FROM read_json('data/districts_raw.json',
                   columns = {adcode: 'VARCHAR', name: 'VARCHAR',
                              parent: 'VARCHAR', geometry: 'JSON'}) d
), fixed AS (
    SELECT adcode, name, unit_seq,
           CASE WHEN st_isvalid(g) THEN g ELSE st_makevalid(g) END AS geom
    FROM raw
)
SELECT adcode, name, geom,
       row_number() OVER (ORDER BY st_area(geom), unit_seq) AS area_rank
FROM fixed;

-- ② 拆 part（MULTIPOLYGON → 单 POLYGON；非面 part 丢弃——fence 同款防御）
CREATE OR REPLACE TABLE parts AS
SELECT u.adcode, u.area_rank, p.part.geom AS part_geom
FROM units u, unnest(st_dump(u.geom)) AS p(part)
WHERE strpos(upper(CAST(st_geometrytype(p.part.geom) AS VARCHAR)), 'POLYGON') > 0;

-- ③ 候选集：libh3 overlap（快速召回生成器）∪ ring1 扩展（补偿球面弯曲的召回缺口）
--    libh3 的球面解释会把长直边弯成大圆弧（50km 边偏差 ~49m，推断），overlap 集
--    可能漏掉 GEOS 平面语义下相交的边缘格——ring1 扩展召回，交由 GEOS 精判筛选
CREATE OR REPLACE TABLE overlap_cells AS
SELECT DISTINCT p.adcode, p.area_rank, CAST(c AS BIGINT) AS h3
FROM parts p,
     unnest(h3_polygon_wkb_to_cells_experimental(st_asbinary(p.part_geom), 8, 'overlap')) AS t(c);

CREATE OR REPLACE TABLE candidates AS
WITH expanded AS (
    SELECT adcode, area_rank, h3 FROM overlap_cells
    UNION
    SELECT o.adcode, o.area_rank, CAST(d AS BIGINT) AS h3
    FROM overlap_cells o, unnest(h3_grid_disk(o.h3, 1)) AS t(d)
)
SELECT DISTINCT adcode, area_rank, h3 FROM expanded;

-- ④ stage-1 声明：GEOS 中心判定（平面语义正确，替换 libh3 CENTER 的球面解释）
CREATE OR REPLACE TABLE center_claims AS
SELECT c.adcode, c.area_rank, c.h3, 0 AS boundary
FROM candidates c JOIN units u USING (adcode)
WHERE st_contains(u.geom, CAST(st_point(h3_cell_to_lng(c.h3), h3_cell_to_lat(c.h3)) AS GEOMETRY));

-- ⑤ 边界带候选：candidates − center（同 adcode 反连接）
CREATE OR REPLACE TABLE band_cells AS
SELECT DISTINCT c.adcode, c.area_rank, c.h3
FROM candidates c
WHERE NOT EXISTS (SELECT 1 FROM center_claims cc
                  WHERE cc.adcode = c.adcode AND cc.h3 = c.h3);

-- ⑤ 投票样本：格心 + 前 6 顶点
--    顶点精度通道（实测）：h3_cell_to_boundary_wkt 仅 6 位小数（~0.1m 舍入，曾致 3 格投票翻转）
--    → 改走 WKB → st_geomfromwkb → st_astext（全精度，与 Python 侧逐位一致）
CREATE OR REPLACE TABLE vote_points AS
WITH v AS (
    SELECT b.adcode, b.area_rank, b.h3,
           h3_cell_to_lat(b.h3) AS clat, h3_cell_to_lng(b.h3) AS clng,
           st_astext(st_geomfromwkb(h3_cell_to_boundary_wkb(b.h3))) AS bwkt
    FROM band_cells b
), pts AS (
    SELECT adcode, area_rank, h3, clat, clng,
           list_slice(regexp_extract_all(bwkt, '(-?[0-9.]+) (-?[0-9.]+)'), 1, 6) AS vpairs
    FROM v
)
SELECT adcode, area_rank, h3, clng AS px, clat AS py FROM pts
UNION ALL
SELECT adcode, area_rank, h3,
       CAST(split_part(vp, ' ', 1) AS DOUBLE), CAST(split_part(vp, ' ', 2) AS DOUBLE)
FROM pts, unnest(vpairs) AS u(vp);

-- ⑥ 投票判定（st_contains 与 shapely contains_xy 同为 GEOS，边界点语义一致）
--    v2.1.1：物化全量票数表（vote_counts），供 tier-3 双网追踪（overlap ∪ vote≥1）
CREATE OR REPLACE TABLE vote_counts AS
WITH hits AS (
    SELECT vp.adcode, vp.area_rank, vp.h3,
           st_contains(u.geom, CAST(st_point(vp.px, vp.py) AS GEOMETRY)) AS hit
    FROM vote_points vp JOIN units u USING (adcode)
)
SELECT adcode, area_rank, h3, sum(CASE WHEN hit THEN 1 ELSE 0 END) AS votes
FROM hits GROUP BY adcode, area_rank, h3;

CREATE OR REPLACE TABLE vote_claims AS
SELECT adcode, area_rank, h3, 1 AS boundary
FROM vote_counts WHERE votes >= 4;

-- ⑦ 每格取面积名次最小声明（= 面积升序先到先得）
CREATE OR REPLACE TABLE final AS
SELECT h3, adcode, boundary FROM (
    SELECT h3, adcode, boundary,
           row_number() OVER (PARTITION BY h3 ORDER BY area_rank) AS rn
    FROM (SELECT adcode, area_rank, h3, boundary FROM center_claims
          UNION ALL
          SELECT adcode, area_rank, h3, boundary FROM vote_claims)
) WHERE rn = 1;

-- ⑦.5 tier-3 覆盖兜底（v2.1.1 无漏保证）：overlap 神谕中未被任何声明认领的格
--      → 真实相交过滤（st_intersects）+ 最大相交面积裁决（US Census 式，boundary=1）
--      关闭投票平票与边缘 1-3 票碎片格的「点在县内却 miss」洞；⑧ force 仍可覆盖
CREATE OR REPLACE TABLE tier3_cells AS
WITH tracked AS (
    SELECT adcode, area_rank, h3 FROM overlap_cells
    UNION
    SELECT adcode, area_rank, h3 FROM vote_counts WHERE votes >= 1
), uncovered AS (
    SELECT DISTINCT t.adcode, t.area_rank, t.h3
    FROM tracked t
    WHERE NOT EXISTS (SELECT 1 FROM final f WHERE f.h3 = t.h3)
), judged AS (
    SELECT uc.adcode, uc.h3, uc.area_rank,
           st_intersects(u.geom, CAST(st_geomfromwkb(h3_cell_to_boundary_wkb(uc.h3)) AS GEOMETRY)) AS hit,
           st_area(st_intersection(u.geom, CAST(st_geomfromwkb(h3_cell_to_boundary_wkb(uc.h3)) AS GEOMETRY))) AS a
    FROM uncovered uc JOIN units u USING (adcode)
)
SELECT h3, adcode, 1 AS boundary FROM (
    SELECT h3, adcode, boundary, a, area_rank,
           row_number() OVER (PARTITION BY h3 ORDER BY a DESC, area_rank ASC) AS rn
    FROM (SELECT h3, adcode, 1 AS boundary, a, area_rank FROM judged WHERE hit)
) WHERE rn = 1;

INSERT INTO final (h3, adcode, boundary)
SELECT h3, adcode, boundary FROM tier3_cells;

-- ⑧ 零格单元强制归属（bbox 密集采样 div=20；点命中 → 格；覆盖邻居声明）
--    网格与 build_h3.py force_sample_cells 同款：地理步进直至 bbox 边界
--    （行/列数 = ceil(bbox 跨度/步长)，不再 21 行/21 列截断——截断曾漏采样
--    澳门 820003 的东部列带，为两分支唯一残差格的成因，2026-12-14 对齐）
CREATE OR REPLACE TABLE missing_units AS
SELECT u.adcode, u.geom,
       st_xmin(u.geom) AS xmin, st_xmax(u.geom) AS xmax,
       st_ymin(u.geom) AS ymin, st_ymax(u.geom) AS ymax,
       (st_ymin(u.geom) + st_ymax(u.geom)) / 2.0 AS midlat
FROM units u
LEFT JOIN (SELECT DISTINCT adcode FROM final) f USING (adcode)
WHERE f.adcode IS NULL;

CREATE OR REPLACE TABLE force_cells AS
WITH bounds AS (
    SELECT m.adcode, m.geom, m.xmin, m.xmax, m.ymin, m.ymax,
           0.531414010 / 111.32 / 20.0 AS lat_step,
           0.531414010 / (111.32 * greatest(cos(radians(m.midlat)), 0.01)) / 20.0 AS lng_step,
           CAST(ceil((m.ymax - m.ymin) / lat_step) AS INTEGER) AS n_rows,
           CAST(ceil((m.xmax - m.xmin) / lng_step) AS INTEGER) AS n_cols
    FROM missing_units m
), grid AS (
    SELECT b.adcode, b.geom,
           b.ymin + i * b.lat_step AS py,
           b.xmin + j * b.lng_step AS px
    FROM bounds b,
         (SELECT unnest(generate_series(0, 4096)) AS i) ri,
         (SELECT unnest(generate_series(0, 4096)) AS j) rj
    WHERE i <= b.n_rows AND j <= b.n_cols
      AND b.ymin + i * b.lat_step <= b.ymax
      AND b.xmin + j * b.lng_step <= b.xmax
), inside AS (
    SELECT adcode, px, py,
           h3_latlng_to_cell(py, px, 8) AS h3
    FROM grid
    WHERE st_contains(geom, CAST(st_point(px, py) AS GEOMETRY))
)
SELECT DISTINCT adcode, CAST(h3 AS BIGINT) AS h3, 1 AS boundary FROM inside;

DELETE FROM final WHERE h3 IN (SELECT h3 FROM force_cells);
-- ★ 列清单显式化：无列清单的 INSERT 按位置映射，adcode/h3 会互换（首轮实验实测踩坑）
INSERT INTO final (h3, adcode, boundary)
SELECT h3, adcode, boundary FROM force_cells;

-- ⑧.5 覆盖无漏断言：overlap 神谕内「未认领 ∧ 真实相交」必须为 0
--      （未认领追踪格可 >0 = libh3 overlap 假阳性/海域边角；相交违例必须 = 0）
CREATE OR REPLACE TEMP TABLE residual AS
SELECT DISTINCT o.adcode, o.h3
FROM overlap_cells o
WHERE NOT EXISTS (SELECT 1 FROM final f WHERE f.h3 = o.h3);
SELECT '=== 覆盖无漏断言 ===' AS note;
SELECT (SELECT count(*) FROM residual) AS 未认领追踪格,
       (SELECT count(*) FROM residual r JOIN units u USING (adcode)
         WHERE st_intersects(u.geom,
               CAST(st_geomfromwkb(h3_cell_to_boundary_wkb(r.h3)) AS GEOMETRY))) AS 相交违例;

-- ⑨ 统计 + 导出
SELECT '=== DuckDB 分支构建统计 ===' AS note;
SELECT count(*) AS cells, sum(boundary) AS boundary_cells,
       count(DISTINCT adcode) AS adcodes,
       (SELECT count(*) FROM missing_units) AS force_units,
       (SELECT count(*) FROM tier3_cells) AS tier3_cells
FROM final;

COPY (SELECT h3, adcode, CAST(boundary AS INTEGER) AS boundary
      FROM final ORDER BY h3)
TO 'data/h3_cells_res8_duckdb.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
