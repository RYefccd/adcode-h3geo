# 几何数据来源：DataV.GeoJSON 主源与替代渠道（2026 现状）

> 背景：本库（adcode-h3geo）的格归属完全依赖县级多边形几何；主源 = DataV.GeoJSON（GCJ-02，免费无 Key，与「GCJ-02 数值直喂、同系自洽」原则同构）；WGS84 系来源（GADM/geoBoundaries/OSM）只做跨源对拍，不进重建流程。
> 场景：年更时重新拉取几何、断网兜底、跨源对拍、乡级几何缺口评估。
> 结论：**区县级 GeoJSON 的事实标准 = DataV `areas_v3/bound/{adcode}_full.json` 模式**（三个端点本轮实测在线）；官方渠道（民政部/地名信息库/天地图）不提供批量几何下载；**乡级无官方几何**——按「代码表先行、几何暂缓」处理。

## 一、主源：DataV.GeoJSON（阿里，本轮实测在线）

### 1.1 URL 模式

| 要什么 | URL | 说明 |
| --- | --- | --- |
| 全国省级面 | `https://geo.datav.aliyun.com/areas_v3/bound/100000_full.json` | 34 个省级 feature |
| 某市 + 下辖县 | `https://geo.datav.aliyun.com/areas_v3/bound/{adcode}_full.json` | **`_full` = 含子级**（330100_full = 杭州各区县） |
| 仅本级边界 | `https://geo.datav.aliyun.com/areas_v3/bound/{adcode}.json` | 单 feature，无子级 |

### 1.2 关键性质

| 性质 | 说明 |
| --- | --- |
| 坐标系 | **GCJ-02**——与 H3 lat/lng 输入同系，数值直喂无需换算（本库「同系自洽」原则的根基） |
| 访问 | HTTP GET，免费、无 Key、无鉴权头；`curl` 即可循环拉取 |
| 版本 | 目录 `areas_v3` 为现行版；历史上出现过大版本切换（v3 前旧目录）——年更时先抽一个县验证 adcode 集合 |
| 更新节奏 | 随民政部行政区划年更**滞后数日**——重灌前先核对 DataV adcode 集合与地名信息库代码表的差（`export_dim_adcode.py` 的 orphan 校验兜底） |
| 覆盖 | 省级 + 地级 + 县级；**街道/乡级无** |

### 1.3 拉取方式（年更流程）

```bash
# 从民政部/地名信息库代码表拿 adcode 清单 → 循环拉取
for ad in $(cat data/adcodes.txt); do
  curl -s -o "data/adcode_geojson/${ad}_full.json" \
    "https://geo.datav.aliyun.com/areas_v3/bound/${ad}_full.json"
  sleep 0.3   # 礼貌间隔
done
```

## 二、本项目缓存现状（本地 vs OSS，实测）

| 位置 | 内容 | 数量 |
| --- | --- | --- |
| `data/adcode_geojson/` | DataV `_full.json` 缓存（构建输入） | **511** 个文件 |
| `oss://ryefccd/adcode_geojson/` | 2026-12-09 上传的备份 | **363** 个文件（**部分镜像，少 148 个**） |

补齐命令（让 OSS 成为完整源数据备份，任何机器可重建）：

```bash
ossutil sync data/adcode_geojson/ oss://ryefccd/adcode_geojson/
```

## 三、WGS84 系参考源（跨源对拍用，不进重建）

| 来源 | 内容 | 用途 | 注意 |
| --- | --- | --- | --- |
| **GADM**（gadm.org） | CHN level 0-3（省/市/县） | 学术对拍 | 版本更新慢；中国边界版本争议处理与其自家规则 |
| **geoBoundaries**（geoboundaries.org） | CHN ADM0-2 + 全球合集 CGAZ | 跨源对拍/可视化 | 免费下载，条款逐数据集核对 |
| **osm-boundaries.com** | OSM admin_level 边界导出 | 灵活切片 | 中国的 admin_level 语义使用不统一，需逐级核对 |
| Natural Earth | 1:10m/50m/110m | 世界地图 | 粒度太粗，非区县级 |

**坐标系警告**：以上全部为 **WGS84**，与 DataV 的 GCJ-02 差一个固定偏移（转换误差 ~1 m 级）——直接混用会在边界带引入假分歧。本库「同系自洽」原则：**WGS84 源只做跨源参考，不作为格归属的判定几何**。

## 四、官方渠道的几何边界

| 官方渠道 | 几何可用性 |
| --- | --- |
| 民政部 / 中国·国家地名信息库 | **只有代码与名称，无 GeoJSON 下载**（代码表来源见 [admin-division-sources.md](admin-division-sources.md)） |
| 天地图（tianditu.gov.cn） | 官方 API（CGCS2000，需 Key），行政区划以服务接口提供，非批量下载 |
| 自然资源部标准地图服务 | 审图号地图，图片/PDF 为主，无结构化几何 |
| 高德 / 腾讯位置服务 | API 可返回行政区划边界 polyline（GCJ-02），需 Key、有配额——单点查询可用，批量拉取不合适 |

## 五、乡级几何缺口

DataV 到县级止；民政部体系（79 号令）发布省地县乡四级**代码**但无几何；OSM 有部分街道 boundary（覆盖不齐、admin_level 语义需逐个核对）。

**本库折中策略**：乡级只做维度归并（`dim_adcode` level 4 代码表 + 县级格 + 乡级隶属推导），**不画乡级格**——格归属的精度需求到县级即可（res 8 格 ~0.74 km²，乡级面积普遍小于数格，画了也会触发 820003 式兜底）。

## 六、参考

- [DataV.GeoJSON 区域选择器（在线工具 + API 说明）](http://datav.aliyun.com/portal/school/atlas/area_selector)
- [geoBoundaries](https://www.geoboundaries.org/)
- [GADM](https://gadm.org/)
- [osm-boundaries.com](https://osm-boundaries.com/)
- [行政区划数据来源与版本管理（代码表侧）](admin-division-sources.md)

## 关联文档

- [admin-division-sources.md](admin-division-sources.md)——代码表来源（与本文构成「代码 + 几何」两翼）
- [../README.md](../README.md)——重建流程与质量锚点
- [tiny-unit-boundary-sampling.md](tiny-unit-boundary-sampling.md)——极小单元兜底
- [sqlite-point-lookup-duckdb-analytics.md](sqlite-point-lookup-duckdb-analytics.md)——三格式分工
