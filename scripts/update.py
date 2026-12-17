#!/usr/bin/env python3
"""下載警政署「傷亡道路交通事故資料」，把停車相關事故寫入本機 SQLite。

增量更新：
1. HEAD 取得 ZIP 大小，與上次相同就不下載（--verify 可強制重抓比對）。
2. 下載後比對 ZIP 內 CSV 內容的雜湊，相同就不寫入。
3. 有變動的年度，在單一 transaction 內整年取代（官方資料沒有事故編號，且會回頭修正）。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import re
import sqlite3
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "db" / "traffic.db"
RAW_DIR = ROOT / "raw"
CONFIG = ROOT / "config" / "causes.json"

SEARCH_URL = "https://data.gov.tw/api/front/dataset/list"
DATASET_URL = "https://data.gov.tw/api/v2/rest/dataset/{}"
# 搜尋 API 失效時使用的已知清單（民國年 -> data.gov.tw dataset id）
KNOWN_DATASETS = {
    107: 158862, 108: 158863, 109: 158864, 110: 158865,
    111: 161199, 112: 167905, 113: 172969, 114: 177136,
}
TITLE_RE = re.compile(r"^(1\d\d)年傷亡道路交通事故資料$")

COUNTIES = (
    "臺北市", "新北市", "基隆市", "桃園市", "新竹市", "新竹縣", "苗栗縣", "臺中市",
    "彰化縣", "南投縣", "雲林縣", "嘉義市", "嘉義縣", "臺南市", "高雄市", "屏東縣",
    "宜蘭縣", "花蓮縣", "臺東縣", "澎湖縣", "金門縣", "連江縣",
)

PRIMARY_COL = "肇因研判子類別名稱-主要"
OWN_COL = "肇因研判子類別名稱-個別"
REQUIRED_COLS = (
    "發生日期", "發生時間", "發生地點", "經度", "緯度", "死亡受傷人數",
    "當事者順位", "當事者區分-類別-大類別名稱-車種", "當事者區分-類別-子類別名稱-車種",
    PRIMARY_COL, OWN_COL,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
    year INTEGER PRIMARY KEY,          -- 民國年
    dataset_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    content_length INTEGER,
    content_hash TEXT NOT NULL,
    provided_date TEXT,                -- 檔案內的「資料提供日期」
    updated_at TEXT NOT NULL,
    accident_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS accidents(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    year INTEGER NOT NULL,
    severity TEXT NOT NULL CHECK(severity IN ('A1','A2')),
    date TEXT NOT NULL,
    time TEXT NOT NULL,
    location TEXT NOT NULL,
    county TEXT,
    lon_text TEXT NOT NULL,
    lat_text TEXT NOT NULL,
    lon REAL,
    lat REAL,
    deaths INTEGER NOT NULL,
    injured INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_accidents_year ON accidents(year);
CREATE TABLE IF NOT EXISTS parties(
    accident_id INTEGER NOT NULL REFERENCES accidents(id) ON DELETE CASCADE,
    seq TEXT,
    primary_cause TEXT,
    own_cause TEXT,
    vehicle TEXT,
    vehicle_sub TEXT
);
CREATE INDEX IF NOT EXISTS idx_parties_accident ON parties(accident_id);
"""


class DataError(Exception):
    pass


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    return con


# ---------------------------------------------------------------- parsing

def county_of(location: str) -> str | None:
    head = location.strip()[:3].replace("台", "臺")
    return head if head in COUNTIES else None


