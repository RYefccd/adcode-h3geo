#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.12"
# dependencies = ["h3==4.5.1", "shapely==2.2.0", "pyarrow==26.0.1"]
# ///
"""校验 H3→adcode 产物：计数、JSON/SQLite 一致、几何抽样。

v2-aware（2026-12-14）：SQLite 存在多精度主表 `h3_adcode`（res8+res9 全量）时按其
全量行计数——行集与 v2 产物 JSON/Parquet 对齐（否则 res8 视图计数会与全精度
JSON/Parquet 永久 False）。v1 产物无该表，自动回落 res8 视图，行为不变。
"""
import argparse
import json
import random
import re
import sqlite3
import sys

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import h3
import shapely
from shapely.geometry import Point, shape
from shapely.validation import make_valid

PAT = re.compile(rb'\["([0-9a-f]{15})","(\d{6})",([01])\]')


def load_geoms(sample_path, source_path):
    geoms = {}
    path = sample_path or source_path
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if sample_path:
        iterable = data["features"]
        get = lambda x: (str(x["properties"]["adcode"]), x["geometry"])
    else:
        iterable = data
        get = lambda x: (str(x["adcode"]), x["geometry"])
    for item in iterable:
        ad, geom_json = get(item)
        g = shape(geom_json)
        if not g.is_valid:
            g = make_valid(g)
        shapely.prepare(g)
        geoms[ad] = g
    return geoms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", default="data/h3_cells_res8.sqlite")
    ap.add_argument("--json", default="data/h3_cells_res8.json")
    ap.add_argument("--parquet", default="data/h3_cells_res8.parquet")
    ap.add_argument("--source", default="data/districts_raw.json")
    ap.add_argument("--sample", default=None)
    args = ap.parse_args()

    conn = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    q = lambda s: conn.execute(s).fetchone()[0]
    print("quick_check:", conn.execute("pragma quick_check").fetchone()[0])
    table = "h3_cells_res8"
    if conn.execute(
        "select count(*) from sqlite_master where type='table' and name='h3_adcode'"
    ).fetchone()[0]:
        table = "h3_adcode"   # v2 多精度主表：全量行（res8+res9），行集与 JSON/Parquet 对齐
    cells = q(f"select count(*) from {table}")
    names = q("select count(*) from admin_names")
    distinct = q(f"select count(distinct adcode) from {table}")
    boundary = q(f"select count(*) from {table} where boundary=1")
    orphan = q(
        f"select count(*) from {table} c left join admin_names n on c.adcode=n.adcode where n.adcode is null"
    )
    missing = q(
        f"select count(*) from admin_names n left join {table} g on n.adcode=g.adcode where g.adcode is null"
    )
    print(f"sqlite(table={table}): cells={cells} names={names} distinct_adcodes={distinct} boundary={boundary} orphan={orphan} missing={missing}")
    if missing:
        examples = conn.execute(
            f"select n.adcode from admin_names n left join {table} g on n.adcode=g.adcode where g.adcode is null limit 10"
        ).fetchall()
        print("missing adcodes:", [r[0] for r in examples])

    n_json = n_json_b = 0
    tail = b""
    with open(args.json, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            buf = tail + chunk
            ms = list(PAT.finditer(buf))
            tail = buf[ms[-1].end():] if ms else buf[-30:]
            for m in ms:
                n_json += 1
                n_json_b += int(m.group(3))
    print(f"json: cells={n_json} boundary={n_json_b}")
    print("json/sqlite match:", n_json == cells and n_json_b == boundary)

    with open(args.json, "rb") as f:
        json_head = f.read(4 * 1024 * 1024)
    print("json dim_adcode key:", b'"dim_adcode":' in json_head)

    dim_rows = q("select count(*) from dim_adcode")
    dim_orphan = q(
        "select count(*) from h3_cells_res8 c left join dim_adcode d "
        "on c.adcode=d.adcode where d.adcode is null"
    )
    dim_bad_parent = q(
        "select count(*) from dim_adcode d where d.parent_adcode is not null "
        "and d.parent_adcode not in (select adcode from dim_adcode)"
    )
    print(
        f"dim_adcode: rows={dim_rows} orphan={dim_orphan} "
        f"bad_parent={dim_bad_parent}"
    )

    pf = pq.ParquetFile(args.parquet)
    parquet_rows = pf.metadata.num_rows
    boundary_col = pq.read_table(args.parquet, columns=["boundary"])["boundary"]
    parquet_boundary = pc.sum(boundary_col).as_py()
    print(f"parquet: rows={parquet_rows} boundary={parquet_boundary}")
    print(
        "parquet/sqlite match:",
        parquet_rows == cells and parquet_boundary == boundary,
    )

    geoms = load_geoms(args.sample, args.source)
    random.seed(42)
    for flag, want in ((0, 500), (1, 200)):
        cnt = conn.execute(f"select count(*) from {table} where boundary=?", (flag,)).fetchone()[0]
        if cnt == 0:
            continue
        n = min(want, cnt)
        off = random.randrange(cnt - n + 1)
        rows = conn.execute(
            f"select h3,adcode from {table} where boundary=? limit ? offset ?",
            (flag, n, off),
        ).fetchall()
        ok = missing = out = 0
        for ci, ad in rows:
            g = geoms.get(ad)
            if g is None:
                missing += 1
                continue
            lat, lng = h3.cell_to_latlng(h3.int_to_str(ci))
            inside = g.contains(Point(lng, lat))
            if inside == (flag == 0):
                ok += 1
            else:
                out += 1
        print(f"boundary={flag}: sampled={len(rows)} ok={ok} out={out} no_geom={missing}")


if __name__ == "__main__":
    main()
