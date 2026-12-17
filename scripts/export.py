#!/usr/bin/env python3
"""由 db/traffic.db 依 config/causes.json 產生網站資料檔（site/data/）。"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from update import COUNTIES, DB_PATH, ROOT  # noqa: E402

CONFIG = ROOT / "config" / "causes.json"
OUT_DIR = ROOT / "site" / "data"
DATASET_PAGE = "https://data.gov.tw/dataset/{}"


def write_json(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def vehicle_name(vehicle: str, sub: str) -> str:
    vehicle, sub = (vehicle or "").strip(), (sub or "").strip()
    if not vehicle:
        return "未記載"
    return f"{vehicle}（{sub}）" if sub and sub != vehicle else vehicle


def previous_output(out: Path) -> tuple[dict, dict] | None:
    try:
        points = json.loads((out / "points.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return points, {p.name: p.read_bytes() for p in out.glob("detail-*.json")}


def placeholder_points(con: sqlite3.Connection) -> set[tuple[float, float]]:
    """同一座標有 10 件以上、且地址分屬 3 個以上鄉鎮市區者，視為預設值而非事故位置。"""
    districts = defaultdict(list)
    for lon, lat, location in con.execute("SELECT lon,lat,location FROM accidents WHERE lon IS NOT NULL"):
        districts[(lon, lat)].append(location[3:6])
    return {k for k, v in districts.items() if len(v) >= 10 and len(set(v)) >= 3}


def export(db: Path, config: Path, out: Path) -> dict:
    causes = json.loads(config.read_text(encoding="utf-8"))
    include, exclude = set(causes["include"]), set(causes["exclude"])
    if include & exclude:
        raise SystemExit(f"標籤同時列在 include 與 exclude：{include & exclude}")

    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    parties = defaultdict(list)
    for aid, primary, own, vehicle, sub in con.execute(
            "SELECT accident_id,primary_cause,own_cause,vehicle,vehicle_sub FROM parties ORDER BY rowid"):
        parties[aid].append((primary or "", own or "", vehicle_name(vehicle, sub)))

    unknown = {c for ps in parties.values() for p in ps for c in p[:2]
               if "停車" in c and c not in include | exclude}
    if unknown:
        raise SystemExit(f"出現未分類的停車相關標籤，請加入 {config.name} 的 include 或 exclude：{sorted(unknown)}")

    county_index = {c: i for i, c in enumerate(COUNTIES)}
    unmapped = 0
    placeholders = placeholder_points(con)
    cols = {k: [] for k in ("id", "lon", "lat", "year", "county", "a1", "primary", "deaths", "injured")}
    details = defaultdict(dict)
    label_counts: Counter = Counter()

    for aid, year, severity, date, time, location, county, lon, lat, deaths, injured in con.execute(
            "SELECT id,year,severity,date,time,location,county,lon,lat,deaths,injured "
            "FROM accidents ORDER BY year,date,time,id"):
        ps = parties[aid]
        primary_labels = {p[0] for p in ps if "停車" in p[0] or p[0] in include}
        own_labels = {p[1] for p in ps if "停車" in p[1] or p[1] in include}
        for label in primary_labels | own_labels:
            label_counts[(label, year, severity)] += 1
        hit = sorted((primary_labels | own_labels) & include)
        if not hit:
            continue
        is_primary = bool(primary_labels & include)
        if lon is None or (lon, lat) in placeholders:
            lon = lat = None  # 仍計入件數，但不畫在地圖上
            unmapped += 1
        for key, value in (
                ("id", aid), ("lon", lon), ("lat", lat), ("year", year),
                ("county", county_index.get(county, -1)), ("a1", int(severity == "A1")),
                ("primary", int(is_primary)), ("deaths", deaths), ("injured", injured)):
            cols[key].append(value)
        details[year][aid] = {
            "date": date, "time": time, "location": location, "labels": hit,
            "vehicles": [p[2] for p in ps],
            "parked": [p[2] for p in ps if p[1] in include],
        }

    sources = [
        {"year": y, "dataset": DATASET_PAGE.format(d), "provided": p, "updated": u[:10]}
        for y, d, p, u in con.execute(
            "SELECT year,dataset_id,provided_date,updated_at FROM sources ORDER BY year")
    ]
    con.close()
    if not sources:
        raise SystemExit("資料庫沒有資料，請先執行 scripts/update.py")

    generated = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    out.mkdir(parents=True, exist_ok=True)
    # 資料沒變時沿用上次的產製時間，重跑匯出才不會產生無意義的 git 差異
    previous = previous_output(out)
    for old in out.glob("detail-*.json"):
        old.unlink()
    for year, items in details.items():
        write_json(out / f"detail-{year}.json", items)
    write_json(out / "labels.json", [
        {"label": label, "year": year, "severity": sev, "accidents": n, "included": label in include}
        for (label, year, sev), n in sorted(label_counts.items())
    ])
    payload = {
        "generated": generated, "counties": list(COUNTIES), "sources": sources,
        "causes": causes, "unmapped": unmapped, "points": cols,
    }
    if previous and previous[1] == {p.name: p.read_bytes() for p in out.glob("detail-*.json")}:
        old = previous[0]
        if {**old, "generated": None} == {**payload, "generated": None}:
            payload["generated"] = old["generated"]
    write_json(out / "points.json", payload)
    return {"total": len(cols["id"]), "a1": sum(cols["a1"])}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--config", type=Path, default=CONFIG)
    ap.add_argument("--out", type=Path, default=OUT_DIR)
    args = ap.parse_args()
    if not args.db.exists():
        raise SystemExit(f"找不到 {args.db}，請先執行 scripts/update.py")
    r = export(args.db, args.config, args.out)
    print(f"匯出 {r['total']} 件（A1 {r['a1']}、A2 {r['total'] - r['a1']}）到 {args.out}")


if __name__ == "__main__":
    main()