def parse_casualties(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*死亡(\d+);受傷(\d+)\s*", text or "")
    if not m:
        raise DataError(f"無法解析死亡受傷人數：{text!r}")
    return int(m.group(1)), int(m.group(2))


def parse_coord(lon_text: str, lat_text: str) -> tuple[float | None, float | None]:
    try:
        lon, lat = float(lon_text), float(lat_text)
    except ValueError:
        return None, None
    if not (117.0 < lon < 123.0 and 21.0 < lat < 27.0):
        return None, None
    return lon, lat


def csv_members(z: zipfile.ZipFile) -> list[tuple[str, str]]:
    """回傳 [(檔名, 'A1'|'A2')]。"""
    out = []
    for name in sorted(z.namelist()):
        m = re.search(r"(A[12])交通事故資料[^/]*\.csv$", name, re.IGNORECASE)
        if m:
            out.append((name, m.group(1).upper()))
    if {s for _, s in out} != {"A1", "A2"}:
        raise DataError(f"ZIP 內缺少 A1 或 A2 的 CSV：{z.namelist()}")
    return out


def content_hash(zip_path: Path) -> str:
    h = hashlib.sha256()
    with zipfile.ZipFile(zip_path) as z:
        for name, _ in csv_members(z):
            h.update(name.encode() + b"\0" + hashlib.sha256(z.read(name)).digest())
    return h.hexdigest()


def parse_zip(zip_path: Path, year: int) -> tuple[list[dict], str | None]:
    """讀出任一當事人肇因含「停車」的事故（含其全部當事人列）。不解壓到磁碟。"""
    accidents: dict[tuple, dict] = {}
    provided = None
    with zipfile.ZipFile(zip_path) as z:
        for name, severity in csv_members(z):
            with z.open(name) as raw:
                reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
                missing = [c for c in REQUIRED_COLS if c not in (reader.fieldnames or [])]
                if missing:
                    raise DataError(f"{name} 缺少欄位：{missing}")
                for row in reader:
                    date = (row["發生日期"] or "").strip()
                    if not re.fullmatch(r"\d{8}", date):
                        first = (row.get(reader.fieldnames[0]) or "").strip()
                        if any((row[c] or "").strip() for c in ("發生地點", "經度", PRIMARY_COL)):
                            raise DataError(f"{name} 出現無法解析的資料列：{first!r}")
                        if first.startswith("資料提供日期："):
                            provided = first.split("：", 1)[1]
                        continue
                    if int(date[:4]) - 1911 != year:
                        raise DataError(f"{name} 的日期 {date} 不屬於 {year} 年")
                    key = (severity, date, row["發生時間"], row["發生地點"], row["經度"], row["緯度"])
                    acc = accidents.get(key)
                    if acc is None:
                        acc = accidents[key] = {"key": key, "casualties": row["死亡受傷人數"], "parties": []}
                    acc["parties"].append((
                        row["當事者順位"], row[PRIMARY_COL], row[OWN_COL],
                        row["當事者區分-類別-大類別名稱-車種"], row["當事者區分-類別-子類別名稱-車種"],
                    ))
    listed = set(json.loads(CONFIG.read_text(encoding="utf-8"))["include"])
    hits = [
        a for a in accidents.values()
        if any("停車" in (c or "") or c in listed for p in a["parties"] for c in p[1:3])
    ]
    return hits, provided


# ---------------------------------------------------------------- database

def replace_year(con: sqlite3.Connection, year: int, accidents: list[dict], source: dict,
                 force: bool = False) -> tuple[int, int]:
    """整年取代。回傳 (新增件數, 移除件數)；失敗時保留舊資料。"""
    old = {
        tuple(r) for r in con.execute(
            "SELECT severity,date,time,location,lon_text,lat_text FROM accidents WHERE year=?", (year,))
    }
    new = {a["key"] for a in accidents}
    if not force and len(new) < len(old) * 0.95:
        raise DataError(f"{year} 年新資料 {len(new)} 件，比現有 {len(old)} 件少超過 5%；確認無誤請加 --force")
    with con:  # transaction：例外時自動 rollback
        con.execute("DELETE FROM accidents WHERE year=?", (year,))
        for a in accidents:
            severity, date, time, location, lon_text, lat_text = a["key"]
            deaths, injured = parse_casualties(a["casualties"])
            lon, lat = parse_coord(lon_text, lat_text)
            cur = con.execute(
                "INSERT INTO accidents(year,severity,date,time,location,county,lon_text,lat_text,lon,lat,"
                "deaths,injured) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (year, severity, date, time, location, county_of(location), lon_text, lat_text,
                 lon, lat, deaths, injured))
            con.executemany(
                "INSERT INTO parties(accident_id,seq,primary_cause,own_cause,vehicle,vehicle_sub)"
                " VALUES(?,?,?,?,?,?)",
                [(cur.lastrowid, *p) for p in a["parties"]])
        con.execute(
            "INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?,?,?)",
            (year, source["dataset_id"], source["url"], source["content_length"],
             source["content_hash"], source["provided_date"],
             dt.datetime.now().astimezone().isoformat(timespec="seconds"), len(accidents)))
    return len(new - old), len(old - new)


# ---------------------------------------------------------------- network

