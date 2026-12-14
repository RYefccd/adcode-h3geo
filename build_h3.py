#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.12"
# dependencies = ["h3==4.5.1", "shapely==2.2.0", "numpy==2.5.5", "pyarrow==26.0.1"]
# ///
"""build_h3.py — 构建 H3 res 8 → 区县 adcode 映射（GCJ-02 数值直喂）。

输入：data/districts_raw.json（县级 GeoJSON geometry，GCJ-02）
输出：data/h3_cells_res8.sqlite + data/h3_cells_res8.json

算法（以格定县）：
  1) h3.geo_to_cells(geometry, res) 取格心命中 cell；grid_disk(1) 扩边界候选；
     若多边形太小无中心命中，用 bbox 采样补候选。
  2) 阶段 1：格心 contains_xy 命中 → 归属，boundary=0。
  3) 阶段 2：未命中格用格心 + 6 顶点多数票（>=4）→ 归属，boundary=1。
  4) 零格子单元用密集 bbox 采样强制覆盖归属。
  5) h3 以 INTEGER 主键存 SQLite；JSON 用 15 位 hex 字符串避免 JS 精度丢失。
  6) dim_adcode 层级维表写入 SQLite/JSON；另导出 Parquet（h3 为 int64）。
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
from shapely.geometry import Point, shape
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
    """召回完备化（v2.1）：center 格 ∪ overlap 格 ∪ 各自 ring1。

    修复多岛屿县的孤立碎片格召回缺口（DuckDB 分支对比实证 2 格，香港离岛：
    碎片格 ≥4/7 采样点在县内，但不在任何中心格邻域 → 点在县内会 miss；
    overlap 通道直接命中这 2 格）。彰武争议格经两侧全精度重放证伪：
    7 点投票 3/7 <4，缺席是投票规则的正确结果，非召回缺口。
    overlap 格本身不在旧候选集时，其 ring1 邻居经 expanded 循环自动补入。
    """
    cells = set()
    try:
        cells.update(h3.geo_to_cells(geom, res))                  # 中心命中格（原逻辑）
    except Exception:
        pass
    try:
        h3s = h3.geo_to_h3shape(json.loads(shapely.to_geojson(geom)))
        cells.update(h3.polygon_to_cells_experimental(h3s, res, 'overlap'))   # overlap 召回
    except Exception:
        pass
    if not cells:
        cells.update(bbox_sample_cells(geom, res, div=8))
    expanded = set()
    for cell in cells:
        expanded.update(h3.grid_disk(cell, 1))
    return expanded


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
        candidates = candidate_cells(geom_json_by_ad[adcode], geom, args.res)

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

        if (idx + 1) % 300 == 0:
            cell_count = conn.execute("select count(*) from h3_cells_res8").fetchone()[0]
            print(f"[{idx+1}] cells={cell_count} ({time.time()-t0:.0f}s)", flush=True)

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
