# 极小行政单元的 H3 边界格兜底：澳门望德堂区 820003

> 背景：`adcode-h3geo` 用 H3 res 8 做「以格定县」映射，正常规则要求 cell 中心落在县多边形内。澳门望德堂区 `820003` 面积小于一个 res 8 格，正常规则分配到 0 格。  
> 场景：极小 polygon、飞地、港澳堂区出现 missing adcode 时。结论：用 bbox 密集采样按「采样点命中」分配 cell，并标记 `boundary=1`，可补齐归属且不伪造格心确凿性。

## 一、现象

全量构建后校验脚本报告：

```text
sqlite: cells=13917430 names=2874 distinct_adcodes=2873 ... missing=1
missing adcodes: ['820003']
```

`admin_names` 里有 `820003 澳门特别行政区 / 澳门特别行政区 / 望德堂区`，但 `h3_cells_res8` 里没有任何 adcode 为 `820003` 的行。

定位 SQL：

```sql
SELECT n.adcode
FROM admin_names n
LEFT JOIN h3_cells_res8 g ON n.adcode = g.adcode
WHERE g.adcode IS NULL;
```

## 二、为什么格心判定失败

H3 res 8 的平均六边形面积约 **0.737 km²**、平均边长约 **531 m**（H3 官方统计表）。

望德堂区多边形实测：

| 项 | 值 |
|---|---|
| bbox | lng `113.548575~113.559753`，lat `22.191999~22.200742` |
| 面积 | `5.858e-05 deg²`，纬度 22.2° 附近约 **0.67 km²** |
| `h3.geo_to_cells(geometry, 8)` | 0 个 cell |

`h3.geo_to_cells` 返回的是**中心点落在多边形内**的 cell。堂区面积小于平均格面积，因此没有任何一个 res 8 cell 的中心落进它内部。这是网格分辨率与多边形尺度的关系，不是 H3 库错误。

正常阶段 1 的代码语义是：

```python
lat, lng = h3.cell_to_latlng(cell)
hit = shapely.contains_xy(polygon, lng, lat)   # 判断 cell 中心是否在多边形内
```

`hit` 全为 `false`，所以该单元一个格子都拿不到。

## 三、bbox 增采样原理

兜底逻辑不要求 cell 中心在 polygon 内，而是要求**格子覆盖的某个采样点在 polygon 内**。

步骤：

1. 取多边形 bbox：`(min_lng, min_lat, max_lng, max_lat)`。
2. 用 res 8 平均边长推导采样步长：

```text
lat_step = edge_km / 111.32 / 20
lng_step = edge_km / (111.32 × cos(mid_lat)) / 20
```

对 `820003`：

```text
lat_step ≈ 0.531414 / 111.32 / 20 ≈ 0.0002387°
lng_step ≈ 0.531414 / (111.32 × cos(22.196°)) / 20 ≈ 0.0002578°
```

3. 在 bbox 内按步长生成密集采样点。实测约 1,628 个点，其中约 950 个落入堂区多边形。
4. 对每个命中点执行 `h3.latlng_to_cell(lat, lng, 8)`，得到它所在的 H3 cell。
5. 对 cell 去重，得到 4 个格子。
6. 这些 cell 的格心仍不在堂区内，所以归属标记 `boundary=1`。
7. 用 `INSERT OR REPLACE` 写入，必要时覆盖相邻堂区先前占用的同格。

核心代码（`build_h3.py` 的 `force_sample_cells()`）：

```python
def force_sample_cells(geom, res):
    min_lng, min_lat, max_lng, max_lat = geom.bounds
    edge = EDGE_KM[res]
    lat_step = edge / 111.32 / 20.0
    mid_lat = (min_lat + max_lat) / 2.0
    lng_step = edge / (111.32 * math.cos(math.radians(mid_lat))) / 20.0
    cells = set()
    lat = min_lat
    while lat <= max_lat:
        lng = min_lng
        while lng <= max_lng:
            if geom.contains(Point(lng, lat)):
                cells.add(h3.latlng_to_cell(lat, lng, res))
            lng += lng_step
        lat += lat_step
    return [(c, h3.str_to_int(c)) for c in cells]
```

