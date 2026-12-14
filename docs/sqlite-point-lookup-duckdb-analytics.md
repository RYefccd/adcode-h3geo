# SQLite 点查与 DuckDB 分析的分工

> 背景：本库同时产出 SQLite（604 MB，`h3 INTEGER PRIMARY KEY`）、Parquet（37 MB，列式）和 JSON（413 MB，交换格式），三份数据来自同一次构建，行数与 boundary 数完全一致。  
> 场景：线上服务按坐标或格子查行政区走 SQLite；离线聚合、H3 邻域与多边形分析走 DuckDB + Parquet。结论：**JSON 只做分发，查询不要碰 413 MB 单文件；分析任务不要打到线上 SQLite。**

## 一、选型对比

| 维度 | SQLite | DuckDB + Parquet | JSON |
| --- | --- | --- | --- |
| 产物大小（实测） | 604 MB | 37 MB | 413 MB |
| 数据形态 | 行式，主键 B-tree | 列式，按列裁剪 | 文本，顶层 `meta/admin_names/dim_adcode/h3_cells` |
| 最佳场景 | 单点 / 小批量点查、JOIN 层级 | 批量聚合、邻域、多边形、统计 | 跨语言交换、离线分发 |
| 典型延迟 | 单格主键查找，亚毫秒级 | 全表聚合秒级 | 不适合查询，需整体解析 |
| 是否常驻线上服务 | 是 | 否 | 否 |

依据：产物大小来自本机 `ls`，一致性由 `tools/verify_h3.py` 实测——SQLite / JSON / Parquet 均为 13,917,432 格、boundary=1 8,868 格（v2.1.0）。

## 二、线上点查：SQLite

### 为什么用 SQLite

