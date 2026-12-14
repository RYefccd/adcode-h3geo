#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.12"
# dependencies = ["h3==4.5.1", "pyarrow==26.0.1"]
# ///
"""build_v2.py — 主表多精度化重组：构建产物 SQLite → v2 数据集 h3_adcode。

输入：data/h3_cells_res8.sqlite（build_h3.py + enrich_boundary.sql 产物：
      h3_cells_res8 主表 + h3_cells_res9_boundary 精化表 + claims）
输出：data/h3_adcode_v2.sqlite + .parquet + .json

v2 主表 h3_adcode（决策引擎大库的映射表，载荷入名）：
  h3 INTEGER PRIMARY KEY   -- res8/res9 混存（H3 ID 自含分辨率位段，值域不相交）
  res INTEGER              -- 8（全量覆盖）/ 9（边界精化层）
  adcode TEXT / boundary INTEGER
  parent_h3 / parent_adcode -- 仅 res9 行：所属 res8 格与其被精化的原声明

兼容视图三件套（v1 消费者与 verify_h3.py 零改动）：
  h3_cells_res8            = res8 切片
  h3_cells_res9_boundary   = res9 切片（含 parent 列）
  v_h3_cells               = 全量表别名

数据完全来自上游已验证产物，零重新推导。
断言期望值派生自源库实况（v2.1 起）——重组断言的本意是「零丢失」，不钉死历史快照。
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

SRC = "data/h3_cells_res8.sqlite"
DST = "data/h3_adcode_v2.sqlite"
OUT_PARQUET = "data/h3_adcode_v2.parquet"
OUT_JSON = "data/h3_adcode_v2.json"
BATCH = 200_000


def build_sqlite():
    if os.path.exists(DST):
        os.remove(DST)
    conn = sqlite3.connect(DST)
    conn.execute("ATTACH DATABASE ? AS src", (SRC,))

    # 主表：res8 全量 + res9 精化（纯 SQLite C 侧跨库 INSERT SELECT，无 Python 逐行）
    conn.executescript(
        """
        CREATE TABLE h3_adcode (
          h3 INTEGER PRIMARY KEY,
          res INTEGER NOT NULL,
          adcode TEXT NOT NULL,
          boundary INTEGER NOT NULL,
          parent_h3 INTEGER,
          parent_adcode TEXT
        );
        INSERT INTO h3_adcode
          SELECT h3, 8, adcode, boundary, NULL, NULL FROM src.h3_cells_res8;
        INSERT INTO h3_adcode
          SELECT h3, 9, adcode, boundary, parent_h3, parent_adcode FROM src.h3_cells_res9_boundary;

        CREATE TABLE admin_names AS SELECT * FROM src.admin_names;
        CREATE TABLE dim_adcode AS SELECT * FROM src.dim_adcode;
        CREATE TABLE h3_boundary_claims AS SELECT * FROM src.h3_boundary_claims;
        CREATE TABLE dataset_meta (key TEXT PRIMARY KEY, value TEXT);

        -- 兼容视图三件套（v1 消费者与 verify_h3.py 零改动）
        CREATE VIEW h3_cells_res8 AS
          SELECT h3, adcode, boundary FROM h3_adcode WHERE res = 8;
        CREATE VIEW h3_cells_res9_boundary AS
          SELECT h3, adcode, parent_h3, parent_adcode, boundary FROM h3_adcode WHERE res = 9;
        CREATE VIEW v_h3_cells AS
          SELECT h3, res, adcode, boundary FROM h3_adcode;

        CREATE INDEX idx_h3_adcode_adcode ON h3_adcode(adcode);
        CREATE INDEX idx_h3_adcode_res ON h3_adcode(res);
        CREATE INDEX idx_h3_adcode_parent ON h3_adcode(parent_h3);
        """
    )

    # 校验（v2.1 起）：期望值派生自源库实况——重组断言的本意是「源 → 目标零丢失」
    src_res8 = conn.execute("SELECT count(*) FROM src.h3_cells_res8").fetchone()[0]
    src_res9 = conn.execute("SELECT count(*) FROM src.h3_cells_res9_boundary").fetchone()[0]
    checks = {
        "total_rows": src_res8 + src_res9,
        "res8_rows": src_res8,
        "res9_rows": src_res9,
    }
    got = {
        "total_rows": conn.execute("SELECT count(*) FROM h3_adcode").fetchone()[0],
        "res8_rows": conn.execute("SELECT count(*) FROM h3_adcode WHERE res=8").fetchone()[0],
        "res9_rows": conn.execute("SELECT count(*) FROM h3_adcode WHERE res=9").fetchone()[0],
    }
    for k, expect in checks.items():
        assert got[k] == expect, f"{k}: {got[k]} != {expect}"

    # 精化完整性：每个 boundary=1 的 res8 行恰有 7 个 res9 子行（本库无五边形格）
    bad = conn.execute(
        """
        SELECT count(*) FROM h3_adcode p WHERE p.res = 8 AND p.boundary = 1
          AND (SELECT count(*) FROM h3_adcode c
               WHERE c.res = 9 AND c.parent_h3 = p.h3) <> 7
        """
    ).fetchone()[0]
    assert bad == 0, f"精化完整性破坏: {bad} 个边界格子行数 != 7"

    # 覆盖不变量：res9 行的 parent 必是 boundary=1 的 res8 行
    bad2 = conn.execute(
        """
        SELECT count(*) FROM h3_adcode c WHERE c.res = 9
          AND NOT EXISTS (SELECT 1 FROM h3_adcode p
                          WHERE p.h3 = c.parent_h3 AND p.res = 8 AND p.boundary = 1)
        """
    ).fetchone()[0]
    assert bad2 == 0, f"父链破坏: {bad2} 个 res9 行的 parent 不是 boundary=1 res8 行"

    src_meta = dict(conn.execute("SELECT key, value FROM src.dataset_meta").fetchall())
    boundary_res8 = conn.execute(
        "SELECT count(*) FROM h3_adcode WHERE res=8 AND boundary=1"
    ).fetchone()[0]
    src_claims = conn.execute("SELECT count(*) FROM src.h3_boundary_claims").fetchone()[0]
    # 源库自证：build_h3.py 自报 meta 与落表行数互证
    assert int(src_meta["cells"]) == src_res8, "src meta.cells 与 h3_cells_res8 行数不符"
    assert int(src_meta["boundary_cells"]) == boundary_res8, (
        "src meta.boundary_cells 与 res8 boundary=1 行数不符"
    )
    conn.executemany(
        "INSERT OR REPLACE INTO dataset_meta VALUES (?,?)",
        [
            ("version", "2.2.0"),
            ("schema", "multiprecision (h3_adcode: res8 全量 + boundary=1 res9 精化)"),
            ("cells", str(src_res8)),          # legacy 键：res8 行数
            ("boundary_cells", str(boundary_res8)),  # legacy 键：res8 boundary=1 行数
            ("units", src_meta["units"]),
            ("force_assigned_units", src_meta["force_assigned_units"]),
            ("dim_rows", src_meta["dim_rows"]),
            ("total_rows", str(src_res8 + src_res9)),
            ("res9_rows", str(src_res9)),
            ("boundary_claim_rows", str(src_claims)),
            ("tier3_cells", src_meta.get("tier3_cells", "0")),
            ("built_at", datetime.now(timezone.utc).strftime("%Y-%m-%d")),
            ("algorithm", "multi-precision: res8 全量 + boundary=1 res9 精化"
             "（点查 res 大者优先）；候选召回完备化 center∪overlap∪ring1；"
             "tier-3 覆盖兜底（未认领∧相交 → 最大相交面积裁决）+ 覆盖无漏断言"),
        ],
    )
    conn.execute("ANALYZE")
    conn.commit()
    print(
        f"sqlite done: total={got['total_rows']} res8={got['res8_rows']} "
        f"res9={got['res9_rows']} boundary={got and ''}"
        f"{conn.execute('SELECT count(*) FROM h3_adcode WHERE boundary=1').fetchone()[0]}",
        flush=True,
    )
    conn.close()


def build_parquet():
    import pyarrow as pa
    import pyarrow.parquet as pq

    schema = pa.schema([
        ("h3", pa.int64()),
        ("res", pa.int8()),
        ("adcode", pa.string()),
        ("boundary", pa.int8()),
        ("parent_h3", pa.int64()),
        ("parent_adcode", pa.string()),
    ])
    if os.path.exists(OUT_PARQUET):
        os.remove(OUT_PARQUET)
    conn = sqlite3.connect(f"file:{DST}?mode=ro", uri=True)
    cur = conn.execute(
        "SELECT h3,res,adcode,boundary,parent_h3,parent_adcode FROM h3_adcode ORDER BY h3"
    )
    with pq.ParquetWriter(OUT_PARQUET, schema, compression="zstd") as writer:
        while True:
            batch = cur.fetchmany(BATCH)
            if not batch:
                break
            h3c, res, ad, b, ph, pad = zip(*batch)
            writer.write_table(pa.table({
                "h3": pa.array(h3c, type=pa.int64()),
                "res": pa.array(res, type=pa.int8()),
                "adcode": pa.array(ad, type=pa.string()),
                "boundary": pa.array(b, type=pa.int8()),
                "parent_h3": pa.array(ph, type=pa.int64()),
                "parent_adcode": pa.array(pad, type=pa.string()),
            }, schema=schema))
    conn.close()
    print(f"parquet done: {OUT_PARQUET} {os.path.getsize(OUT_PARQUET)/1e6:.0f} MB", flush=True)


def build_json(names_path, dim_path):
    """交换格式：[[hex_cell, adcode, boundary], ...]（res 由 hex 前缀自含：88=res8, 89=res9）"""
    if os.path.exists(OUT_JSON):
        os.remove(OUT_JSON)
    conn = sqlite3.connect(f"file:{DST}?mode=ro", uri=True)
    import h3 as _h3  # 仅用于 hex 转换（与构建同版本）

    with open(OUT_JSON, "w", encoding="utf-8") as fj:
        fj.write('{"meta":')
        meta = dict(conn.execute("SELECT key,value FROM dataset_meta"))
        json.dump(meta, fj, ensure_ascii=False, separators=(",", ":"))
        fj.write(',"admin_names":')
        with open(names_path, encoding="utf-8") as f:
            fj.write(f.read())
        fj.write(',"dim_adcode":')
        with open(dim_path, encoding="utf-8") as f:
            fj.write(f.read())
        fj.write(',"h3_cells":[')
        first = True
        cur = conn.execute("SELECT h3,adcode,boundary FROM h3_adcode ORDER BY h3")
        while True:
            batch = cur.fetchmany(BATCH)
            if not batch:
                break
            parts = []
            for ci, ad, b in batch:
                parts.append(
                    "" if first else ",",
                )
                parts.append(f'["{_h3.int_to_str(ci)}","{ad}",{b}]')
                first = False
            fj.write("".join(parts))
        fj.write("]}")
    conn.close()
    print(f"json done: {OUT_JSON} {os.path.getsize(OUT_JSON)/1e6:.0f} MB", flush=True)


def main():
    t0 = time.time()
    build_sqlite()
    build_parquet()
    build_json("data/admin_names.json", "data/dim_adcode.json")
    print(f"ALL DONE elapsed={time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
