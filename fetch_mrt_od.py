#!/usr/bin/env python3
"""Fetch & aggregate Taipei MRT hourly OD CSVs (data.taipei) into compact Parquet.

Dataset: 臺北捷運各站分時進出量統計
  https://data.taipei/#/dataset/detail?id=63f31c7e-7fc3-418b-bd82-b95158755b4d

Usage:
  # Fetch past 12 months (default 2025-12 .. 2026-11)
  python fetch_mrt_od.py --start 2025-12 --end 2026-11

  # Backfill earlier months later (resumable, skips existing)
  python fetch_mrt_od.py --start 2024-01 --end 2025-11
"""

from __future__ import annotations

import argparse
import io
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

BLOB_URLS = [
    "https://tcgmetro.blob.core.windows.net/stationod/{fn}",
    "http://tcgmetro.blob.core.windows.net/stationod/{fn}",
]
DATASET_META_URL = "https://data.taipei/api/v1/dataset/63f31c7e-7fc3-418b-bd82-b95158755b4d?scope=resourceAquire&limit=100"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def month_range(start_ym: str, end_ym: str) -> list[str]:
    sy, sm = map(int, start_ym.split("-"))
    ey, em = map(int, end_ym.split("-"))
    out = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            y += 1
            m = 1
    return out


def download_month_csv(ym: str) -> bytes | None:
    yyyymm = ym.replace("-", "")
    fn = f"臺北捷運每日分時各站OD流量統計資料_{yyyymm}.csv"
    encoded = urllib.parse.quote(fn)
    for tpl in BLOB_URLS:
        url = tpl.format(fn=encoded)
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=180) as resp:
                if resp.status == 200:
                    data = resp.read()
                    print(f"  [DL] {ym}: {len(data)/1024/1024:.1f} MB from blob")
                    return data
        except Exception as exc:
            print(f"  [WARN] {ym} {url[:45]}... -> {exc}")
    return None


