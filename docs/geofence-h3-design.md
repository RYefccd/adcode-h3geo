# 共享出行围栏与站点的 H3 + GEOS 设计

> 背景：共享电单车 / 单车的电子围栏包括服务区、禁行区、站点、片区；它们可重叠，层级标签不保证几何嵌套，也没有行政区那样的互斥关系。H3 适合做候选索引，GEOS / JTS 负责精确点面判定。  
> 场景：把「坐标 → 围栏 / 站点」从全量多边形扫描改成「H3 cell 预筛 + 精确复核」。结论：复用 820003 小面兜底思想，但围栏必须允许多 owner、按 `priority` 裁决；adcode 的互斥归属与 `INSERT OR REPLACE` 覆盖逻辑不能照搬。

## 一、适用范围

| 对象 | 几何形态 | 判定语义 | 推荐做法 |
|---|---|---|---|
| 服务区 / 运营区 | Polygon / MultiPolygon | 点是否属于运营范围 | H3 cell 预筛 + `covers` 复核 |
| 禁行区 | Polygon / MultiPolygon | 点是否进入禁停 / 禁行 | 同上，且严格复核，边界格不得直接放行 |
| 站点围栏 | 小 Polygon / Point + 半径 | 是否在站点允许停放范围内 | 小多边形用 bbox 增采样；半径语义用精确距离 |
| 片区 / 层级 | 可为格子集合或 `parent_id` | 分组、统计、上下级归属 | 不强制存多边形，用扁平层级与 cell 集合 |

这套设计用于**线上高 QPS 点查**。构建阶段仍需要 GEOS / JTS 级精确计算；仅靠 H3 cell ID 不能替代点面谓词。

## 二、与 adcode 映射的复用与差异

### 行政区互斥，围栏不互斥

行政区是互斥划分：同一坐标只属于一个区县；adcode 前 2/4/6 位表达真实行政层级，上级范围是下级范围的集合。因此 `h3 → adcode` 可以一格一主，极小单元才用 `INSERT OR REPLACE` 覆盖邻区。

围栏不继承这套语义：

- 同层围栏可重叠：服务区与禁行区可能同时覆盖同一个点。
- 不同层围栏可相交、部分重叠，甚至完全不嵌套：`parent_id` 只是业务分组标签，不保证子围栏几何落在父围栏内。
- 层级本身没有互斥规则：不能因为 `f2.parent_id = f1` 就推断 `f2` 优先，也不能因此排除 `f1`。
- 片区可用 cell 集合表达，不必对应一个包含所有子项的多边形。

线上判定必须保留所有命中候选，再用 `priority` 与业务规则裁决。父子关系只用于汇总、展示和候选筛选，不用于互斥。

| 项 | adcode 映射 | 围栏 / 站点 |
|---|---|---|
| 主产物 | `h3 → adcode` | `h3 → [fence_id...]` |
| 一格 owner | 唯一，一格一县 | **多个**，服务区与禁行区可同时覆盖 |
| 写入方式 | `INSERT OR REPLACE` 极小单元覆盖邻区 | **不能覆盖**，用复合主键并存 |
| `boundary=0` | 格心命中 | 建议更严：格心 + 6 顶点全部在内 |
| `boundary=1` | 格心未命中、投票兜底 | 部分相交，必须精确复核 |
| 分辨率 | res 8 | 服务区 res 9/10，站点 res 10/11（推断） |
| 层级 | adcode 前 2/4/6 位，真实包含关系 | 业务 `parent_id` + `type` + `priority`，**无几何嵌套或互斥保证** |

