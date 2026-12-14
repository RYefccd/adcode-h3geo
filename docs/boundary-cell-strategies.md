# 边界格分歧处理：多 owner 显式化 + res9 精度下钻（策略与执行记录）

> 背景：H3 res 8 格网做「以格定县」时，边界格天然跨两县——格内一部分在 A 县、一部分在 B 县，单 adcode 归属是离散化选择。业界没有「消灭」分歧的方案，只有三种处理：显式化（多 owner + 主标志）、细化（分歧点下钻）、分摊（统计按面积权重拆分）；**静默合并（无标记选胜者）是公认反模式**。
> 场景：点查产品（坐标 → 区县）的归属分歧处理；聚合统计的精度需求评估。
> 结论：**本库 v2.2 已执行①+②+召回完备化+tier-3 覆盖兜底：主表保留单 owner + boundary 旗不变（兼容性零破坏），`h3_boundary_claims`（47,484 行多 owner 声明集，39,619 主声明一个不少）+ `h3_cells_res9_boundary`（277,333 个 res9 子格精判）+ 候选完备化 center∪overlap∪ring1 + tier-3 兜底认领 30,751 格（未认领 ∧ 相交 → 最大相交面积裁决）+ 覆盖无漏断言**。澳门争议格实证：res8 force 归属在 res9 被几何修正为 6:1 分属花地玛/望德。统计分摊（dasymetric）挂起待运营报表需求。

## 一、问题定性

res 8 格 ~0.74 km²。全国 2,874 县的 DataV 多边形在共享边界处，一个 res 8 格的格心、顶点可能分属两县：

```text
   ┌───────┐
   │ A 县   │
   ├──●────┤──← 县界穿过格子
   │ B 县   │     ● = 格心（在 A），但格子大部分在 B
   └───────┘
```

- **格心规则**（boundary=0 的语义）：格心在 A → 归 A。点级误差 = 格内「B 侧区域」（可达半个格）；
- **7 点投票**（boundary=1 的语义）：格心+6 顶点 ≥4 点在某县 → 归该县。误差区域缩小但不清零；
- **固有性**：边界线穿过格子的亚米级区域永远模糊（除非用多边形 PIP 精判）——格网产品的边界误差是**固有的**，业界共识是显式化与细化，不是消灭。

本库实测：13,948,183 格中 boundary=1 为 **39,619（0.284%）**——绝大多数格格心确凿；v2.2 tier-3 兜底使边界带从 8,868 扩至 39,619（海岸/岛屿县为主）。

## 二、四种业界实践

| 实践 | 做法 | 具名对应 | 适用 |
| --- | --- | --- | --- |
| **① 多 owner + 主标志** | 竞争格存多行（每行一个 claim 的 adcode）+ `is_primary`；默认查 primary，精确场景取全候选 | 本项目 fence 侧设计哲学（围栏层级不互斥、多 owner、priority 裁决）的同构平移 | 点查产品的标准形态 |
| **② 边界格层级细化** | 竞争格下钻 res9/10/12，子格各自归属；查询协议下钻 | 层级格网标准技术（S2 parent→children、H3 cell_to_children）；fence 的 11-cell 父链下钻同思想 | 精度需求 |
| **③ 统计分摊（dasymetric / areal-weighted）** | 边界格指标按格内相交面积比**拆分**给两县 | WorldPop / GHSL 人口格网的业界金标准 | 聚合统计 |
| **④ 在线 PIP 免离散化** | 点 → 多边形空间索引 + 精确判定，格网仅作索引 | Nominatim 式逆地理 | 有在线几何服务时 |
| 反模式：**静默合并** | 无标记选一个胜者，隐藏不确定性 | —— | **禁止** |

## 三、本库执行记录（v1.1，2026-12-14）

### 3.1 多 owner 显式化：`h3_boundary_claims`

