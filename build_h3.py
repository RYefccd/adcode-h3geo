#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.12"
# dependencies = ["h3==4.5.1", "shapely==2.2.0", "numpy==2.5.5", "pyarrow==26.0.1"]
# ///
"""build_h3.py — 构建 H3 res 8 → 区县 adcode 映射（GCJ-02 数值直喂）。

输入：data/districts_raw.json（县级 GeoJSON geometry，GCJ-02）
输出：data/h3_cells_res8.sqlite + data/h3_cells_res8.json

算法（以格定县，v2.1.1 起四级兜底 + 覆盖无漏断言）：
  1) 候选集召回完备化：center 格 ∪ overlap 格 ∪ 各自 ring1（孤立碎片格不漏）。
  2) 阶段 1：格心 contains_xy 命中 → 归属，boundary=0。
  3) 阶段 2：未命中格用格心 + 6 顶点多数票（>=4）→ 归属，boundary=1。
  4) 阶段 3（tier-3 覆盖兜底）：仍未认领且与任一提案县真实相交的格
     → 最大相交面积裁决（US Census 式），boundary=1。关闭投票平票（3-3）
     与边缘 1-3 票碎片格的「点在县内却 miss」洞（海岸探针实测 6 县 1,178 格）。
  5) 零格子单元用密集 bbox 采样强制覆盖归属（采样零命中时顶点通道保底）。
  6) 无漏断言：overlap ∪ vote≥1 追踪格必须「已认领 ∨ 证实无提案县相交」。
  7) h3 以 INTEGER 主键存 SQLite；JSON 用 15 位 hex 字符串避免 JS 精度丢失。
  8) dim_adcode 层级维表写入 SQLite/JSON；另导出 Parquet（h3 为 int64）。
"""
import argparse
import json
import math
import os
import sqlite3
import sys
import time

from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import h3
import numpy as np
import shapely
from shapely.geometry import Point, Polygon, shape
from shapely.validation import make_valid

EDGE_KM = {
    7: 1.406475763,
    8: 0.531414010,
    9: 0.200786148,
    10: 0.075863783,
}

BATCH = 100_000


def iter_units(sample_path, source_path):
    if sample_path:
        with open(sample_path, encoding="utf-8") as f:
            data = json.load(f)
        for feat in data["features"]:
            props = feat["properties"]
            yield str(props["adcode"]), props.get("name", ""), feat["geometry"]
    else:
        with open(source_path, encoding="utf-8") as f:
            data = json.load(f)
        for feat in data:
            yield str(feat["adcode"]), feat.get("name", ""), feat["geometry"]


def candidate_cells(geom_json, geom, res):
    """召回完备化（v2.1）+ 覆盖追踪（v2.1.1 无漏保证）：返回 (候选全集, overlap 子集)。

    候选 = center 格 ∪ overlap 格 ∪ 各自 ring1（修复多岛屿县孤立碎片格召回缺口，
    香港离岛 2 格实证）。overlap 子集单独返回：它是 libh3 的「格与县多边形相交」
    神谕，供收尾 tier-3 覆盖兜底与无漏断言使用。
    v2.1.1：overlap 通道逐 part 迭代 + 面类型过滤（镜像 DuckDB st_dump 语义）——
    make_valid 产生的 GeometryCollection（含 MultiLineString 成员）曾致
    geo_to_h3shape 整体拒收且被静默吞掉，3 个沿海县的 overlap 通道为空（54 格 diff 实锤）。
    """
    cells = set()
    overlap = set()
    try:
        cells.update(h3.geo_to_cells(geom, res))                  # 中心命中格（原逻辑）
    except Exception:
        pass
    try:
        parts = [geom] if geom.geom_type in ("Polygon", "MultiPolygon") else list(geom.geoms)
        for part in parts:
            if part.geom_type not in ("Polygon", "MultiPolygon"):
                continue                     # 线/面混合成员丢弃（fence 同款防御）
            h3s = h3.geo_to_h3shape(json.loads(shapely.to_geojson(part)))
            overlap.update(h3.polygon_to_cells_experimental(h3s, res, 'overlap'))  # overlap 召回
    except Exception as e:
        print(f"[warn] overlap 通道异常: {type(e).__name__}: {e}", flush=True)
    cells.update(overlap)
    if not cells:
        cells.update(bbox_sample_cells(geom, res, div=8))
    expanded = set()
    for cell in cells:
        expanded.update(h3.grid_disk(cell, 1))
    return expanded, overlap