def parse_and_save_month(ym: str, raw_bytes: bytes, out_dir: Path) -> None:
    m_dir = out_dir / ym
    m_dir.mkdir(parents=True, exist_ok=True)

    # Detect encoding safely on complete first lines (avoid cutting multi-byte UTF-8 char at 2048 bytes)
    head = b"\n".join(raw_bytes.split(b"\n", 3)[:3])
    enc = "utf-8-sig"
    try:
        head.decode("utf-8-sig")
    except UnicodeDecodeError:
        enc = "cp950"

    daily_in = {}
    daily_out = {}
    sh_in = {}
    sh_out = {}
    od_agg = {}

    chunk_iter = pd.read_csv(
        io.BytesIO(raw_bytes),
        encoding=enc,
        chunksize=250_000,
        dtype={"日期": str, "時段": "int16", "進站": str, "出站": str, "人次": "int32"},
    )
    total_rows = 0
    for chunk in chunk_iter:
        chunk.columns = [str(c).strip() for c in chunk.columns]
        total_rows += len(chunk)
        chunk["dt"] = pd.to_datetime(chunk["日期"], errors="coerce")
        chunk = chunk.dropna(subset=["dt"])
        chunk["date_s"] = chunk["dt"].dt.strftime("%Y-%m-%d")
        chunk["is_wknd"] = (chunk["dt"].dt.day_of_week >= 5).astype("int8")
        chunk["hr"] = chunk["時段"].astype("int16")
        chunk["cnt"] = chunk["人次"].astype("int64")

        # 1. Daily station in/out
        for row in chunk.groupby(["date_s", "is_wknd", "進站"], as_index=False)["cnt"].sum().itertuples(index=False):
            k = (row.date_s, int(row.is_wknd), row.進站)
            daily_in[k] = daily_in.get(k, 0) + int(row.cnt)
        for row in chunk.groupby(["date_s", "is_wknd", "出站"], as_index=False)["cnt"].sum().itertuples(index=False):
            k = (row.date_s, int(row.is_wknd), row.出站)
            daily_out[k] = daily_out.get(k, 0) + int(row.cnt)

        # 2. Weekday/weekend × hour × station
        for row in chunk.groupby(["is_wknd", "hr", "進站"], as_index=False)["cnt"].sum().itertuples(index=False):
            k = (int(row.is_wknd), int(row.hr), row.進站)
            sh_in[k] = sh_in.get(k, 0) + int(row.cnt)
        for row in chunk.groupby(["is_wknd", "hr", "出站"], as_index=False)["cnt"].sum().itertuples(index=False):
            k = (int(row.is_wknd), int(row.hr), row.出站)
            sh_out[k] = sh_out.get(k, 0) + int(row.cnt)

        # 3. OD pair totals split by weekday/weekend & AM(7-9)/PM(17-19) peak
        chunk["am_wk"] = ((chunk["is_wknd"] == 0) & chunk["hr"].isin([7, 8, 9])).astype("int64") * chunk["cnt"]
        chunk["pm_wk"] = ((chunk["is_wknd"] == 0) & chunk["hr"].isin([17, 18, 19])).astype("int64") * chunk["cnt"]
        chunk["wk_tot"] = (chunk["is_wknd"] == 0).astype("int64") * chunk["cnt"]
        chunk["we_tot"] = (chunk["is_wknd"] == 1).astype("int64") * chunk["cnt"]
        og = chunk.groupby(["進站", "出站"], as_index=False)[["cnt", "am_wk", "pm_wk", "wk_tot", "we_tot"]].sum()
        for row in og.itertuples(index=False):
            k = (row.進站, row.出站)
            prev = od_agg.get(k)
            if prev is None:
                od_agg[k] = [int(row.cnt), int(row.am_wk), int(row.pm_wk), int(row.wk_tot), int(row.we_tot)]
            else:
                prev[0] += int(row.cnt)
                prev[1] += int(row.am_wk)
                prev[2] += int(row.pm_wk)
                prev[3] += int(row.wk_tot)
                prev[4] += int(row.we_tot)

    # Save daily_station.parquet
    d_keys = set(daily_in.keys()) | set(daily_out.keys())
    daily_df = pd.DataFrame([
        {"date": k[0], "is_wknd": k[1], "station": k[2], "in_cnt": daily_in.get(k, 0), "out_cnt": daily_out.get(k, 0)}
        for k in sorted(d_keys)
    ])
    daily_df.to_parquet(m_dir / "daily_station.parquet", index=False)

    # Save station_hour.parquet
    sh_keys = set(sh_in.keys()) | set(sh_out.keys())
    sh_df = pd.DataFrame([
        {"is_wknd": k[0], "hour": k[1], "station": k[2], "in_cnt": sh_in.get(k, 0), "out_cnt": sh_out.get(k, 0)}
        for k in sorted(sh_keys)
    ])
    sh_df.to_parquet(m_dir / "station_hour.parquet", index=False)

    # Save od_pair.parquet
    od_df = pd.DataFrame([
        {"origin": k[0], "dest": k[1], "total": v[0], "am_wk": v[1], "pm_wk": v[2], "wk_tot": v[3], "we_tot": v[4]}
        for k, v in od_agg.items()
    ])
    od_df.to_parquet(m_dir / "od_pair.parquet", index=False)

    meta = {"ym": ym, "raw_rows": total_rows, "days": int(daily_df["date"].nunique()), "stations": int(daily_df["station"].nunique())}
    (m_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(f"  [OK] {ym}: {total_rows:,} raw rows -> {meta['days']} days, {meta['stations']} stations ({m_dir})")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2025-12", help="Start YYYY-MM")
    parser.add_argument("--end", default="2026-11", help="End YYYY-MM")
    parser.add_argument("--out-dir", default="data/monthly", help="Output dir for monthly Parquet")
    parser.add_argument("--local-dir", help="Optional dir of manually downloaded CSVs")
    parser.add_argument("--sleep", type=float, default=1.0)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    months = month_range(args.start, args.end)
    print(f"Target months: {len(months)} ({months[0]} .. {months[-1]})")

    for i, ym in enumerate(months, 1):
        meta_path = out_dir / ym / "meta.json"
        if meta_path.exists() and not args.force:
            print(f"[EXIST] {ym} (skipped)")
            continue

        raw_bytes = None
        if args.local_dir:
            yyyymm = ym.replace("-", "")
            candidates = list(Path(args.local_dir).glob(f"*{yyyymm}*.csv"))
            if candidates:
                raw_bytes = candidates[0].read_bytes()
                print(f"[LOCAL] {ym}: {candidates[0].name}")
        if raw_bytes is None:
            raw_bytes = download_month_csv(ym)
        if raw_bytes is None:
            print(f"[SKIP] {ym}: download failed")
            continue

        parse_and_save_month(ym, raw_bytes, out_dir)
        if i < len(months) and args.sleep > 0:
            time.sleep(args.sleep)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