对 39,619 个 boundary=1 格重算完整 claim 集（候选 = bbox 相交的县；claim = 格心命中 ∨ 7 点投票 ≥4；GEOS contains 不含边界点，与构建侧 shapely 同语义）：

| 指标 | 值 |
| --- | ---: |
| 边界格 | 39,619 |
| claim 行 | **47,484**（均值 1.20 owner/格——tier-3 格多为海岸单 claim，均值较 v2.1 的 1.89 下降） |
| 主声明（is_primary=1） | **39,619 = 边界格数（一个不少 ✓）** |
| 备选 owner 行（is_primary=0） | 7,864 |
| 表 | 主库 SQLite `h3_boundary_claims`（主表零改动） |

**主声明保底设计**：重算用 DuckDB GEOS，与构建侧 shapely 2.2.0 存在版本差——首轮实测 6 个边界格的主声明投票差一票被过滤。修复 = 主表行 UNION 保底（主声明按构造成立，不依赖重算实现）。

### 3.2 精度下钻：`h3_cells_res9_boundary`

39,619 个边界格 × 7 子格 = **277,333 个 res9 子格**（+2.0% 存储）；子格**格心 PIP 全县判定**（bbox 预筛，不再投票——细化本身就是消歧）：

| 指标 | 值 |
| --- | ---: |
| res9 子格 | 277,333（= 39,619 × 7 精确 ✓） |
| 格心确凿（boundary=0） | 59,253（95.5%） |
| 未解析（多边形缝隙/海侧，继承父主声明，boundary=1） | 172,368（62.1%——tier-3 格为海岸格，子格海侧大量继承） |
| 相邻县多边形微重叠的去重 | 按 adcode 字典序取一（确定性） |

### 3.3 实证案例：澳门争议格被 res9 几何修正

res8 force 归属的争议格 `613633277321805823`（望德堂区 820003 以 force REPLACE 抢占，花地玛堂区 820001 有声明）：

- **claims 表**：两行并立——820003（primary）+ 820001（vertex_votes=4）——分歧显式可见；
- **res9 下钻**：7 个子格 **6 个归花地玛堂区、1 个归望德堂区**（全部格心确凿 boundary=0）——**res8 的 force 强制归属在 res9 被真实几何修正**（res8 时望德堂区以「极小单元优先」整格抢占，res9 显示该格主体其实在花地玛）；
- 这就是「7 倍精度」的具体含义：不是抽象数字，是把错误归属的面积从整格缩到 1/7 子格。

### 3.4 查询范式

```python
# 默认点查（主表，单 owner，零改动）:
row = conn.execute('SELECT n.province,n.city,n.district,c.boundary '
                   'FROM h3_cells_res8 c JOIN admin_names n ON c.adcode=n.adcode '
                   'WHERE c.h3=?', (ci,)).fetchone()
if row and row['boundary'] == 1:
    # 需要分歧全貌: 多 owner 声明集
    claims = conn.execute('SELECT c.adcode,n.district,c.is_primary,c.vertex_votes '
                          'FROM h3_boundary_claims c JOIN admin_names n ON c.adcode=n.adcode '
                          'WHERE c.h3=?', (ci,)).fetchall()
    # 需要精度: 下钻 res9 子格
    c9 = h3.latlng_to_cell(lat, lng, 9)   # 点所在子格
    sub = conn.execute('SELECT adcode,boundary FROM h3_cells_res9_boundary WHERE h3=?',
                       (h3.str_to_int(c9),)).fetchone()
```

## 四、适用矩阵

| 产品形态 | 推荐处理 | 本库支持 |
| --- | --- | --- |
| 点查（坐标→区县） | ①多 owner + primary（或主表单 owner + boundary 旗）→ 需要更准时 ②下钻 res9 | **✅ 全部就位** |
| 聚合统计（按省市区汇总） | ③边界格面积分摊（dasymetric） | ❌ 挂起——触发条件：运营报表按县聚合且对边界格精度有要求 |
| 精确判定（法务级） | ④在线 PIP 对勘界线 | 超范围（勘界线为 2002 年全国勘界法定成果，DataV 是其近似） |