注意这里的判定对象是**采样点**，不是 cell 中心。

## 四、真实执行结果

`820003` 最终获得 4 个格子，全部 `boundary=1`：

| H3 cell | boundary | 格心 (lat, lng) | 格心在堂区内 |
|---|---:|---|---|
| `88410365adfffff` | 1 | (22.193329, 113.547308) | 否 |
| `8841036ed1fffff` | 1 | (22.198065, 113.561375) | 否 |
| `8841036ed3fffff` | 1 | (22.199647, 113.552649) | 否 |
| `8841036edbfffff` | 1 | (22.191747, 113.556034) | 否 |

构建日志：

```text
force-assign 1 units: ['820003']
done: units=2874 cells=13917430 boundary=8866 force=1
```

最终校验：

```text
sqlite: cells=13917430 names=2874 distinct_adcodes=2874 ... missing=0
```

## 五、执行步骤

### 1. 发现缺失

```bash
cd /d/dataset/adcode-h3geo
uv run tools/verify_h3.py
```

看 `missing` 与 `missing adcodes`。

### 2. 定位并检查几何

```bash
PYTHONIOENCODING=utf-8 uv run --with 'h3==4.5.1' --with 'shapely==2.2.0' python - <<'PY'
import json, h3
from shapely.geometry import shape

raw = json.load(open('data/districts_raw.json', encoding='utf-8'))
f = next(x for x in raw if str(x['adcode']) == '820003')
g = shape(f['geometry'])
print('bounds:', g.bounds)
print('area deg2:', g.area)
print('geo_to_cells:', len(h3.geo_to_cells(g, 8)))
PY
```

预期：`geo_to_cells` 为 0。

### 3. 密集采样并列出格子

```python
for cell, ci in force_sample_cells(g, 8):
    lat, lng = h3.cell_to_latlng(cell)
    print(cell, ci, lat, lng, g.contains(Point(lng, lat)))
```

预期：4 个 cell，格心判定均为 `False`。

### 4. 重建产物

```bash
uv run build_h3.py --res 8
```

脚本会在主循环后检测零格子单元，自动执行强制采样归属。

### 5. 验证

```bash
uv run tools/verify_h3.py
```

必须满足：

- `missing=0`
- `distinct_adcodes = names = 2874`
- `820003` 有 4 行，且全部 `boundary=1`

## 六、边界与风险

| 项 | 边界 |
|---|---|
| 适用范围 | 仅用于「主流程零格子」的极小单元；正常多边形不要走该分支 |
| 置信度 | `boundary=1`，格心不在区域内，存在与邻区共格的可能 |
| 消费侧 | 严格判定应降级到市 / 省级，或回退到原始 polygon 做精确点面判定 |
| 坐标系 | polygon 与采样点均为 GCJ-02 数值；不得与 WGS-84 混用 |
| 覆盖写入 | `INSERT OR REPLACE` 会改变邻近单元的格子数；只在极小单元上启用 |

## 七、依据

- H3 res 8 面积与边长：H3 官方分辨率统计表。
- `geo_to_cells` 语义：返回中心点落在 shape 内的 cell，来自 h3-py 4.5.1 文档。
- 望德堂区 bbox、面积、4 个 cell、格心判定：本地实测。
- 采样步长推导：球面近似，纬度 22.2° 处 1° 纬度约 111.32 km，1° 经度约 `111.32 × cos(lat)` km。

关联文档：[README.md](../README.md)（重建流程、schema、质量锚点）｜ [geofence-h3-design.md](geofence-h3-design.md)（围栏 / 站点 H3 + GEOS 设计）