H3 res 9 平均面积约 0.105 km²、边长约 0.201 km；res 10 约 0.015 km²、0.076 km；res 11 约 0.00215 km²、0.029 km。数字来自 H3 [官方分辨率统计表](https://h3geo.org/docs/core-library/restable/)。分辨率选择是工程推断，需按真实围栏面积与 QPS 压测。

## 三、数据模型

```sql
CREATE TABLE fences (
  fence_id  TEXT PRIMARY KEY,
  type      TEXT NOT NULL,        -- SERVICE / NO_RIDE / STATION / ZONE
  priority  INT NOT NULL,         -- 数字越大优先级越高
  parent_id TEXT,
  version   INT NOT NULL,
  crs       TEXT NOT NULL DEFAULT 'GCJ-02',
  geom      BLOB NOT NULL         -- WKB；Polygon / MultiPolygon / Point
);

CREATE TABLE fence_cells (
  h3_cell  INTEGER NOT NULL,
  fence_id TEXT NOT NULL,
  boundary INTEGER NOT NULL,      -- 0=完整包含；1=部分相交/采样命中
  PRIMARY KEY (h3_cell, fence_id)
);
```

`h3_cell` 用十进制整数存 SQLite。围栏场景不要用 `h3_cell` 作单列主键；一个格子可能命中多个围栏。

复合主键 `(h3_cell, fence_id)` 的第一列就是 `h3_cell`，查询 `WHERE h3_cell = ?` 可直接走主键前缀，**不需要再建单列 `idx_fc_h3`**；重复索引会增加约 16 字节/行。

`geom` 用 WKB / GeoJSON 持久化。运行时可加载成 Shapely / JTS 的 prepared geometry，并构建 STRtree 作为兜底 bbox 索引。

## 四、构建流程

1. **读源几何**：从版本化 GeoJSON、WKB 快照或 PostGIS 读取；校验 `ST_IsValid` / `shapely.is_valid`，必要时 `make_valid`。
2. **选分辨率**：按围栏类型选择 res。`SERVICE` 可用 res 9，`NO_RIDE` 用 res 10，小站点用 res 10/11。
3. **候选 cell**：
   - `h3.geo_to_cells(geometry, res)` 取格心命中格；
   - `grid_disk(cell, 1)` 扩一圈拿边界候选；
   - 极小多边形无中心命中时，按 bbox 密集采样补候选，参见 [tiny-unit-boundary-sampling.md](tiny-unit-boundary-sampling.md)。
4. **分类**：
   - 格心 + 6 顶点全部 `covers` → `boundary=0`；
   - 部分命中 → `boundary=1`；
   - 全部不命中 → 不建立该围栏到该 cell 的映射。
5. **写入倒排表**：每条 `(h3_cell, fence_id, boundary)` 一行；多围栏并存，不做覆盖。
6. **发布快照**：带 `version` / `checksum`；更新时只重算受影响围栏的 cell，原子切换版本。

`boundary=0` 的定义比 adcode 更严。adcode 只需格心命中即可认为归属确凿；围栏若用于风控，应要求格心和顶点全部在内，才跳过精确复核。

## 五、在线查询流程

```text
坐标(GCJ-02)
  → h3.latlng_to_cell(lat, lng, res)
  → 查 fence_cells 得到候选 fence_id
  → 按 priority 降序排序
  → boundary=1：用 GEOS/JTS covers(point) 精确复核
  → boundary=0 且无更高优先级跨界候选：可直接接受
  → 返回最高优先级命中结果
```

Python 复核示例：

```python
from shapely.geometry import Point
import shapely

# geom 为启动时加载并 shapely.prepare() 过的围栏几何
def hit(prepared_geom, lng: float, lat: float) -> bool:
    return prepared_geom.covers(Point(lng, lat))
```

Java / JTS 复核示例：

```java
import org.locationtech.jts.geom.Coordinate;
import org.locationtech.jts.geom.Point;
import org.locationtech.jts.geom.prep.PreparedGeometry;
import org.locationtech.jts.geom.prep.PreparedGeometryFactory;

PreparedGeometry prepared = PreparedGeometryFactory.prepare(fence);
Point p = gf.createPoint(new Coordinate(lng, lat));
boolean hit = prepared.covers(p);
```

GEOS 官方定义 `covers` 含边界，`contains` 不含边界。围栏判定优先用 `covers`。JTS API 见 [PreparedGeometry](https://locationtech.github.io/jts/javadoc/org/locationtech/jts/geom/prep/PreparedGeometry.html)。

## 六、站点与半径判定

站点有两种语义，必须区分：

| 语义 | 数据 | 判定 |
|---|---|---|
| 站点多边形围栏 | Polygon / MultiPolygon | 与禁行区相同：H3 预筛 + `covers` |
| 站点半径 | Point + 半径 | 精确距离 `ST_DWithin` 或等价距离计算 |

半径场景不能只靠 H3 cell。一个 cell 可能比站点半径大，也可能跨站点边界。若用 PostGIS：

- `geography` 类型按 WGS84 椭球算米，需先把 GCJ-02 纠偏到 WGS84；
- `geometry` 类型在 SRID 4326 下返回的是度数，不是米，不能直接当米用。

本项目 GCJ-02 同系自洽时，拓扑判定可用；米级距离要先解决坐标系问题。

## 七、层级与优先级

层级用扁平字段表达，不嵌套几何：

```text
fence_id | type     | parent_id | priority
------------------------------------------
f1       | SERVICE  | NULL      | 10
f2       | NO_RIDE  | f1        | 100
f3       | STATION  | f1        | 50
f4       | ZONE     | f1        | 20
```

冲突规则：

- 层级不参与互斥裁决；`parent_id` 只说明业务分组，不说明包含、覆盖或优先。
- `NO_RIDE` 覆盖 `SERVICE` 是一条业务规则，不是从层级推导出来的。
- `STATION` 与 `NO_RIDE` 冲突时按业务规则定优先级。
- 同优先级多次命中时按 `version` 或业务白名单裁决。

片区可用 `parent_id` 或 H3 父格集合表达。父格用 `h3.cell_to_parent(cell, res-1)` 应用侧现算，不在库里冗余存储。父格可用于汇总，但同样不表示子围栏一定在父格对应的范围内。

## 八、边界与风险

| 风险 | 处理 |
|---|---|
| 极小围栏无格心命中 | bbox 密集采样按采样点命中，标 `boundary=1` |
| 边界格误判 | 强制 GEOS/JTS `covers` 复核；禁行区不得直接放行 |
| 多围栏重叠 | 复合主键并存，priority 裁决，禁止覆盖写入 |
| 误把层级当互斥 | `parent_id` 只作分组；同层 / 跨层均可重叠，裁决只看 priority 与业务规则 |
| 围栏频繁更新 | 增量重建 cell 映射；版本快照原子切换 |
| 坐标系混用 | 多边形、点、H3 cell 必须同为 GCJ-02；跨 WGS84 数据源先纠偏 |
| 内存膨胀 | 按城市 / 片区加载 prepared geometry；STRtree 做 bbox 兜底 |

## 九、依据

- H3 `geo_to_cells` / `grid_disk` / `cellToParent`：H3 官方文档。
- GEOS / JTS `covers` 与 PreparedGeometry：GEOS / JTS 官方文档。
- bbox 密集采样补齐极小单元：本仓库 820003 实例，见 [tiny-unit-boundary-sampling.md](tiny-unit-boundary-sampling.md)。
- 分辨率、内存与更新策略：基于 H3 官方格数 / 面积与业务规模的设计建议，属推断，需压测验证。

关联文档：[README.md](../README.md)（重建流程、schema、质量锚点）