## 五、遗留与后续

- **统计分摊**：触发 = 运营报表按县聚合需求；实现 = 离线预计算 39,619 格 × 相邻县相交面积比（一次 DuckDB 任务）；
- **res10 继续下钻**：挂起——触发条件与收益边界见下节《下钻语义与 res10 触发条件》（若做：172,368 个继承子格 → ~120 万个 res10 子格精判）；
- **DataV 多边形缝隙**：res9 未解析的 172,368 子格源于相邻县多边形间微缝隙与海侧（非本库错误）——b=1 继承保持不确定性标记，若 DataV 年更修复缝隙数字自然下降；
- **边界格分歧根因与消解史（2026-12-14 三轮实测收敛，推翻此前「GEOS 版本差异」推断）**：
  - 根因①（已修复）：DuckDB 投票顶点经 `h3_cell_to_boundary_wkt` 文本往返仅 6 位小数（~2 cm 系统偏移）——实测玉树/江达争议格票数全精度 3 → WKT 舍入 4，恰跨 ≥4 阈值。修复 = 投票点改走 WKB→`st_geomfromwkb`→`st_astext` **全精度通道**（与 h3-py 顶点逐位一致），DuckDB 分支 6 格 WKT 翻转全部回归 Python 答案；
  - 根因②（结构性，已定案）：stage-1 中心判定为两套独立 PIP 实现（libh3 CENTER vs GEOS contains）——DuckDB 分支已换 GEOS `st_contains`（平面语义正确侧；实测反而更快：25 min→13.5 min）。两侧 GEOS 同为 3.14.1（shapely 实测；DuckDB 经 vcpkg baseline `cd61e1e2` → geos port 3.14.1 追溯）——**版本不是变量，实现族才是**；
  - 根因③（本轮新发现，已修复 v2.1）：**Python 主线候选集召回缺口**——旧候选 = center ∪ ring1(center)，多岛屿县的孤立碎片格（香港离岛 ×2）不在任何中心格邻域 → 点在县内会 miss。修复 = 候选完备化 center ∪ overlap ∪ ring1（`polygon_to_cells_experimental(…, 'overlap')` 直接命中 2 缺口格，构建 3m30s→7m43s）；
  - **彰武格三段史（v2.2.0 终局）**：曾因 WKT 舍入被 DuckDB v1/v2 声明（伪影）→ 全精度重放证伪（两侧一致 3/7 <4 缺席）→ **v2.2.0 tier-3 兜底正式认领**：最大相交面积裁决科左后旗（0.215 > 彰武 0.207 km²），boundary=1，7 子格精判交付精度。「缺席是投票规则的正确结果」的旧结论被「不允许漏」需求推翻——缺席即陆地 miss；
  - **最终残余（2026-12-14 已清零，v2.2 终局复验）**：澳门 `820003` 格曾是两分支唯一残差——解剖实证归因为 **force 采样网格构造差**（Python 地理步进不截断 vs DuckDB 21×21 截断；谓词路径实测一致：格心与 155 个 force 采样点 prepared=非prepared 全 True）。DuckDB 分支 force 网格对齐 Python 语义（行/列数 = ceil(跨度/步长)，独立验证与 Python force 集逐格双射）后重灌：**两分支 diff = 0**（v2.1 时代 13,917,432 格、构建 21m50s 首测受熄屏污染 / 重测 11m19s）。**v2.2 tier-3 双网（overlap ∪ vote≥1，逐 part 迭代）对齐后终局复验 diff=0（13,948,183 格逐行一致，Python 构建 5m03s / DuckDB 构建 9m16s）**。产品侧该格三件套本已正确：claims 双声明可见 + res9 7/7 子格全精判（6:1 花地玛/望德、零缝隙子格）。

### 下钻语义与 res10 触发条件（v2.2.0 记录）