def bbox_sample_cells(geom, res, div=8):
    """极小多边形无中心命中时，用 bbox 密集采样得到候选 cell。"""
    min_lng, min_lat, max_lng, max_lat = geom.bounds
    edge = EDGE_KM.get(res, EDGE_KM[8])
    lat_step = edge / 111.32 / div
    mid_lat = (min_lat + max_lat) / 2.0
    lng_step = edge / (111.32 * max(math.cos(math.radians(mid_lat)), 0.01)) / div
    cells = set()
    lat = min_lat
    while lat <= max_lat:
        lng = min_lng
        while lng <= max_lng:
            cells.add(h3.latlng_to_cell(lat, lng, res))
            lng += lng_step
        lat += lat_step
    return cells


def force_sample_cells(geom, res):
    """对零格子单元：按密集采样点落入多边形来分配 cell。

    极小单元（如澳门堂区）比一个 res 8 cell 还小，可能没有任何 cell 中心落入；
    此时用采样点命中，保证该 adcode 至少映射到覆盖它的 cell。
    v2.1.1：网格采样零命中（多边形比采样间距更细，如狭长河道/堤岛）时，
    回退顶点通道——polygon 顶点所在格必与多边形相交，保证零格单元至少 1 格。
    """
    min_lng, min_lat, max_lng, max_lat = geom.bounds
    edge = EDGE_KM.get(res, EDGE_KM[8])
    lat_step = edge / 111.32 / 20.0
    mid_lat = (min_lat + max_lat) / 2.0
    lng_step = edge / (111.32 * max(math.cos(math.radians(mid_lat)), 0.01)) / 20.0
    cells = set()
    lat = min_lat
    while lat <= max_lat:
        lng = min_lng
        while lng <= max_lng:
            if geom.contains(Point(lng, lat)):
                cells.add(h3.latlng_to_cell(lat, lng, res))
            lng += lng_step
        lat += lat_step
    if not cells:                                   # v2.1.1 顶点保底（采样零命中）
        parts = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
        for p in parts:
            for x, y in p.exterior.coords:
                cells.add(h3.latlng_to_cell(y, x, res))
    return [(c, h3.str_to_int(c)) for c in cells]


def write_json(sqlite_path, out_path, names, dim, meta):
    conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    with open(out_path, "w", encoding="utf-8") as fj:
        fj.write('{"meta":')
        json.dump(meta, fj, ensure_ascii=False, separators=(",", ":"))
        fj.write(',"admin_names":')
        json.dump(names, fj, ensure_ascii=False, separators=(",", ":"))
        fj.write(',"dim_adcode":')
        json.dump(dim, fj, ensure_ascii=False, separators=(",", ":"))
        fj.write(',"h3_cells":[')
        first = True
        for ci, ad, b in conn.execute(
            "select h3,adcode,boundary from h3_cells_res8 order by h3"
        ):
            fj.write("" if first else ",")
            fj.write(f'["{h3.int_to_str(ci)}","{ad}",{b}]')
            first = False
        fj.write("]}")
    conn.close()


