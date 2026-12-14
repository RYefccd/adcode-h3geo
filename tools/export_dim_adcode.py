#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 districts_raw.json + admin_names.json 生成 dim_adcode.json。

districts_raw.json 提供县级单元的 parent；admin_names.json 提供省/市/区名称。
直辖市、省直辖县、港澳的 city 字段等于省名，不生成地级行。
"""
import argparse
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--names", default="data/admin_names.json")
    ap.add_argument("--districts", default="data/districts_raw.json")
    ap.add_argument("--out", default="data/dim_adcode.json")
    args = ap.parse_args()

    with open(args.names, encoding="utf-8") as f:
        names = json.load(f)
    with open(args.districts, encoding="utf-8") as f:
        districts = json.load(f)

    parent_by_ad = {str(d["adcode"]): str(d["parent"]) for d in districts}

    provinces = {}
    cities = {}
    for ad, v in names.items():
        prov = f"{ad[:2]}0000"
        provinces[prov] = v["p"]
        if v["c"] and v["c"] != v["p"]:
            cities[f"{ad[:4]}00"] = (prov, v["c"])

    def make_row(name, level, parent, province_code, city_code, full_name):
        return {
            "name": name,
            "level": level,
            "parent": parent,
            "province_code": province_code,
            "city_code": city_code,
            "full_name": full_name,
            "data_version": "",
            "valid_from": "",
            "valid_to": "",
        }

    rows = {}
    for prov, name in provinces.items():
        rows[prov] = make_row(name, 1, None, prov, None, name)

    for city, (prov, name) in cities.items():
        rows[city] = make_row(
            name, 2, prov, prov, city, f"{provinces[prov]}/{name}"
        )

    for ad, v in names.items():
        prov = f"{ad[:2]}0000"
        parent = parent_by_ad.get(ad, "")
        if len(parent) != 6:
            parent = prov
        city = parent if parent != prov and not parent.endswith("0000") else None
        full_name = (
            f"{v['p']}/{v['c']}/{v['d']}" if city else f"{v['p']}/{v['d']}"
        )
        rows[ad] = make_row(v["d"], 3, parent, prov, city, full_name)

    out = {ad: rows[ad] for ad in sorted(rows)}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))

    n_prov = sum(1 for r in out.values() if r["level"] == 1)
    n_city = sum(1 for r in out.values() if r["level"] == 2)
    n_county = sum(1 for r in out.values() if r["level"] == 3)
    bad_parent = [
        ad for ad, r in out.items() if r["parent"] and r["parent"] not in out
    ]
    print(
        f"exported dim_adcode: total={len(out)} province={n_prov} "
        f"city={n_city} county={n_county} bad_parent={len(bad_parent)} -> {args.out}"
    )
    if bad_parent:
        print("bad parent samples:", bad_parent[:10])


if __name__ == "__main__":
    main()
