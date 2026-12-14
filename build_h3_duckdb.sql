-- ============================================================================
-- build_h3_duckdb.sql —— DuckDB 分支构建（对比实验：与 build_h3.py 语义对齐）
-- 分支: duckdb-build    输出: data/h3_cells_res8_duckdb.parquet（不覆盖 Python 产物）
--
-- 忠实复刻 build_h3.py 的四个语义要点：
--   ① 单元按平面面积升序处理，格先到先得 → SQL: 每格取 area_rank 最小的 claim
--      （planar st_area ≙ shapely g.area；平局按 JSON 原序 unit_seq）
--   ② 7 点投票（格心 + 6 顶点，GEOS contains 不含边界点）≥4 → boundary=1
--   ③ 零格单元密集采样（div=20，contains 点）强制归属，boundary=1，覆盖邻居声明
--   ④ 候选集语义化简（证明见提交说明）：投票获胜格必 ∈ overlap 格集
--      （≥4/7 采样点在多边形内 ⟹ 格与多边形相交），故候选 = overlap − center，
--      无需 Python 的 grid_disk ring1 展开（ring1 未接触格 0-3 票必败，纯浪费）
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

-- ③ stage-1 声明：center 模式格（libh3 多边形中心判定，C 侧高速）
CREATE OR REPLACE TABLE center_claims AS
SELECT DISTINCT p.adcode, p.area_rank,
       CAST(c AS BIGINT) AS h3, 0 AS boundary
FROM parts p,
     unnest(h3_polygon_wkb_to_cells_experimental(st_asbinary(p.part_geom), 8, 'center')) AS t(c);

-- ④ 边界带候选：overlap − center（同 adcode 反连接）
CREATE OR REPLACE TABLE band_cells AS
SELECT DISTINCT p.adcode, p.area_rank, CAST(c AS BIGINT) AS h3
FROM parts p,
     unnest(h3_polygon_wkb_to_cells_experimental(st_asbinary(p.part_geom), 8, 'overlap')) AS t(c)
WHERE NOT EXISTS (SELECT 1 FROM center_claims cc
                  WHERE cc.adcode = p.adcode AND cc.h3 = CAST(c AS BIGINT));

-- ⑤ 投票样本：格心 + 前 6 顶点（boundary WKT 第 7 对为闭合重复，弃用）
CREATE OR REPLACE TABLE vote_points AS
WITH v AS (
    SELECT b.adcode, b.area_rank, b.h3,
           h3_cell_to_lat(b.h3) AS clat, h3_cell_to_lng(b.h3) AS clng,
           h3_cell_to_boundary_wkt(b.h3) AS bwkt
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
CREATE OR REPLACE TABLE vote_claims AS
WITH hits AS (
    SELECT vp.adcode, vp.area_rank, vp.h3,
           st_contains(u.geom, CAST(st_point(vp.px, vp.py) AS GEOMETRY)) AS hit
    FROM vote_points vp JOIN units u USING (adcode)
)
SELECT adcode, area_rank, h3, 1 AS boundary
FROM hits
GROUP BY adcode, area_rank, h3
HAVING sum(CASE WHEN hit THEN 1 ELSE 0 END) >= 4;

-- ⑦ 每格取面积名次最小声明（= 面积升序先到先得）
CREATE OR REPLACE TABLE final AS
SELECT h3, adcode, boundary FROM (
    SELECT h3, adcode, boundary,
           row_number() OVER (PARTITION BY h3 ORDER BY area_rank) AS rn
    FROM (SELECT adcode, area_rank, h3, boundary FROM center_claims
          UNION ALL
          SELECT adcode, area_rank, h3, boundary FROM vote_claims)
) WHERE rn = 1;

-- ⑧ 零格单元强制归属（bbox 密集采样 div=20；点命中 → 格；覆盖邻居声明）
CREATE OR REPLACE TABLE missing_units AS
SELECT u.adcode, u.geom,
       st_xmin(u.geom) AS xmin, st_xmax(u.geom) AS xmax,
       st_ymin(u.geom) AS ymin, st_ymax(u.geom) AS ymax,
       (st_ymin(u.geom) + st_ymax(u.geom)) / 2.0 AS midlat
FROM units u
LEFT JOIN (SELECT DISTINCT adcode FROM final) f USING (adcode)
WHERE f.adcode IS NULL;

CREATE OR REPLACE TABLE force_cells AS
WITH lat AS (
    SELECT m.adcode, m.geom,
           m.ymin + i * (m.ymax - m.ymin) / 20.0 AS py,
           0.531414010 / 111.32 / 20.0 AS lat_step,
           0.531414010 / (111.32 * greatest(cos(radians(m.midlat)), 0.01)) / 20.0 AS lng_step,
           m.xmin, m.xmax
    FROM missing_units m, (SELECT unnest(generate_series(0, 20)) AS i) g
    WHERE (m.ymin + i * (m.ymax - m.ymin) / 20.0) <= m.ymax
), lng AS (
    SELECT lat.adcode, lat.geom, lat.py,
           lat.xmin + j * lat.lng_step AS px
    FROM lat, (SELECT unnest(generate_series(0, 20)) AS j) g2
    WHERE (lat.xmin + j * lat.lng_step) <= lat.xmax
), inside AS (
    SELECT adcode, px, py,
           h3_latlng_to_cell(py, px, 8) AS h3
    FROM lng
    WHERE st_contains(geom, CAST(st_point(px, py) AS GEOMETRY))
)
SELECT DISTINCT adcode, CAST(h3 AS BIGINT) AS h3, 1 AS boundary FROM inside;

DELETE FROM final WHERE h3 IN (SELECT h3 FROM force_cells);
-- ★ 列清单显式化：无列清单的 INSERT 按位置映射，adcode/h3 会互换（首轮实验实测踩坑）
INSERT INTO final (h3, adcode, boundary)
SELECT h3, adcode, boundary FROM force_cells;

-- ⑨ 统计 + 导出
SELECT '=== DuckDB 分支构建统计 ===' AS note;
SELECT count(*) AS cells, sum(boundary) AS boundary_cells,
       count(DISTINCT adcode) AS adcodes,
       (SELECT count(*) FROM missing_units) AS force_units
FROM final;

COPY (SELECT h3, adcode, CAST(boundary AS INTEGER) AS boundary
      FROM final ORDER BY h3)
TO 'data/h3_cells_res8_duckdb.parquet' (FORMAT PARQUET, COMPRESSION ZSTD);
