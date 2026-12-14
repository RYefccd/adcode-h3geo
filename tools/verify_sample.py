#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.10"
# dependencies = ["h3==4.5.1"]
# ///
"""verify_sample.py — 用高德公开 regeo 对拍 H3 res 8 → adcode。

Key 来源：--key 参数 > AMAP_KEY 环境变量。Key 不写入仓库。
样本取自 data/h3_cells_res8.sqlite 的 boundary=0 格，固定随机种子便于复现。
"""
import argparse
import json
import os
import random
import sqlite3
import sys
import urllib.parse
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import h3

REGEO_URL = "https://restapi.amap.com/v3/geocode/regeo"

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
DATA = os.path.join(ROOT, "data")


def regeo(lat, lng, key, timeout=10):
    """调用高德公开逆地理 API，返回完整响应。"""
    params = {
        "key": key,
        "location": f"{lng:.6f},{lat:.6f}",   # 经度在前，官方文档要求
        "extensions": "base",
        "output": "JSON",
    }
    url = REGEO_URL + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=timeout) as response:
        data = json.load(response)
    if data.get("status") != "1":
        raise RuntimeError(f"status={data.get('status')} info={data.get('info')} infocode={data.get('infocode')}")
    return data


def sample_rows(conn, limit=10, seed=42):
    cnt = conn.execute("select count(*) from h3_cells_res8 where boundary=0").fetchone()[0]
    rng = random.Random(seed)
    offsets = rng.sample(range(cnt), min(limit, cnt))
    rows = []
    for off in offsets:
        rows.append(conn.execute(
            "select h3,adcode,boundary from h3_cells_res8 where boundary=0 limit 1 offset ?",
            (off,),
        ).fetchone())
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", default=os.environ.get("AMAP_KEY"), help="高德 Web 服务 Key；缺省读 AMAP_KEY")
    ap.add_argument("--db", default=os.path.join(DATA, "h3_cells_res8.sqlite"))
    ap.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()

    if not args.key:
        sys.exit("缺少高德 Key：设置环境变量 AMAP_KEY，或传 --key <key>")

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    rows = sample_rows(conn, args.limit)

    n_ok = n_diff = n_miss = 0
    for ci, adcode, boundary in rows:
        cell = h3.int_to_str(ci)
        lat, lng = h3.cell_to_latlng(cell)   # GCJ-02 数值空间，与本库同系
        try:
            d = regeo(lat, lng, args.key)
            got = d["regeocode"]["addressComponent"].get("adcode", "")
            formatted = d["regeocode"].get("formatted_address", "")
        except Exception as e:
            print(f"[MISS] {cell}: {e}")
            n_miss += 1
            continue
        ok = got == adcode
        n_ok += ok
        n_diff += not ok
        print(f"[{'OK ' if ok else 'DIFF'}] {cell} 库={adcode} 高德={got or '(空)'} {formatted[:30]}")

    print(f"\n对拍结果: 一致 {n_ok} / 不一致 {n_diff} / 失败 {n_miss}")
    print("Endpoint: 高德公开 regeo（GCJ-02，同系对拍）")


if __name__ == "__main__":
    main()