`h3 INTEGER PRIMARY KEY` 是 rowid 别名。按 `h3` 等值查找直接走 rowid B-tree，不额外建索引；官方说明按 rowid 查找比用其他主键或索引值快约 2 倍（见 [CREATE TABLE 文档](https://www.sqlite.org/lang_createtable.html#rowid)）。另有 `idx_res8_adcode` 支撑按区县反查。

实测 H3 cell 全部落在 6.12×10¹⁷ ~ 6.14×10¹⁷，小于 `2^63-1`，可以安全存 SQLite 有符号 `INTEGER`。

### 查询链路

`经纬度 → res8 cell → str_to_int → SQLite 主键点查 → adcode → 名称 / 层级`

```python
import h3
import sqlite3

def query_admin(lat: float, lng: float, db="data/h3_cells_res8.sqlite"):
    cell = h3.latlng_to_cell(lat, lng, 8)   # 输入必须是 GCJ-02 数值
    ci = h3.str_to_int(cell)

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    row = con.execute(
        """
        SELECT c.adcode, c.boundary, n.province, n.city, n.district,
               d.full_name, d.level
        FROM h3_cells_res8 c
        JOIN admin_names n ON c.adcode = n.adcode
        JOIN dim_adcode   d ON c.adcode = d.adcode
        WHERE c.h3 = ?
        """,
        (ci,),
    ).fetchone()
    con.close()
    return row
```

```sql
-- 按区县反查格子
SELECT h3, boundary FROM h3_cells_res8 WHERE adcode = '330106';

-- 按省汇总（dim_adcode 的冗余列）
SELECT COUNT(*) AS cells
FROM h3_cells_res8 c
JOIN dim_adcode d ON c.adcode = d.adcode
WHERE d.province_code = '44';
```

### `dim_adcode` 维表

SQLite 里已有 `dim_adcode` 表，由 `build_h3.py` 从 `data/dim_adcode.json` 写入。实测 3,236 行：level 1 有 33、level 2 有 329、level 3 有 2,874，坏父级 0。

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `adcode` | VARCHAR | 主键，省级 / 市级 / 县级码 |
| `name` | VARCHAR | 名称 |
| `level` | BIGINT | 1省 / 2市 / 3 区/县 |
| `parent_adcode` | VARCHAR | 自关联父级 |
| `province_code` | VARCHAR | 冗余省码 |
| `city_code` | VARCHAR | 冗余市码；直辖市 / 省直辖县为 `NULL` |
| `full_name` | VARCHAR | 如 `广东省/深圳市/福田区` |
| `data_version` | VARCHAR | 当前为空字符串 |
| `valid_from` | VARCHAR | 当前为空字符串 |
| `valid_to` | VARCHAR | 当前为空字符串 |

索引：`idx_dim_adcode_parent`、`idx_dim_adcode_province`。示例行：`110101 东城区 level=3 parent=110000 city_code=NULL`；`440304 福田区 level=3 parent=440300`；`429004 仙桃市 parent=420000 city_code=NULL`。

```sql
-- 查某区县及其祖先链
WITH RECURSIVE ancestors(adcode, name, level) AS (
  SELECT adcode, name, level FROM dim_adcode WHERE adcode = '440304'
  UNION ALL
  SELECT p.adcode, p.name, p.level
  FROM dim_adcode p JOIN ancestors a ON p.adcode = a.parent_adcode
)
SELECT * FROM ancestors;

-- 格子 → 行政层级
SELECT c.h3, c.boundary, d.full_name, d.province_code, d.city_code
FROM h3_cells_res8 c
JOIN dim_adcode d ON c.adcode = d.adcode
WHERE c.h3 = ?;
```

JSON 版 `data/dim_adcode.json` 为 631 KB，适合前端或脚本一次性载入；SQLite 版适合服务端 JOIN。

### 批量与 TS 侧

```sql
-- 多个格子；参数超过 SQLite 变量上限时分片
SELECT h3, adcode, boundary FROM h3_cells_res8 WHERE h3 IN (?, ?, ?);
```

TypeScript 侧必须把 hex 字符串转成 BigInt 再绑定，不能用 `number`：

```ts
import { latLngToCell } from 'h3-js';

const ci = BigInt(`0x${latLngToCell(lat, lng, 8)}`);
db.prepare('SELECT adcode FROM h3_cells_res8 WHERE h3 = ?').get(ci);
```

### 边界

- 坐标系：本库是 **GCJ-02 数值直喂** 的自洽网格。WGS84 坐标必须先转换，否则算出的 cell 对不上。
- `boundary=1` 是格心未命中、靠 7 点多数票归属的边界格。对边界精度敏感的业务应把它当低置信结果，或改用 `data/adcode_geojson/` 的多边形做精确点面判定。
- 查询连接用只读 URI (`mode=ro`)，避免线上进程写 WAL / journal。

## 三、分析查询：DuckDB + Parquet

Parquet 只有 37 MB，列裁剪后读取量更小；不需要把 604 MB SQLite 加载进分析进程。H3 扩展实现整个 H3 API，是一组标量函数，不新增类型，也不建空间索引。([h3-duckdb README](https://github.com/isaacbrodsky/h3-duckdb/blob/main/README.md))

```sql
INSTALL h3 FROM community;
LOAD h3;
```

### 常用分析查询

```sql
-- 按 adcode 统计格子数与边界格
SELECT adcode, COUNT(*) AS cells, SUM(boundary) AS boundary_cells
FROM read_parquet('data/h3_cells_res8.parquet')
GROUP BY adcode
ORDER BY cells DESC
LIMIT 20;

-- 按 res7 父格上卷（h3 是 int64，函数接受 BIGINT）
SELECT h3_h3_to_string(h3_cell_to_parent(h3, 7)) AS parent7,
       COUNT(*) AS cells
FROM read_parquet('data/h3_cells_res8.parquet')
GROUP BY 1 ORDER BY 2 DESC LIMIT 10;

-- 某点的 k=1 邻域；数组结果用 unnest 展开
SELECT unnest(h3_grid_disk(h3_latlng_to_cell(30.25, 120.15, 8), 1)) AS cell;

-- 多边形覆盖哪些格子
SELECT unnest(h3_polygon_wkt_to_cells(
  'POLYGON((120.1 30.2,120.2 30.2,120.2 30.3,120.1 30.3,120.1 30.2))', 8
)) AS cell;

-- 仅统计高置信格心命中格
SELECT COUNT(*) FROM read_parquet('data/h3_cells_res8.parquet') WHERE boundary = 0;
```

### 边界

- H3 函数只按经纬度**数值**算格，不判断 WGS84 / GCJ-02。要与本库数据一致，输入 GCJ-02 数值；WGS84 多边形先转换。
- `h3_grid_disk`、`h3_polygon_wkt_to_cells` 等返回数组，必须 `unnest` 后才能作为行参与 JOIN / 聚合。
- 函数不加速查询。要按 cell 过滤大表，先把 cell 落成列（Parquet 已有 `h3` 列），再做等值或 `IN` 过滤。

### H3 不是精确点面判定

`h3_polygon_wkt_to_cells` / `h3_polygon_wkb_to_cells` 把多边形**栅格化**成 cell 集合。判断「点的 cell 是否在这组 cell 里」得到的是**格子归属**，不是点在多边形内的几何事实。边界格可能横跨边界，误差量级约半个 cell。

| 分辨率 | 平均边长 | 边界误差量级 |
| --- | --- | --- |
| res 8（本库） | ~531 m | ~265 m |
| res 9 | ~201 m | ~100 m |
| res 15 | ~0.5 m | ~0.25 m |

数字依据 H3 [官方分辨率表](https://h3geo.org/docs/core-library/restable/)推断；实际误差取决于边界形态。提高分辨率能缩小误差，但 cell 数量按 7^Δ 增长，不能根除。

精确判定改用 DuckDB Spatial 的拓扑谓词：

```sql
INSTALL spatial;
LOAD spatial;
SET geometry_always_xy = true;   -- ST_Point 用 (lng, lat) 顺序

SELECT ST_Contains(
  ST_GeomFromText('POLYGON((120.1 30.2,120.2 30.2,120.2 30.3,120.1 30.3,120.1 30.2))'),
  ST_Point(120.15, 30.25)
) AS inside;
```

`ST_Contains(polygon, point)` 与 `ST_Within(point, polygon)` 等价，点在边界上返回 `TRUE`。([DuckDB Spatial 文档](https://www.duckdb.org/docs/2.0/core_extensions/spatial/functions)) Spatial 扩展是平面几何、暂无空间索引；坐标系要统一，GCJ-02 多边形不要混 WGS84 点。

推荐把两者组合成「H3 预筛 + 精确复核」：

```sql
WITH candidate_cells AS (
  SELECT unnest(h3_polygon_wkt_to_cells(:poly_wkt, 10)) AS cell
)
SELECT p.id
FROM points p
WHERE p.h3 IN (SELECT cell FROM candidate_cells)        -- H3 粗筛
  AND ST_Contains(ST_GeomFromText(:poly_wkt),
                  ST_Point(p.lng, p.lat));              -- 精确复核
```

这与本库 `boundary=1` 的设计同源：格心未命中、靠 7 点多数票归属的格子就是 H3 近似与精确几何可能不一致的部分。严格判定应回到 `data/adcode_geojson/` 的多边形 + GEOS / DuckDB Spatial，细节见 [geofence-h3-design.md](geofence-h3-design.md)。

## 四、分工边界

| 做法 | 结论 |
| --- | --- |
| 线上请求走 DuckDB / Parquet | 不推荐。启动与扫描开销不适合单请求低延迟，且不具备主键点查 |
| 分析任务直连线上 SQLite | 不推荐。行式扫描、列裁剪差，还会和服务查询争抢锁与缓存 |
| 413 MB JSON 当查询库 | 不推荐。整体解析代价高；需要查询时先转 Parquet 或 SQLite |
| SQLite 与 Parquet 各自独立演进 | 不推荐。两份产物必须由同一次 `build_h3.py` 生成，靠 `verify_h3.py` 对齐行数与 boundary 数 |

## 关联文档

- [README.md](../README.md)——产物清单、构建流程、质量锚点
- [geofence-h3-design.md](geofence-h3-design.md)——围栏 / 站点的 H3 + GEOS 存查设计，说明为何可重叠场景不能照搬 adcode 的一格一主逻辑
- [tiny-unit-boundary-sampling.md](tiny-unit-boundary-sampling.md)——极小单元 bbox 增采样兜底原理与 820003 实例
