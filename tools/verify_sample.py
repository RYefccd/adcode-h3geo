#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.10"
# dependencies = ["h3==4.5.1"]
# ///
"""verify_sample.py — 多供应商对拍 H3 res 8 → adcode。

供应商（--provider）：
  selfcheck   免 Key 免外部：纯 Python 射线法对拍 data/districts_raw.json 源多边形
              （与构建侧 shapely 完全独立的实现，验证「独立算法同结论」；默认）
  tencent     腾讯位置服务 WebService（免费 Key 注册即得；GCJ-02 同系；返回 adcode）
  nominatim   OSM Nominatim（真免费无 Key；WGS84 需 GCJ→WGS 转换；中国县级覆盖不齐，
              覆盖缺口单独计数，不与 DIFF 混淆）
  amap        高德 regeo（原路径，需 AMAP_KEY）

Key 来源：--key 参数 > TENCENT_KEY / AMAP_KEY 环境变量（按 provider 选择）。
样本取自 data/h3_cells_res8.sqlite，固定随机种子便于复现；默认只抽 boundary=0，
--include-boundary1 时两类分开统计（边界格与外部服务允许少量分歧）。
"""
import argparse
import json
import math
import os
import random
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import h3

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
DATA = os.path.join(ROOT, "data")

UA = "adcode-h3geo-verify/1.0 (learning project)"


# ---------------------------------------------------------------------------
# GCJ-02 → WGS-84（nominatim 等 OSM 系供应商需要；标准公开算法，误差 ~1m 级）
# ---------------------------------------------------------------------------
_PI = math.pi
_A = 6378245.0
_EE = 0.00669342162296594323


def _tlat(x, y):
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * abs(x)
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * _PI) + 40.0 * math.sin(y / 3.0 * _PI)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * _PI) + 320.0 * math.sin(y * _PI / 30.0)) * 2.0 / 3.0
    return ret


def _tlng(x, y):
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * abs(x)
    ret += (20.0 * math.sin(6.0 * x * _PI) + 20.0 * math.sin(2.0 * x * _PI)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * _PI) + 40.0 * math.sin(x / 3.0 * _PI)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * _PI) + 300.0 * math.sin(x / 30.0 * _PI)) * 2.0 / 3.0
    return ret


def gcj_to_wgs(glat, glng):
    dlat = _tlat(glng - 105.0, glat - 35.0)
    dlng = _tlng(glng - 105.0, glat - 35.0)
    rad = glat / 180.0 * _PI
    magic = 1 - _EE * math.sin(rad) ** 2
    sq = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sq) * _PI)
    dlng = (dlng * 180.0) / (_A / sq * math.cos(rad) * _PI)
    return glat * 2 - (glat + dlat), glng * 2 - (glng + dlng)


# ---------------------------------------------------------------------------
# 纯 Python 射线法 PIP（selfcheck：与构建侧 shapely 完全独立的实现）
# ---------------------------------------------------------------------------
def pip_ring(lng, lat, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat):
            if lng < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                inside = not inside
        j = i
    return inside


def pip_polygon(lng, lat, rings):
    if not pip_ring(lng, lat, rings[0]):
        return False
    return not any(pip_ring(lng, lat, hole) for hole in rings[1:])


def pip_geom(lng, lat, geom):
    coords = geom["coordinates"]
    if geom["type"] == "Polygon":
        return pip_polygon(lng, lat, coords)
    if geom["type"] == "MultiPolygon":
        return any(pip_polygon(lng, lat, p) for p in coords)
    raise ValueError(f"unknown geometry type {geom['type']}")


class SelfCheck:
    """加载 districts_raw.json，bbox 预筛 + 纯 Python 射线法判定。"""

    def __init__(self):
        path = os.path.join(DATA, "districts_raw.json")
        with open(path, encoding="utf-8") as f:
            districts = json.load(f)
        self.units = []
        for d in districts:
            g = d["geometry"]
            xs = [c[0] for p in ([g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]) for r in p for c in r]
            ys = [c[1] for p in ([g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]) for r in p for c in r]
            self.units.append((d["adcode"], min(xs), max(xs), min(ys), max(ys), g))

    def geocode(self, lat, lng):  # noqa: ARG002 —— 与其他 provider 同签名
        for adcode, xmin, xmax, ymin, ymax, g in self.units:
            if xmin <= lng <= xmax and ymin <= lat <= ymax:
                if pip_geom(lng, lat, g):
                    return {"adcode": adcode, "formatted": f"selfcheck:{adcode}"}
        return {"adcode": "", "formatted": "(selfcheck 无命中)"}