def http(url: str, data: bytes | None = None, method: str | None = None):
    headers = {"User-Agent": "traffic-harm-map/1.0"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    return urllib.request.urlopen(
        urllib.request.Request(url, data=data, headers=headers, method=method), timeout=180)


def discover() -> dict[int, tuple[int, str]]:
    """回傳 {民國年: (dataset_id, 下載網址)}。"""
    found: dict[int, tuple[int, str]] = {}
    body = {
        "bool": [{"fulltext": {"value": "傷亡道路交通事故資料"}}], "filter": [],
        "page_num": 1, "page_limit": 220, "tids": [], "sort": "_score_desc",
    }
    try:
        with http(SEARCH_URL, data=json.dumps(body).encode()) as r:
            for item in json.load(r)["payload"]["search_result"]:
                m = TITLE_RE.match(item.get("title", ""))
                if m and item.get("agency_name") == "警政署" and item.get("all_url"):
                    found[int(m.group(1))] = (int(item["nid"]), item["all_url"][0])
    except Exception as e:  # noqa: BLE001 - 搜尋失敗就退回已知清單
        print(f"警告：資料集搜尋失敗（{e}），改用已知清單", file=sys.stderr)
    for year, dataset_id in KNOWN_DATASETS.items():
        if year not in found:
            try:
                with http(DATASET_URL.format(dataset_id)) as r:
                    dist = json.load(r)["result"]["distribution"]
                found[year] = (dataset_id, dist[0]["resourceDownloadUrl"])
            except Exception as e:  # noqa: BLE001 - 單一年度查不到不影響其他年度
                print(f"警告：{year} 年資料集查詢失敗（{e}）", file=sys.stderr)
    return found


def remote_length(url: str) -> int | None:
    try:
        with http(url, method="HEAD") as r:
            n = r.headers.get("Content-Length")
            return int(n) if n else None
    except Exception:  # noqa: BLE001 - 拿不到大小就直接下載
        return None


def download(url: str, dest: Path) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    size = 0
    with http(url) as r, open(part, "wb") as f:
        expected = r.headers.get("Content-Length")
        while chunk := r.read(1 << 20):
            f.write(chunk)
            size += len(chunk)
    if expected and size != int(expected):
        raise DataError(f"下載不完整：{size}/{expected} bytes")
    part.replace(dest)
    return size


def update_year(con: sqlite3.Connection, year: int, dataset_id: int, url: str,
                verify: bool = False, force: bool = False, raw_dir: Path = RAW_DIR) -> str:
    row = con.execute("SELECT content_length,content_hash FROM sources WHERE year=?", (year,)).fetchone()
    if row and not (verify or force):
        length = remote_length(url)
        if length is not None and length == row[0]:
            return "略過（檔案大小未變）"
    zip_path = raw_dir / f"{year}.zip"
    size = download(url, zip_path)
    digest = content_hash(zip_path)
    if row and digest == row[1] and not force:
        with con:
            con.execute("UPDATE sources SET content_length=?, url=? WHERE year=?", (size, url, year))
        return "略過（內容未變）"
    accidents, provided = parse_zip(zip_path, year)
    added, removed = replace_year(con, year, accidents, {
        "dataset_id": dataset_id, "url": url, "content_length": size,
        "content_hash": digest, "provided_date": provided,
    }, force=force)
    bad_county = sum(1 for a in accidents if county_of(a["key"][3]) is None)
    bad_coord = sum(1 for a in accidents if parse_coord(a["key"][4], a["key"][5])[0] is None)
    return (f"已寫入 {len(accidents)} 件（新增 {added}、移除 {removed}；"
            f"無法判定縣市 {bad_county}、座標無效 {bad_coord}）")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, action="append", help="只更新指定民國年（可重複）")
    ap.add_argument("--verify", action="store_true", help="不看檔案大小，全部重抓比對內容")
    ap.add_argument("--force", action="store_true", help="強制重新寫入，允許件數大幅減少")
    ap.add_argument("--db", type=Path, default=DB_PATH)
    args = ap.parse_args(argv)

    con = connect(args.db)
    datasets = discover()
    years = args.year or sorted(datasets.keys() | KNOWN_DATASETS.keys())
    failed = 0
    for year in years:
        if year not in datasets:
            print(f"{year} 年：找不到資料集", file=sys.stderr)
            failed += 1
            continue
        try:
            result = update_year(con, year, *datasets[year], verify=args.verify, force=args.force)
            print(f"{year} 年：{result}", flush=True)
        except Exception as e:  # noqa: BLE001 - 一年失敗不影響其他年度
            print(f"{year} 年：失敗，保留原資料。{e}", file=sys.stderr, flush=True)
            failed += 1
    con.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
