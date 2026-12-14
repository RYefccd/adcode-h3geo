# 行政区划数据集：来源、获取与版本管理（2026 现状）

> 背景：本库（adcode-h3geo）的 `dim_adcode` 维表与年更重灌需要行政区划代码数据；2024-2026 间官方发布渠道发生**重大变化**——国家统计局停更、民政部官网栏目下线、「中国·国家地名信息库」成为唯一官方渠道（民政部令第 79 号制度化）。
> 场景：年度更新找数据源、乡级 9 位扩展（T2）、年更重灌（T3）的时间锚点、几何与代码表的来源分工。
> 结论：**唯一官方渠道 = 中国·国家地名信息库（省地县乡四级，每年 1 月发布上年末版本）**；工程最省 = GitHub 现成打包（LionixQ 2025 版 JSON）；**几何只有 DataV 到县级，乡级无官方几何**——T2 的真实成本在几何而非代码表。

## 一、渠道变迁时间线（2024-2026，决定「去哪下」）

| 时间 | 变化 | 影响 |
| --- | --- | --- |
| 2024-10 | 国家统计局「统计用区划代码和城乡划分代码」**停更**，转为内部资料，发布目录下架——**2023 版为最后一期** | 传统乡级（9 位/12 位）来源消失 |
| 2025-09-01 | **民政部令第 79 号《行政区划代码管理办法》施行**：每年 **1 月**通过国家地名信息库发布上年末**省地县乡四级**区划代码 | 官方发布制度化（编制规则见[国务院公报原文](https://www.gov.cn/gongbao/2025/issue_12226/202508/content_7036972.html)） |
| 2026 起 | 民政部官网「行政区划代码」年度栏目**下线**，统一指向国家地名信息库 | 旧路径 `mca.gov.cn/article/sj/xzqh/<年份>/` 不再是最新来源 |

历史存档：统计局《编制规则》原文可经 [web.archive.org](https://web.archive.org/web/20230413051933/http://www.stats.gov.cn/sj/tjbz/gjtjbz/202302/t20230213_1902741.html) 取回（12 位编码规则：省地县乡四级不足位补 0，村级 3 位顺序码）。

## 二、现行渠道表

| 渠道 | 内容层级 | 格式 | 对本库的用途 | 链接 |
| --- | --- | --- | --- | --- |
| **中国·国家地名信息库**（唯一官方） | **省地县乡四级**（上年末版本，每年 1 月发布） | 版本发布页 + 站内查询接口 | T2 乡级 9 位 / T3 年更重灌的权威源 | [版本发布页](https://dmfw.mca.gov.cn/XzqhVersionPublish.html) |
| GitHub 现成打包（LionixQ） | 4 级，**已更新至 2025 版**（截止 2025-12-31），源=国家地名信息库 | JSON | **T2 工程最省**——免抓取直接喂 `export_dim_adcode.py` 扩展 | [administrative-division-code-of-China](https://github.com/LionixQ/administrative-division-code-of-China) |
| modood npm 包（老牌） | 省市区街道村级 | JSON/SQL/npm | 备选；基于旧渠道，版本较旧 | [Administrative-divisions-of-China](https://github.com/modood/Administrative-divisions-of-China) |
| **DataV.GeoJSON**（本库几何源，已缓存） | 县级**几何**（GCJ-02） | GeoJSON | 格归属（`data/adcode_geojson/` 缓存，511 文件） | [区域选择器](http://datav.aliyun.com/portal/school/atlas/area_selector) |
| 民政部全国行政区划信息查询平台 | 在线浏览/变更公告 | 网页 | 变更核查 | [入口](https://xzqh.mca.gov.cn/) |
| 抓取实录（第三方） | 五级区划（含村级）经地名信息库接口 | 文章 | 接口形态参考 | [掘金：统计局停更之后如何拿到全国五级区划数据](https://juejin.cn/post/7684215630454997044) |

## 三、层级 × 来源矩阵（谁覆盖什么）

| 层级 | 6 位/9 位代码 | 名称 | 几何 | 说明 |
| --- | --- | --- | --- | --- |
| 省级（level 1） | 民政部/地名信息库 | ✓ | DataV ✓（34 个省级 `_full.json`） | 全源覆盖 |
| 地级（level 2） | 民政部/地名信息库 | ✓ | DataV ✓ | 含直辖市/省直辖县例外（dim_adcode 的 parent 显式建模已处理） |
| 县级（level 3） | 民政部/地名信息库/DataV | ✓ | DataV ✓（本库 2,874 个） | 本库现状（v1.0.0 已覆盖） |
| **乡级（level 4，9 位）** | **仅地名信息库/LionixQ** | ✓ | **无官方几何** | 代码表先行；格归属需 OSM boundary 或用县级格 + 乡级隶属推导 |
| 村级（统计用） | 统计局 2023 版（历史）/ 地名信息库接口实录 | ✓ | 无 | 已停更；需存档 |

## 四、对本项目的映射

### 4.1 dim_adcode 更新路径（T2 乡级）

```text
LionixQ JSON（4 级，2025 版）
  → tools/export_dim_adcode.py 扩展：接收 level 4 行（9 位 = 前 6 位县 + 3 位乡）
  → dim_adcode 增乡级行（level=4, parent=县级）
  → SQLite/JSON 维表同步（格子表 h3_cells_res8 不动）
```

**成本警告**：乡级**无官方几何**——若要乡级格归属，需 OSM boundary 自行维护或「县级格 + 乡级隶属推导」折中；规划按「代码表先行、几何暂缓」。

### 4.2 年更重灌（T3）时间锚点

- **每年 1 月盯国家地名信息库版本发布页**（首个按 79 号令发布的版本为 2026 年 1 月 / 2025 年末数据；下一版 2027 年 1 月 / 2026 年末数据）；
- DataV 几何通常同步或滞后数日——重灌前先核对**代码集合差**（`export_dim_adcode.py` 的 orphan/bad_parent 校验兜住）；
- `dim_adcode` 的 `data_version / valid_from / valid_to` 三列届时填真值（`data_version = 地名信息库版本号`；旧版本行置 `valid_to`，新行 `valid_from`）——废止码不复用（管理办法第十一条）。

### 4.3 版本管理约定（当前债务）

v1.0.0 的 `dim_adcode` 三列均为空字符串（源数据未带版本）——首次接入地名信息库版本号时补齐，并回填 `built_at`；`dataset_meta` 增加 `source=dataV@<拉取日期>, admin_version=<地名信息库版本>`。

## 五、变更核查清单（年更时逐条过）

- [ ] 国家地名信息库版本发布页：新版本号与发布日期
- [ ] 新增 adcode：县级→DataV 几何是否可得（无几何则该县缺格——走 tiny-unit 820003 兜底路径）
- [ ] 撤销 adcode：旧码行置 `valid_to`（**代码不复用**），格子表旧 adcode 行按撤销清单迁移
- [ ] 变更 adcode（更名/划转）：`dim_adcode` 行更新 + 格子表按几何重算
- [ ] 乡级变更：只动 `dim_adcode`（无格归属时）
- [ ] 三格式产物重建 + `verify_h3.py` 全绿 + `verify_sample.py --provider selfcheck` 零分歧

## 六、参考

- [国务院公报：行政区划代码管理办法（民政部令第 79 号）](https://www.gov.cn/gongbao/2025/issue_12226/202508/content_7036972.html)
- [国家地名信息库·区划版本发布](https://dmfw.mca.gov.cn/XzqhVersionPublish.html)
- [掘金：国家统计局停更之后，怎么拿到全国五级区划数据（接口实录）](https://juejin.cn/post/7684215630454997044)
- [LionixQ/administrative-division-code-of-China](https://github.com/LionixQ/administrative-division-code-of-China)（4 级 2025 版）
- [modood/Administrative-divisions-of-China](https://github.com/modood/Administrative-divisions-of-China)（老牌 npm）
- [DataV.GeoJSON 区域选择器](http://datav.aliyun.com/portal/school/atlas/area_selector)

## 关联文档

- [../README.md](../README.md)——数据集主文档（重建流程 / dim_adcode 表结构 / 质量锚点）
- [tiny-unit-boundary-sampling.md](tiny-unit-boundary-sampling.md)——极小单元兜底（变更核查第 2 条的兜底路径）
- [sqlite-point-lookup-duckdb-analytics.md](sqlite-point-lookup-duckdb-analytics.md)——三格式分工
- [geofence-h3-design.md](geofence-h3-design.md)——围栏域 H3 设计（与本库组合的上游）