# ---------------------------------------------------------------------------
# 在线供应商
# ---------------------------------------------------------------------------
def _http_json(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def regeo_amap(lat, lng, key):
    params = {"key": key, "location": f"{lng:.6f},{lat:.6f}",   # 高德：经度在前
              "extensions": "base", "output": "JSON"}
    data = _http_json("https://restapi.amap.com/v3/geocode/regeo?" + urllib.parse.urlencode(params))
    if data.get("status") != "1":
        raise RuntimeError(f"status={data.get('status')} info={data.get('info')}")
    comp = data["regeocode"]["addressComponent"]
    return {"adcode": comp.get("adcode", ""),
            "formatted": data["regeocode"].get("formatted_address", "")[:40]}


def regeo_tencent(lat, lng, key):
    params = {"location": f"{lat:.6f},{lng:.6f}",               # 腾讯：纬度在前（与高德相反）
              "key": key, "get_poi": 0}
    data = _http_json("https://apis.map.qq.com/ws/geocoder/v1/?" + urllib.parse.urlencode(params))
    if data.get("status") != 0:
        raise RuntimeError(f"status={data.get('status')} message={data.get('message')}")
    comp = data["result"]["address_component"]
    return {"adcode": comp.get("adcode", ""),
            "formatted": data["result"].get("address", "")[:40]}


def regeo_nominatim(lat, lng, key, names_index):               # key 未用：nominatim 无键
    wlat, wlng = gcj_to_wgs(lat, lng)
    params = {"lat": f"{wlat:.6f}", "lon": f"{wlng:.6f}",
              "zoom": 13, "format": "jsonv2", "addressdetails": 1,
              "accept-language": "zh-CN"}
    data = _http_json("https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(params))
    addr = data.get("address", {})
    county = addr.get("county") or addr.get("district") or addr.get("city") or ""
    hit = names_index.get(county)                                # 名称 → adcode（admin_names 反查）
    return {"adcode": hit or "", "formatted": data.get("display_name", "")[:40],
            "county": county, "cov": bool(hit)}


PROVIDERS = {
    "selfcheck": (SelfCheck, None, 0.0, "免 Key 免外部，独立算法对拍源多边形"),
    "tencent":   (None, "TENCENT_KEY", 0.22, "腾讯位置服务（免费 Key，GCJ-02 同系）"),
    "nominatim": (None, None, 1.1, "OSM Nominatim（无 Key，WGS84，中国县级覆盖不齐）"),
    "amap":      (None, "AMAP_KEY", 0.11, "高德 regeo（GCJ-02 同系）"),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=list(PROVIDERS), default="selfcheck")
    ap.add_argument("--key", default="", help="供应商 Key；缺省按 provider 读环境变量")
    ap.add_argument("--db", default=os.path.join(DATA, "h3_cells_res8.sqlite"))
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--include-boundary1", action="store_true",
                    help="加入 boundary=1 边界格抽样（与外部服务允许少量分歧，分开统计）")
    args = ap.parse_args()

    cls, env_key, sleep_s, desc = PROVIDERS[args.provider]
    key = args.key or (os.environ.get(env_key, "") if env_key else "")

    if args.provider in ("tencent", "amap") and not key:
        sys.exit(f"缺少 {args.provider} Key：设置环境变量 {env_key} 或传 --key")

    if args.provider == "selfcheck":
        provider = SelfCheck().geocode
    else:
        provider = (lambda la, lo: regeo_amap(la, lo, key)) if args.provider == "amap" else \
                   (lambda la, lo: regeo_tencent(la, lo, key)) if args.provider == "tencent" else \
                   (lambda la, lo: regeo_nominatim(la, lo, key, NAMES_INDEX))

    names_idx = {}
    if args.provider == "nominatim":                              # 名称 → adcode 反查索引
        with open(os.path.join(DATA, "admin_names.json"), encoding="utf-8") as f:
            for row in json.load(f):
                names_idx[row["district"]] = row["adcode"]
        provider = (lambda la, lo: regeo_nominatim(la, lo, key, names_idx))

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    cond = "" if args.include_boundary1 else "where boundary=0"
    cnt = conn.execute(f"select count(*) from h3_cells_res8 {cond}").fetchone()[0]
    rng = random.Random(args.seed)
    rows = [conn.execute(
        f"select h3,adcode,boundary from h3_cells_res8 {cond} limit 1 offset ?",
        (off,)).fetchone() for off in rng.sample(range(cnt), min(args.limit, cnt))]

    stat = {"OK": 0, "DIFF": 0, "MISS": 0, "NOCOV": 0}
    for ci, adcode, boundary in rows:
        cell = h3.int_to_str(ci)
        lat, lng = h3.cell_to_latlng(cell)
        try:
            r = provider(lat, lng)
        except Exception as e:
            print(f"[MISS] {cell}: {e}")
            stat["MISS"] += 1
            time.sleep(sleep_s)
            continue
        got = r["adcode"]
        cov_ok = got != "" if args.provider != "nominatim" else r.get("cov", False)
        if not cov_ok:
            tag = "NOCOV"                                          # 供应商覆盖缺口（非本库错误）
            stat["NOCOV"] += 1
        else:
            ok = got == adcode
            tag = "OK " if ok else "DIFF"
            stat["OK" if ok else "DIFF"] += 1
        print(f"[{tag}] {cell} b={boundary} 库={adcode} {args.provider}={got or '(空)'} {r['formatted']}")
        time.sleep(sleep_s)

    print(f"\n对拍结果 ({args.provider}): OK {stat['OK']} / DIFF {stat['DIFF']} / "
          f"覆盖缺口 {stat['NOCOV']} / 请求失败 {stat['MISS']}")
    print(f"Endpoint: {desc}")


NAMES_INDEX = {}


if __name__ == "__main__":
    main()
