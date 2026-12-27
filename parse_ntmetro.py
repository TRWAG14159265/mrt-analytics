#!/usr/bin/env python3
"""Parse New Taipei Metro monthly .ods files in data/ntmetro/ into data/ntmetro_summary.json.

Uses only Python stdlib (zipfile + xml.etree.ElementTree), no odfpy needed.
Extracts daily in/out ridership per station for:
- V  淡海輕軌 (V01-V28)
- K  安坑輕軌 (K01-K09)
- Y  環狀線   (Y07-Y20)
- LB 三鶯線   (LB01-LB12)
"""

from __future__ import annotations

import json
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NS = {
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
}
CODE_RE = re.compile(r"^(V\d{2}|K\d{2}|Y\d{2}|LB\d{2})$")
FN_RE = re.compile(r"(\d{3})年(\d{1,2})月")


def line_of(code: str) -> str:
    if code.startswith("LB"):
        return "LB"
    return code[0]


def parse_ods_sheet(zf: zipfile.ZipFile, target_kw: str) -> dict[str, dict]:
    root = ET.fromstring(zf.read("content.xml"))
    for s in root.findall(".//table:table", NS):
        sname = s.get("{urn:oasis:names:tc:opendocument:xmlns:table:1.0}name") or ""
        if target_kw not in sname:
            continue
        # Parse rows
        grid: list[list[str]] = []
        for r in s.findall("table:table-row", NS):
            vals: list[str] = []
            for c in r.findall("table:table-cell", NS):
                rep = int(c.get("{urn:oasis:names:tc:opendocument:xmlns:table:1.0}number-columns-repeated") or 1)
                txt = "".join(t.text or "" for t in c.findall(".//text:p", NS)).strip()
                if rep > 15:
                    continue
                vals.extend([txt] * rep)
            grid.append(vals)

        # Find day-header row (contains e.g. '7月1日')
        n_days = 0
        for row in grid[:10]:
            day_hits = [x for x in row if re.match(r"^\d{1,2}月\d{1,2}日$", x)]
            if len(day_hits) >= 20:
                n_days = len(day_hits)
                break
        if n_days == 0:
            n_days = 31

        out: dict[str, dict] = {}
        for row in grid:
            if len(row) < 3:
                continue
            code = row[0].strip().upper()
            if not CODE_RE.match(code):
                continue
            name = re.sub(r"站+$", "", row[1].strip())
            daily_vals = []
            for x in row[2 : 2 + n_days]:
                num_s = x.replace(",", "").strip()
                if re.match(r"^-?\d+$", num_s):
                    daily_vals.append(int(num_s))
                else:
                    daily_vals.append(0)
            out[code] = {
                "code": code,
                "name": name,
                "line": line_of(code),
                "total": sum(daily_vals),
                "days": len(daily_vals),
                "daily": daily_vals,
            }
        return out
    return {}


def main() -> int:
    src_dir = Path("data/ntmetro")
    files = sorted(src_dir.glob("*.ods"))
    if not files:
        print(f"[SKIP] {src_dir} 內找不到任何 .ods 檔案")
        return 0

    monthly: dict[str, dict] = {}
    for fp in files:
        m = FN_RE.search(fp.name)
        if not m:
            print(f"  [SKIP] 無法解析月份：{fp.name}")
            continue
        roc_y, mo = int(m.group(1)), int(m.group(2))
        ym = f"{roc_y + 1911:04d}-{mo:02d}"
        with zipfile.ZipFile(fp) as zf:
            st_in = parse_ods_sheet(zf, "進站")
            st_out = parse_ods_sheet(zf, "出站")
        if not st_in:
            print(f"  [WARN] {fp.name}: 讀不到進站工作表")
            continue
        line_totals: dict[str, dict[str, int]] = {}
        stations: dict[str, dict] = {}
        for code, info in st_in.items():
            o_tot = st_out.get(code, {}).get("total", 0)
            ln = info["line"]
            lt = line_totals.setdefault(ln, {"in": 0, "out": 0})
            lt["in"] += info["total"]
            lt["out"] += o_tot
            stations[code] = {
                "code": code, "name": info["name"], "line": ln,
                "in": info["total"], "out": o_tot, "days": info["days"],
            }
        monthly[ym] = {"line_totals": line_totals, "stations": stations}
        lb_in = line_totals.get("LB", {}).get("in", 0)
        print(f"  [OK] {ym} ({fp.name}): {len(stations)} 站｜三鶯線進站={lb_in:,}")

    months_sorted = sorted(monthly.keys())
    out_obj = {"months": months_sorted, "monthly": {k: monthly[k] for k in months_sorted}}
    out_path = Path("data/ntmetro_summary.json")
    out_path.write_text(json.dumps(out_obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"[OK] {out_path} ({len(months_sorted)} months: {months_sorted[0]} ~ {months_sorted[-1]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
