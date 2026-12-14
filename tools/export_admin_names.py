#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 adcode-geohash 的 sqlite 导出 admin_names.json（只读源库）。"""
import argparse
import json
import os
import sqlite3
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True, help="源 sqlite 路径")
    ap.add_argument("--out", required=True, help="输出 admin_names.json 路径")
    args = ap.parse_args()

    conn = sqlite3.connect(args.source)
    rows = conn.execute(
        "select adcode, province, city, district from admin_names order by adcode"
    ).fetchall()
    conn.close()

    names = {
        ad: {"p": p, "c": c, "d": d}
        for ad, p, c, d in rows
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(names, f, ensure_ascii=False, separators=(",", ":"))
    print(f"exported {len(names)} admin names -> {args.out}")


if __name__ == "__main__":
    main()
