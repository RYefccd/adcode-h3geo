# adcode → H3 多精度映射数据集（v2.1.0）

> 全国「H3 格子 → 区县 adcode」数据集。v1 以 H3 res 8 替代 geohash6；**v2.0.0 主表多精度化：单表 `h3_adcode` 混存 res 8 全量（13,917,432 格）与 res 9 边界精化（62,076 子格），点查一条 SQL 由 res 大者优先；v2.1.0 构建候选召回完备化（center∪overlap∪ring1），修复多岛屿县孤立碎片格召回缺口（香港离岛 2 格实证）**。
> 场景：决策引擎 / 风控引擎策略编排的自定义节点——坐标转地理位置（ip2region 式内嵌查询，实测 2.4 µs/次）。**结论：GCJ-02 数值直喂同系自洽；主表单表单答案（res 大者优先），多 owner 分歧在 `h3_boundary_claims` 显式保留，静默合并禁用。**

仓库定位：个人学习用途，代码与文档公开分享；数据来自公开数据源，仅供学习与验证。许可协议见 [§九](#九许可协议)（代码 MIT / 数据产物 CC BY 4.0 双许可）。

## 一、文件清单

| 文件 | 状态 | 内容 |
|---|---|---|
| `build_h3.py` | 脚本 | 构建 res 8 映射（PEP 723 内联依赖） |
| `build_h3_duckdb.sql` | 脚本 | DuckDB 分支构建（替代实现：GEOS 中心判定 + 全精度投票点 + overlap∪ring1 候选 + 同款 force 网格；与 Python 主线**行级完全一致 diff=0**） |
| `tools/export_admin_names.py` | 脚本 | 从源 sqlite 导出 `admin_names.json` |
| `tools/export_dim_adcode.py` | 脚本 | 从 `districts_raw.json` + `admin_names.json` 导出 `dim_adcode.json` |
| `tools/verify_h3.py` | 脚本 | 计数、JSON/SQLite/Parquet 一致、dim 完整性、几何抽样校验 |
| `tools/verify_sample.py` | 脚本 | 高德公开 regeo 抽样对拍（Key 走环境变量） |
| `data/districts_raw.json` | 本地，不入 Git | 2,874 个县级 GeoJSON geometry（GCJ-02） |
| `data/adcode_geojson/` | 本地，不入 Git | DataV `_full.json` 缓存，**363 个文件**（1 全国 + 33 省 + 329 市，与 dim_adcode 层级数吻合；有 OSS 镜像 `oss://ryefccd/adcode/adcode_geojson/`） |
| `data/admin_names.json` | 本地，不入 Git | adcode → 省/市/区名，2,874 条 |
| `data/dim_adcode.json` | 本地，不入 Git | adcode 层级维表，3,236 条（33 省 + 329 市 + 2,874 区县） |
| `data/h3_adcode_v2.sqlite` | **产物（v2.1.0 当前版本）**，不入 Git | 多精度主表 `h3_adcode`（13,979,508 行 = res8 13,917,432 + res9 62,076）+ admin_names + dim_adcode + h3_boundary_claims + 兼容视图三件套 |
| `data/h3_adcode_v2.json` | **产物（v2.1.0）**，不入 Git | 同内容交换格式（hex cell ID 自含分辨率：88=res8 / 89=res9） |
| `data/h3_adcode_v2.parquet` | **产物（v2.1.0）**，不入 Git | 列式（h3/res/adcode/boundary/parent 六列） |
| `data/h3_cells_res8.*`（构建中间三件） | 中间产物 | `build_h3.py` + `tools/enrich_boundary.sql` 的输出、`build_v2.py` 的输入；v2 主表由其重组（内容可经 v2 兼容视图完整复现） |

`data/` 整体被 `.gitignore` 忽略。换机器必须先复制源数据再重建。

## 二、关键约定

| 项 | 值 |
|---|---|
| 分辨率 | **多精度**：res 8 全量（平均面积 0.737 km²）+ res 9 边界精化（仅 boundary=1 格的子格，62,076 个） |
| 坐标系 | **GCJ-02 数值直喂**；H3 官方期望 WGS84，本库为同系自洽私有网格 |
| H3 ID 存储 | SQLite `INTEGER`（实测_cell ID < 2^63）；JSON 用 hex 字符串避免 JS 丢精度 |
| 父层级 | H3 父层级不落库（应用侧现算）；**res9 行落 parent_h3/parent_adcode 两列**（指向其 res8 边界格与被精化的原声明）；行政层级走 `dim_adcode` |
| 分辨率扩展 | 脚本保留 `--res`；本次只构建 8，不做 9 |
| adcode 层级 | `dim_adcode` 维表已纳入产物（见第四节）；`admin_names` 只存名称 |

## 三、重建流程

### 开发环境（uv 项目，可选——脚本本身自包含不依赖它）

仓库根有 `pyproject.toml` + `uv.lock`（虚拟项目，不做包构建）+ `.python-version`（3.14）。**开发/IDE 场景**用项目环境：

```bash
uv sync       # 创建 .venv 并按 uv.lock 精确安装（.venv 已被 .gitignore 忽略）
uv run python -c "import h3, shapely, numpy, pyarrow"   # 验证四依赖
```

**两套依赖的关系**：各脚本的 PEP 723 内联依赖是**自包含正解**（单脚本随处可跑，`uv run build_h3.py` 走脚本独立环境）；项目环境是**开发便利层**（IDE 补全/交互实验），版本与脚本内联钉定保持一致（requires-python 已随 numpy 2.5.5 修正为 ≥3.12）。

```bash
cd /d/dataset/adcode-h3geo

# 1. 复制源数据（仅需一次）
cp /d/dataset/adcode-geohash/data/districts_raw.json data/
cp -r /d/dataset/adcode-geohash/data/adcode_geojson data/adcode_geojson

# 2. 导出名称表
uv run tools/export_admin_names.py \
  --source 'D:/dataset/adcode-geohash/data/geohash6_district.sqlite' \
  --out data/admin_names.json
uv run tools/export_dim_adcode.py

# 3. 试点（浙江 11 个地级市）
uv run build_h3.py --res 8 \
  --sample 'D:/dataset/adcode-geohash/data/test_zhejiang.json' \
  --out-sqlite data/pilot_res8.sqlite --out-json data/pilot_res8.json
uv run tools/verify_h3.py \
  --sqlite data/pilot_res8.sqlite --json data/pilot_res8.json \
  --sample 'D:/dataset/adcode-geohash/test_zhejiang.json'

# 4. 全量构建（sqlite / json / parquet 三件中间产物）
uv run build_h3.py --res 8

# 5. 边界格富集（claims 多 owner 声明集 + res9 子格精判，幂等可重跑）
duckdb -f tools/enrich_boundary.sql

# 6. 校验
uv run tools/verify_h3.py

# 7. 对拍（多供应商：selfcheck 零 Key 默认 / tencent / nominatim / amap，见 §七）
AMAP_KEY=<你的高德Web服务Key> uv run tools/verify_sample.py

# 8. v2 主表多精度化（构建产物 → v2 数据集，纯重组零重新推导）
uv run tools/build_v2.py
# 输出 data/h3_adcode_v2.{sqlite,json,parquet}；断言期望值派生自源库：零丢失 + 精化完整性 7/7 + 父链
```

注意：必须用 `uv run build_h3.py`，不是 `uv run python build_h3.py`——后者不会读取 PEP 723 内联依赖。

## 四、表结构

### v2.1.0 主表 `h3_adcode`（多精度，决策引擎大库映射表）

```sql
CREATE TABLE h3_adcode (
  h3 INTEGER PRIMARY KEY,      -- res8/res9 混存（H3 ID 自含分辨率位段，值域不相交）
  res INTEGER NOT NULL,        -- 8 / 9
  adcode TEXT NOT NULL,
  boundary INTEGER NOT NULL,   -- 0=格心确凿 1=投票/force/缝隙继承
  parent_h3 INTEGER,           -- 仅 res9 行：所属 res8 边界格
  parent_adcode TEXT           -- 仅 res9 行：被精化的原声明 adcode
);
CREATE INDEX idx_h3_adcode_adcode ON h3_adcode(adcode);
CREATE INDEX idx_h3_adcode_res ON h3_adcode(res);
CREATE INDEX idx_h3_adcode_parent ON h3_adcode(parent_h3);
CREATE VIEW h3_cells_res8 AS           -- v1 兼容视图（verify_h3.py 零改动通过）
  SELECT h3, adcode, boundary FROM h3_adcode WHERE res = 8;
CREATE VIEW h3_cells_res9_boundary AS
  SELECT h3, adcode, parent_h3, parent_adcode, boundary FROM h3_adcode WHERE res = 9;
CREATE VIEW v_h3_cells AS
  SELECT h3, res, adcode, boundary FROM h3_adcode;
CREATE TABLE admin_names (
  adcode TEXT PRIMARY KEY, province TEXT, city TEXT, district TEXT
);
CREATE TABLE h3_cells_res8 (
  h3 INTEGER PRIMARY KEY, adcode TEXT NOT NULL, boundary INTEGER NOT NULL
);
CREATE INDEX idx_res8_adcode ON h3_cells_res8(adcode);
CREATE TABLE dataset_meta (key TEXT PRIMARY KEY, value TEXT);
-- v1.1 新增（边界格富集，主表零改动）：
CREATE TABLE h3_boundary_claims (
  h3 INTEGER, adcode TEXT, is_primary INTEGER,
  center_hit INTEGER, vertex_votes INTEGER, boundary INTEGER
);  -- boundary=1 格的多 owner 声明集：中心命中 ∨ 顶点投票≥4 的全部县（16,732 行）
CREATE TABLE h3_cells_res9_boundary (
  h3 INTEGER PRIMARY KEY, adcode TEXT, parent_h3 INTEGER,
  parent_adcode TEXT, boundary INTEGER
);  -- 边界格的 res9 子格精判（8,868 × 7 = 62,076 格，boundary=0 为格心确凿）
CREATE VIEW v_h3_cells AS
  SELECT h3, 9 AS res, adcode, boundary FROM h3_cells_res9_boundary
  UNION ALL
  SELECT h3, 8 AS res, adcode, boundary FROM h3_cells_res8;
  -- 统一查询视图：点查 WHERE h3 IN (res9格, res8格)，双命中取 res=9（更细者）
  -- 注意：视图需经 SQLite 原生通道创建（Python sqlite3）；DuckDB 对 ATTACH 库
  --      的 CREATE VIEW 不支持 UNION ALL 复合查询（实测语法错），但**可读**该视图
```

`boundary`：

- `0` = 格心判定命中，归属确凿；
- `1` = 格心未命中，靠格心 + 6 顶点多数票（≥4）归属，边界带格，消费方可降级。

### adcode 层级维表（已纳入产物）

`admin_names` 只存 `adcode → 省/市/区名`。本库同时输出 `dim_adcode`，用于按父级汇总、按层级筛选，以及处理直辖市、省直辖县等例外。实测 3,236 行：33 省 + 329 市 + 2,874 区县。

```sql
CREATE TABLE dim_adcode (
  adcode        TEXT PRIMARY KEY,   -- 6 位县级 / 9 位乡级，文本存
  name          TEXT NOT NULL,
  level         INTEGER NOT NULL,   -- 1省 2市 3 区/县 4乡/街道
  parent_adcode TEXT,               -- 自关联父级
  province_code TEXT,               -- 冗余：所属省，便于按省汇总
  city_code     TEXT,               -- 冗余：所属市；直辖市/省直辖县可等于省码或为空
  full_name     TEXT,               -- '广东省/深圳市/福田区'
  data_version  TEXT,               -- 民政部 / DataV 数据版本
  valid_from    TEXT,
  valid_to      TEXT
);
CREATE INDEX idx_dim_adcode_parent ON dim_adcode(parent_adcode);
CREATE INDEX idx_dim_adcode_province ON dim_adcode(province_code);
```

示例行：

| adcode | name | level | parent_adcode | province_code | city_code |
| --- | --- | --- | --- | --- | --- |
| `440000` | 广东省 | 1 | NULL | 440000 | NULL |
| `440300` | 深圳市 | 2 | 440000 | 440000 | 440300 |
| `440304` | 福田区 | 3 | 440300 | 440000 | 440300 |
| `110101` | 东城区 | 3 | 110000 | 110000 | NULL |
| `429004` | 仙桃市 | 3 | 420000 | 420000 | NULL |

层级规则（**官方文档**）：省级后 4 位 `0000`，地级后 2 位 `00`，县级 6 位全有；乡级 9 位＝前 6 位县级＋3 位乡级。依据民政部《行政区划代码管理办法》第七至第十条（[国务院公报](https://www.gov.cn/gongbao/2025/issue_12226/202508/content_7036972.html)）。

用显式 `parent_adcode` 而不是只靠前缀截取，原因是前缀法有几类例外：北京/上海/天津/重庆的区县直接挂省，中间层是汇总码；省直辖县（第 3–4 位为 `90`）不属于任何地级市；东莞、中山等无区县的地级市会补 `99` 占位码；台湾、香港、澳门只有省级。按前缀推导在这些场景会错。

祖先链与按省汇总：

```sql
WITH RECURSIVE ancestors(adcode, name, level) AS (
  SELECT adcode, name, level FROM dim_adcode WHERE adcode = '440304'
  UNION ALL
  SELECT p.adcode, p.name, p.level
  FROM dim_adcode p JOIN ancestors a ON p.adcode = a.parent_adcode
)
SELECT * FROM ancestors;

SELECT d.name AS province, COUNT(*) AS cells
FROM h3_cells_res8 c JOIN dim_adcode d ON c.adcode = d.adcode
WHERE d.province_code = '44' AND d.level = 1
GROUP BY d.name;
```

边界与取舍：

- `h3_cells_res8` 已有 `adcode`，按行政层级汇总时直接 JOIN `dim_adcode`，不要在格子表里冗余存父级 H3 cell。
- H3 父层级仍按「关键约定」由应用侧 `h3.cell_to_parent` 现算；`dim_adcode` 只解决行政层级。
- 行政区划会调整，废止码不再复用（办法第十一条）。`dim_adcode` 已预留 `data_version` / `valid_from` / `valid_to`，但源数据未提供版本，**当前三列为空字符串**；跨年对比前需自行补版本。
- `dim_adcode.json` 由 `tools/export_dim_adcode.py` 生成，`build_h3.py` 把它同步写进 SQLite 的 `dim_adcode` 表和 JSON 的 `dim_adcode` 顶层 key，Parquet 不冗余带层级字段。

## 五、构建算法

1. 县级 geometry 用 `shapely.shape()` + `shapely.prepare()` 原地预编译。
2. 候选集召回完备化（v2.1）：`geo_to_cells` 格心命中格 ∪ `polygon_to_cells_experimental(…, 'overlap')` 相交格 ∪ 各自 `grid_disk(…, 1)` 邻域——修复孤立碎片格召回缺口（香港离岛 2 格实证）。
3. 极小多边形无中心命中时，用 bbox 密集采样补候选。
4. 阶段 1：候选格心 `contains_xy` 命中 → `boundary=0`。
5. 阶段 2：未命中格用格心 + 6 顶点共 7 点投票，≥4 票 → `boundary=1`。
6. 单元按多边形面积从小到大处理，极小单元优先。
7. 零格子单元用密集采样强制覆盖归属。
8. 先写 SQLite，再从 SQLite 流式生成 JSON，避免重复条目。

## 六、查询范式

### v2 单表点查（推荐线上入口；一条 SQL，res 大者优先）

```python
import h3, sqlite3
conn = sqlite3.connect('file:data/h3_adcode_v2.sqlite?mode=ro&immutable=1', uri=True)
c9 = h3.latlng_to_cell(lat, lng, 9)
c8 = h3.cell_to_parent(c9, 8)                # = latlng_to_cell(lat, lng, 8)
row = conn.execute(
    'SELECT res,adcode,boundary FROM h3_adcode WHERE h3 IN (?,?) ORDER BY res DESC LIMIT 1',
    (h3.str_to_int(c9), h3.str_to_int(c8))).fetchone()
# res=9 命中 → 边界精判；仅 res=8 → 常规；无行 → miss（海域/境外）
```

### v1 范式（兼容视图路径，语义等价）

```python
import h3, sqlite3
cell = h3.latlng_to_cell(lat, lng, 8)        # lat/lng 为 GCJ-02
ci = h3.str_to_int(cell)
conn = sqlite3.connect('data/h3_cells_res8.sqlite')
row = conn.execute(
    'SELECT n.province,n.city,n.district,c.boundary '
    'FROM h3_cells_res8 c JOIN admin_names n ON c.adcode=n.adcode '
    'WHERE c.h3=?', (ci,)
).fetchone()
```

按区县反查格子：

```sql
SELECT h3 FROM h3_cells_res8 WHERE adcode='330106';
```

父层级应用侧现算：

```python
parent7 = h3.cell_to_parent(cell, 7)
```

边界格多 owner 与 res9 下钻（v1.1 新增）：

```python
# 默认查询走主表（单 owner）；需要归属分歧全貌时查 claims 表：
conn.execute(
    'SELECT c.adcode,n.district,c.is_primary,c.vertex_votes '
    'FROM h3_boundary_claims c JOIN admin_names n ON c.adcode=n.adcode WHERE c.h3=?', (ci,))
# 精度下钻（boundary=1 的格，点 → 所在 res9 子格 → 子格 adcode）：
c9 = h3.latlng_to_cell(lat, lng, 9)          # 或 cell_to_children(parent, 9) 枚举
conn.execute('SELECT adcode,boundary FROM h3_cells_res9_boundary WHERE h3=?',
             (h3.str_to_int(c9),))
# 统一视图（推荐线上入口）：res9 子格优先，双命中取 res=9
rows = conn.execute('SELECT res,adcode,boundary FROM v_h3_cells WHERE h3 IN (?,?)',
                    (h3.str_to_int(h3.latlng_to_cell(lat, lng, 9)),
                     h3.str_to_int(h3.latlng_to_cell(lat, lng, 8)))).fetchall()
```

决策引擎 / 风控引擎自定义节点（坐标 → 地理位置，ip2region 式内嵌查询）：

**连接初始化（进程级一次）**——数据集文件构建后不变，`immutable` 免锁免 WAL，多进程/多线程安全：

```python
conn = sqlite3.connect('file:.../h3_cells_res8.sqlite?mode=ro&immutable=1', uri=True)
conn.execute('PRAGMA query_only=1')
conn.execute('PRAGMA mmap_size=614400000')    # 整库 mmap（604MB）
cur = conn.cursor()                            # 预编译语句进程级复用
```

**节点决策链**（一次点查，实测 **2.4 µs/次** 含 admin_names JOIN，2026-12-14 一万次基准）：

```python
c8 = h3.latlng_to_cell(lat, lng, 8)            # GCJ-02 直喂（与库同系）
row = cur.execute(
    'SELECT n.province,n.city,n.district,n.adcode,c.boundary '
    'FROM h3_cells_res8 c JOIN admin_names n ON c.adcode=n.adcode WHERE c.h3=?',
    (h3.str_to_int(c8),)).fetchone()

if row is None:              # miss：海域/境外（不在 2,874 县格内）→ 引擎默认策略
    ...
elif row['boundary'] == 0:   # 确凿归属（confidence=high）
    ...
else:                        # 边界格：精度下钻 + 分歧全貌
    r9 = cur.execute('SELECT adcode,boundary FROM h3_cells_res9_boundary WHERE h3=?',
                     (h3.str_to_int(h3.latlng_to_cell(lat, lng, 9)),)).fetchone()
    if r9:                     # res9 子格精判（通常 boundary=0）
        ...
    claims = cur.execute(
        'SELECT c.adcode,n.district,c.is_primary,c.vertex_votes '
        'FROM h3_boundary_claims c JOIN admin_names n ON c.adcode=n.adcode WHERE c.h3=?',
        ...).fetchall()        # 多候选（is_primary 优先）
```

**miss 分类**：海域/境外（坐标不在县格覆盖内）→ 引擎默认策略（跳过地理条件 / 用车辆注册属地）；res9 继承行（多边形缝隙）→ 边界带语义，按 claims 输出多候选。

**热路径警告**：`v_h3_cells` 视图语义正确（双命中取 res=9）但实测 **15.2 ms/次**（ORDER BY res DESC 触发 UNION 分支物化）——**热路径用两段直查（主表 2.4 µs + res9 直查），视图仅 ad-hoc/分析用**。

## 七、质量锚点

**2026-12-14 v2.1.0 全链重建，已实测：**

| 维度 | 数值 |
|---|---|
| 县级单元 | 2,874 |
| 归属格子 | **13,917,432**（H3 res 8；v2.1 召回完备化 +2） |
| 边界格 `boundary=1` | 8,868（占 0.064%） |
| 有格子的 adcode | **2,874 / 2,874**（missing=0） |
| 孤儿 adcode | 0 |
| 强制归属单元 | 1（澳门望德堂区 `820003`，4 个边界格） |
| `dim_adcode` 行数 | 3,236（33 省 + 329 市 + 2,874 区县），坏父级 0 |
| SQLite 体积 | 604 MB（`h3_cells_res8` + `admin_names` + `dim_adcode` + `dataset_meta`） |
| JSON 体积 | 413 MB（含 `dim_adcode` 顶层 key） |
| Parquet 体积 | 37 MB（`h3` int64 + `adcode` + `boundary`，zstd） |
| `dim_adcode.json` 体积 | 631 KB |
| `data/` 总量 | 约 1.14 GB（推断：原 1.1 GB + Parquet 37 MB） |
| 构建耗时 | 1,648 s（SQLite 驱动去重，峰值内存显著降低；浙江 11 市试点 2 s） |
| verify_h3 校验耗时 | 32.0 s（2026-12-14 实测；v2-aware 全量计数后 match 双 True + 几何抽样 500+200） |
| verify_sample selfcheck 300 样本耗时 | 122 s（2026-12-14 实测；纯 Python 射线法逐点 bbox 扫描为瓶颈） |
| 边界格富集（v1.1 引入，v2.1 重算） | claims 16,732 行（8,868 主 + 7,864 备选 owner，每边界格主声明必有 ✓）；res9 子格 62,076 = 8,868×7 精确，未解析继承 2,814 |
| res9 精度实证 | 澳门争议格 613633277321805823 → 7 子格 **6:1 分属花地玛/望德**——res8 force 归属在 res9 被几何修正 |
| SQLite 点查延迟（immutable+mmap） | **2.4 µs/次**（含 admin_names JOIN，1 万次实测，2026-12-14）；⚠️ v_h3_cells 视图热路径 15.2 ms/次勿用 |
| 决策引擎节点适配 | ip2region 式内嵌查询：immutable 只读 + 整库 mmap + 预编译语句；miss 仅海域/境外（README §六） |
| v2.1.0 召回完备化（2026-12-14） | 13,979,508 行（res8 13,917,432 + res9 62,076）；断言派生自源库全过（零丢失 / 精化完整性 7/7 / 父链）；候选 center∪overlap∪ring1 修复香港离岛 2 格召回缺口；与 DuckDB 分支（GEOS 中心判定 + 全精度投票点 + 同款 force 网格）**行级完全一致 diff=0**（终局验证）；全链构建 7m43s + 富集 7s + 重组 87s |

校验结果：

`verify_h3.py` 完整跑通（2026-12-14，v2.1.0 产物；v2-aware 全量计数后 match 双 True）：

- `quick_check` = ok
- SQLite（`h3_adcode` 全量表）：cells=13,979,508（res8 13,917,432 + res9 62,076），names=2,874，distinct_adcodes=2,874，boundary=11,682，orphan=0，missing=0
- JSON / SQLite 一致：cells=13,979,508，boundary=11,682，**match=True**；含 `dim_adcode` 顶层 key
- `dim_adcode`：3,236 行，orphan=0，bad_parent=0
- Parquet / SQLite 一致：rows=13,979,508，boundary=11,682，**match=True**
- 几何抽样：`boundary=0` 抽 500 全部命中（ok=500，out=0）；`boundary=1` 抽 200 全部符合兜底语义（ok=200，out=0）

与现有 geohash6 的 15,934,765 格同量级；cell ID 不同，不要求互转。

极小单元处理：单元按多边形面积从小到大处理；澳门望德堂区 `820003` 比一个 res 8 cell 还小，采用 bbox 密集采样按采样点命中分配 4 个格，`boundary=1`，并覆盖相邻堂区原先占用的格。

**外部对拍状态（2026-12-14）**：`tools/verify_sample.py` 已改造为**多供应商可插拔**，四种对拍通道：

| 通道 | Key | 坐标系 | 定位 |
|---|---|---|---|
| `selfcheck`（**默认，零 Key 零外部**） | 不需要 | GCJ-02 同系 | 纯 Python 射线法对拍 `districts_raw.json` 源多边形——与构建侧 shapely **完全独立**的实现 |
| `tencent` | 免费 Key 注册即得 | GCJ-02 同系 | 腾讯位置服务，返回 adcode，外部真值 |
| `nominatim` | 无 Key | WGS84（内置 GCJ→WGS 转换） | OSM 逆地理；中国县级覆盖不齐，覆盖缺口单独计数 |
| `amap` | AMAP_KEY | GCJ-02 同系 | 原路径保留 |

**selfcheck 已跑（2026-12-14，v2.1.0 产物复跑）**：300 样本（含 boundary=1 边界格）**OK 300 / DIFF 0 / 覆盖缺口 0 / 请求失败 0**——与 shapely 独立的纯 Python 射线法对全部抽样格零分歧，独立实现交叉验证通过。

**在线供应商对拍**：`tencent`（免费 Key 注册即得，GCJ-02 同系最推荐）与 `nominatim`（零 Key，WGS84 + 中国县级覆盖不齐的 smoke test）已实现待跑；`amap` 原路径保留。跑法：`uv run tools/verify_sample.py --provider <名> --limit <n>`。既有 geohash6 版本同量级同构，Key 可得后回填本节。

## 九、许可协议

| 对象 | 许可 | 说明 |
| --- | --- | --- |
| 代码（`build_h3.py` / `tools/` / 文档） | **MIT**（见 `LICENSE`） | 脚本与文档最宽松，学习用途友好 |
| 数据产物（`h3_cells_res8.sqlite/json/parquet`、`dim_adcode.json`，随 GitHub Release 分发，不入 Git） | **CC BY 4.0** | 数据集通用许可；转载/再分发须署名本项目 |

数据来源声明：县级 geometry 来自 [DataV.GeoJSON](http://datav.aliyun.com/portal/school/atlas/area_selector) 公开接口缓存（GCJ-02）；行政区划代码依据民政部《行政区划代码管理办法》（[国务院公报](https://www.gov.cn/gongbao/2025/issue_12226/202508/content_7036972.html)）。**DataV.GeoAtlas 的地图数据来源为高德开放平台**（[阿里云官方文档](https://help.aliyun.com/zh/datav/datav-7-0/user-guide/introduction-to-features-of-a-range-selector)），高德侧标注审图号 GS(2025)5996 号。本数据集为 GCJ-02 数值直喂的**同系自洽私有网格**，与 H3 官方 WGS84 网格不可互换；仅供学习与验证。**合规边界**：本库分发的三格式产物均为 `h3 → adcode` 映射（无原始几何坐标），原始 GeoJSON 不入 Git、不进 Release；正式对外分发前建议核对高德开放平台服务条款对衍生数据的约束。

## 八、数据分发渠道（v2.0.0 起）

| 渠道 | 内容 | 说明 |
| --- | --- | --- |
| GitHub Release | v1.0.0 / v1.1.0 产物 | 公开下载（CC BY 4.0） |
| **OSS `oss://ryefccd/adcode/`** | **v2.0.0 起数据仅 OSS**（bucket 私有，需 AK）；`v1.1.0/` 四件、`v2.0.0/`、`v2.1.0/` 六件均已镜像 | 国内直连快；版本进路径不覆盖 |
| GitHub 仓库 | **代码与文档 always GitHub**（main + duckdb-build 分支） | 数据不入 Git（.gitignore） |

## 八·一、关联文档

- [docs/geofence-h3-design.md](docs/geofence-h3-design.md)——围栏 / 站点的 H3 + GEOS 存查设计（层级不互斥、多 owner、priority 裁决）
- [docs/tiny-unit-boundary-sampling.md](docs/tiny-unit-boundary-sampling.md)——极小单元 bbox 增采样兜底原理与 820003 实例
- [docs/sqlite-point-lookup-duckdb-analytics.md](docs/sqlite-point-lookup-duckdb-analytics.md)——SQLite 线上点查与 DuckDB 分析查询的分工与示例
- [docs/admin-division-sources.md](docs/admin-division-sources.md)——行政区划数据来源与版本管理（2024-2026 渠道变迁 / 国家地名信息库 / 乡级与年更路径）
- [docs/geometry-data-sources.md](docs/geometry-data-sources.md)——几何数据来源（DataV 主源 URL 模式 / WGS84 对拍源 / 乡级缺口）
- [docs/cube-quad-hilbert-design.md](docs/cube-quad-hilbert-design.md)——A 基型深潜：cube+quad+Hilbert 设计规格（quadratic 投影 / 哨兵位编码 / 跨面连续机制 / 官方量化数字）
- [docs/boundary-cell-strategies.md](docs/boundary-cell-strategies.md)——边界格分歧处理（多 owner + res9 下钻执行记录 / 业界四实践 / 分摊待办）