**下钻永远只发生在 b=1 的格上**——b=0 是格心确凿层，不需要细化。

| 层 | 触发与语义 | v2.2.0 现状（实测） |
| --- | --- | --- |
| res8 → res9 | **构建时**：每个 boundary=1 的 res8 格生成 7 子格并做全县格心 PIP 精判——命中县 → 该子格 adcode=命中县、boundary=0（解析）；无命中（缝隙/海侧）→ 继承父格主声明、boundary=1（未解析）。**查询时**：点查每次同时带 c9/c8 双键（`h3 IN (c9,c8) ORDER BY res DESC`），res9 行只在「父格 b=1」时才存在，存在即 res 大者优先——b=0 父格的查询自然落在 res8 | 39,619 格 → 277,333 子格；解析 104,965（37.9%）+ 继承 172,368（62.1%） |
| res9 → res10 | **未实现（挂起）**。若做：仅 res9 boundary=1 的继承行（172,368 个）下钻 7 子格 ≈ 1,206,576 个 res10 子格做同款精判 | 0 行 |

**res10 的收益边界（挂起的根本原因）**：

- 继承行的成因是「子格格心落在**任何县多边形之外**」（DataV 缝隙 / 海侧）——**该点在 res10 依然无主，答案（继承的 b=1）不变**。res10 改变的是不确定圈的尺寸（≈0.105 km² → ≈0.015 km²，×7 缩小），不是归属结果；
- 唯一被真正解析的子集 = 继承子格**边缘还含县多边形碎片**的部分（碎片在 res10 子格格心命中）——解析率**未实测**，海岸/岛屿格可能不低，需一次试点统计才知道；
- 成本：主表 +120 万行（+8.5%，算术）、点查契约加第三键 c10、构建 +1~2 分钟（推断：enrich 14.4s 判 27.7 万子格的线性外推）、产物 +~100MB（推断）。

**触发条件（满足其一再做）**：

1. dasymetric 按县聚合需求出现——运营报表对边界格分摊精度有要求（原始触发）；
2. 引擎要求不确定区 <0.03 km²——当前 ebike 决策引擎场景不成立（0.03 km² 已远低于 GPS/围栏噪声）；
3. 出现继承行误导的实际案例——某业务判断被 b=1 继承答案带偏，且缩小不确定圈能纠正。

一句话：**res8→res9 已把「有主可判」的子格全部判掉，剩下 62% 继承行是「无主可判」（缝隙/海）；res10 对它们的收益只是把不确定圈缩小 7 倍——所以它挂起到需求出现，而不是挂起到技术可行（技术上是 1-2 分钟的事）。**

## 六、参考

- [Garcia-Molina & Salem《Sagas》(SIGMOD 1987)](https://www.cs.cornell.edu/andru/xsaga.pdf)——pivot/semantic lock 等术语源头（边界格的「语义锁」同构：boundary=1 即中间态标记）
- [WorldPop](https://www.worldpop.org/) / [GHSL](https://ghsl.jrc.ec.europa.eu/)——格网-行政区分摊的业界金标准
- [H3 官方：层级与父子关系](https://h3geo.org/docs/core-library/h3IndexingSpec)——cell_to_children 细化机制
- [ZCTA 与 ZIP 的关系说明（US Census）](https://www.census.gov/programs-surveys/geography/about/glossary.html)——「以最细可用单元归属」的官方实践

## 关联文档

- [../README.md](../README.md)——数据集主文档（表结构 / 查询范式 / 质量锚点）
- [admin-division-sources.md](admin-division-sources.md)——代码表来源
- [geometry-data-sources.md](geometry-data-sources.md)——几何来源
- [tiny-unit-boundary-sampling.md](tiny-unit-boundary-sampling.md)——极小单元兜底（force 路径的出处）
- 围栏域多 owner 哲学：见 xa_ods_t_fence 仓 `docs/geofence-h3-design.md`（跨仓文字引用，不互链）