def write_parquet(sqlite_path, out_path):
    """从 SQLite 顺序导出 Parquet；h3 用 int64（实测 cell < 2^63）。"""
    import pyarrow as pa
    import pyarrow.parquet as pq

    schema = pa.schema([
        ("h3", pa.int64()),
        ("adcode", pa.string()),
        ("boundary", pa.int8()),
    ])
    if os.path.exists(out_path):
        os.remove(out_path)
    conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    cur = conn.execute("select h3,adcode,boundary from h3_cells_res8 order by h3")
    with pq.ParquetWriter(out_path, schema, compression="zstd") as writer:
        while True:
            batch = cur.fetchmany(BATCH)
            if not batch:
                break
            h3_col, ad_col, b_col = zip(*batch)
            table = pa.table({
                "h3": pa.array(h3_col, type=pa.int64()),
                "adcode": pa.array(ad_col, type=pa.string()),
                "boundary": pa.array(b_col, type=pa.int8()),
            }, schema=schema)
            writer.write_table(table)
    conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--res", type=int, default=8)
    ap.add_argument("--source", default="data/districts_raw.json")
    ap.add_argument("--names", default="data/admin_names.json")
    ap.add_argument("--out-sqlite", default="data/h3_cells_res8.sqlite")
    ap.add_argument("--out-json", default="data/h3_cells_res8.json")
    ap.add_argument("--dim", default="data/dim_adcode.json")
    ap.add_argument("--out-parquet", default="data/h3_cells_res8.parquet")
    ap.add_argument("--sample", default=None, help="试点用 FeatureCollection 路径")
    args = ap.parse_args()

    t0 = time.time()
    with open(args.names, encoding="utf-8") as f:
        names = json.load(f)
    print(f"names: {len(names)}", flush=True)
    with open(args.dim, encoding="utf-8") as f:
        dim = json.load(f)
    print(f"dim_adcode: {len(dim)}", flush=True)

    for path in (args.out_sqlite, args.out_json):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.exists(args.out_sqlite):
        os.remove(args.out_sqlite)

    conn = sqlite3.connect(args.out_sqlite)
    conn.executescript(
        """
        CREATE TABLE admin_names (adcode TEXT PRIMARY KEY, province TEXT, city TEXT, district TEXT);
        CREATE TABLE h3_cells_res8 (h3 INTEGER PRIMARY KEY, adcode TEXT NOT NULL, boundary INTEGER NOT NULL);
        CREATE TABLE dataset_meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE dim_adcode (
          adcode TEXT PRIMARY KEY, name TEXT NOT NULL, level INTEGER NOT NULL,
          parent_adcode TEXT, province_code TEXT, city_code TEXT, full_name TEXT,
          data_version TEXT, valid_from TEXT, valid_to TEXT
        );
        CREATE INDEX idx_dim_adcode_parent ON dim_adcode(parent_adcode);
        CREATE INDEX idx_dim_adcode_province ON dim_adcode(province_code);
        """
    )
    conn.executemany(
        "INSERT INTO admin_names VALUES (?,?,?,?)",
        [(ad, v["p"], v["c"], v["d"]) for ad, v in names.items()],
    )
    conn.executemany(
        "INSERT INTO dim_adcode VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (
                ad, r["name"], r["level"], r["parent"], r["province_code"],
                r["city_code"], r["full_name"], r["data_version"],
                r["valid_from"], r["valid_to"],
            )
            for ad, r in dim.items()
        ],
    )
    conn.commit()

    # 极小单元先处理，避免被相邻大单元的边界投票抢占格子。
    units = []
    geom_json_by_ad = {}
    for adcode, _name, geometry in iter_units(args.sample, args.source):
        g = shape(geometry)
        if not g.is_valid:
            g = make_valid(g)
        units.append((g.area, adcode, g))
        geom_json_by_ad[adcode] = geometry
    units.sort(key=lambda x: x[0])
    geom_by_ad = {ad: g for _a, ad, g in units}

    per_ad = {}
    pending_cells = set()
    exists_cur = conn.cursor()
    buf_sql = []
    force_buf_sql = []
    tracked_cells = []   # np.int64：覆盖追踪格（overlap ∪ vote≥1），tier-3 与无漏断言用
    tracked_units = []   # np.int32：对应提案单元 idx（与 tracked_cells 成对等长）

    def flush():
        if buf_sql:
            conn.executemany("INSERT OR IGNORE INTO h3_cells_res8 VALUES (?,?,?)", buf_sql)
            buf_sql.clear()
        if force_buf_sql:
            conn.executemany("INSERT OR REPLACE INTO h3_cells_res8 VALUES (?,?,?)", force_buf_sql)
            force_buf_sql.clear()
        pending_cells.clear()

    def taken(ci):
        if ci in pending_cells:
            return True
        exists_cur.execute("select 1 from h3_cells_res8 where h3=?", (ci,))
        return exists_cur.fetchone() is not None

    def assign(adcode, cell, ci, boundary, force=False):
        pending_cells.add(ci)
        per_ad[adcode] = per_ad.get(adcode, 0) + 1
        (force_buf_sql if force else buf_sql).append((ci, adcode, boundary))
        if len(buf_sql) + len(force_buf_sql) >= BATCH:
            flush()

    n_units = len(units)
    for idx, (_area, adcode, geom) in enumerate(units):
        shapely.prepare(geom)
        candidates, overlap = candidate_cells(geom_json_by_ad[adcode], geom, args.res)

        # 阶段 1：格心判定
        pending = []
        xs, ys = [], []
        for cell in candidates:
            ci = h3.str_to_int(cell)
            if taken(ci):
                continue
            lat, lng = h3.cell_to_latlng(cell)
            pending.append((cell, ci, lat, lng))
            xs.append(lng)
            ys.append(lat)
        if pending:
            hit = shapely.contains_xy(
                geom, np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
            )
            for (cell, ci, _lat, _lng), ok in zip(pending, hit):
                if ok:
                    assign(adcode, cell, ci, 0)

        # 阶段 2：边界带多数票
        pending2 = []
        xs, ys, starts = [], [], []
        for cell, ci, lat, lng in pending:
            if taken(ci):
                continue
            starts.append(len(xs))
            pending2.append((cell, ci))
            xs.append(lng)
            ys.append(lat)
            for vlat, vlng in h3.cell_to_boundary(cell):
                xs.append(vlng)
                ys.append(vlat)
        if pending2:
            votes_flat = shapely.contains_xy(
                geom, np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
            ).astype(np.uint8)
            votes = np.add.reduceat(votes_flat, np.asarray(starts, dtype=int))
            for (cell, ci), v in zip(pending2, votes):
                if v >= 4 and not taken(ci):
                    assign(adcode, cell, ci, 1)

        # v2.1.1 覆盖追踪：本单元 overlap 格 ∪ 票数≥1 的候选格（认领与否收尾统一裁决，
        # 供 tier-3 兜底与无漏断言；libh3 overlap 神谕 + 采样通道双网）
        track = {h3.str_to_int(c) for c in overlap}
        if pending2:
            track.update(ci for (_c, ci), v in zip(pending2, votes) if v >= 1)
        if track:
            tracked_cells.append(np.fromiter(track, dtype=np.int64, count=len(track)))
            tracked_units.append(np.full(len(track), idx, dtype=np.int32))

        if (idx + 1) % 300 == 0:
            cell_count = conn.execute("select count(*) from h3_cells_res8").fetchone()[0]
            print(f"[{idx+1}] cells={cell_count} ({time.time()-t0:.0f}s)", flush=True)

    # ===== v2.1.1 tier-3 覆盖兜底：未认领的追踪格 → 真实相交过滤 + 最大相交面积裁决 =====
    # 关闭「点在县内却 miss」的最后一类洞：投票平票（彰武 3-3）与边缘 1-3 票碎片格
    # （海岸探针实测 6 县 1,178 格）。裁决规则 = US Census 式最大相交面积；
    # boundary=1（center 不在任何县内，兜底语义成立）。追踪 = overlap 神谕 ∪ vote≥1。
    flush()
    t3_assigned = []
    n_confirmed_uncovered = 0
    if tracked_cells:
        cells_all = np.concatenate(tracked_cells)
        units_all = np.concatenate(tracked_units)
        claimed = np.fromiter((r[0] for r in conn.execute("select h3 from h3_cells_res8")),
                              dtype=np.int64)
        claimed.sort()
        pos = np.minimum(np.searchsorted(claimed, cells_all), claimed.size - 1)
        unc_mask = claimed[pos] != cells_all
        unc_cells = cells_all[unc_mask]
        unc_units = units_all[unc_mask]
        order = np.argsort(unc_cells, kind="stable")
        unc_cells, unc_units = unc_cells[order], unc_units[order]
        uniq, starts = np.unique(unc_cells, return_index=True)
        bounds = np.append(starts, unc_cells.size)
        for k in range(uniq.size):
            ci = int(uniq[k])
            cell = h3.int_to_str(ci)
            idxs = unc_units[bounds[k]:bounds[k + 1]]
            geoms_k = np.array([geom_by_ad[units[i][1]] for i in idxs], dtype=object)
            cell_poly = Polygon([(vlng, vlat) for vlat, vlng in h3.cell_to_boundary(cell)])
            hit = shapely.intersects(geoms_k, cell_poly)
            if not hit.any():
                n_confirmed_uncovered += 1     # 无提案县相交：海域/非覆盖边角，正确不认领
                continue
            hit_pos = np.nonzero(hit)[0]
            areas = shapely.area(shapely.intersection(geoms_k[hit], cell_poly))
            winner_pos = int(hit_pos[int(np.argmax(areas))])
            assign(units[int(idxs[winner_pos])][1], cell, ci, 1)
            t3_assigned.append(ci)
        flush()
        print(f"[tier-3] 追踪对 {cells_all.size} | 未认领 {unc_cells.size} 格 | "
              f"兜底认领 {len(t3_assigned)} | 证实不覆盖 {n_confirmed_uncovered}（海域/边角）",
              flush=True)

    # 零格子单元：用密集采样强制覆盖（极小飞地 / 堂区）
    missing = [ad for ad in names if ad not in per_ad]
    if missing:
        print(f"force-assign {len(missing)} units: {missing}", flush=True)
    for ad in missing:
        g = geom_by_ad.get(ad)
        if g is None:
            continue
        shapely.prepare(g)
        for cell, ci in force_sample_cells(g, args.res):
            assign(ad, cell, ci, 1, force=True)

    flush()
    # v2.1.1 覆盖无漏断言：tier-3 兜底认领格必须全部落表（force REPLACE 不会删格）
    if t3_assigned:
        claimed = np.fromiter((r[0] for r in conn.execute("select h3 from h3_cells_res8")),
                              dtype=np.int64)
        claimed.sort()
        t3_arr = np.asarray(t3_assigned, dtype=np.int64)
        pos = np.minimum(np.searchsorted(claimed, t3_arr), claimed.size - 1)
        bad = int(np.count_nonzero(claimed[pos] != t3_arr))
        assert bad == 0, f"覆盖无漏断言失败：{bad} 个兜底格未落表"
        print(f"[无漏断言] 兜底认领 {t3_arr.size} 格全部落表 ✓", flush=True)
    n_cells = conn.execute("select count(*) from h3_cells_res8").fetchone()[0]
    boundary_cells = conn.execute(
        "select count(*) from h3_cells_res8 where boundary=1"
    ).fetchone()[0]
    conn.executemany(
        "INSERT INTO dataset_meta VALUES (?,?)",
        [
            ("cells", str(n_cells)),
            ("boundary_cells", str(boundary_cells)),
            ("units", str(n_units)),
            ("force_assigned_units", str(len(missing))),
            ("dim_rows", str(len(dim))),
            ("tier3_cells", str(len(t3_assigned))),
        ],
    )
    conn.execute("CREATE INDEX idx_res8_adcode ON h3_cells_res8(adcode)")
    conn.commit()
    conn.execute("ANALYZE")
    conn.close()

    # 释放建库阶段的大对象，给后续 Parquet 导出留出内存
    per_ad.clear()
    pending_cells.clear()
    units.clear()
    geom_by_ad.clear()

    meta = {
        "crs": "GCJ-02",
        "resolution": str(args.res),
        "h3_version": h3.__version__,
        "shapely_version": shapely.__version__,
        "numpy_version": np.__version__,
        "source": "DataV areas_v3 / GCJ-02",
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "algorithm": "center + 6 vertices majority >=4; boundary=1",
    }
    write_json(args.out_sqlite, args.out_json, names, dim, meta)
    write_parquet(args.out_sqlite, args.out_parquet)

    print(
        f"done: units={n_units} cells={n_cells} boundary={boundary_cells} "
        f"force={len(missing)} elapsed={time.time()-t0:.0f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
