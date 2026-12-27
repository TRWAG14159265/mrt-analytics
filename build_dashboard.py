#!/usr/bin/env python3
"""Build interactive 雙北捷運深度分析 dashboard from data/monthly/*/ Parquet files.

Features:
- Global year-month range filter (startYm ~ endYm + quick presets)
- Tab 1: 通勤潮汐地圖 (NLSC) + right-side station dropdown selector & 24h weekday/weekend curve
- Tab 2: ⚖️ 多站比較 (up to 5 stations: 24h curve or monthly trend, in/out/total/net)
- Tab 3: 🔀 OD 通勤走廊排行
- Tab 4: 📈 趨勢與平假日對比
- Tab 5: 🚆 頂埔 × 三鶯線觀察
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from station_coords import LINE_STATIONS, STATION_COORDS


# Normalize Taipei MRT transfer station names that include line prefixes for Circular Line interchanges
STATION_ALIASES: dict[str, str] = {
    "BL板橋": "板橋",
    "Y板橋": "板橋",
    "G大坪林": "大坪林",
    "O景安": "景安",
    "O頭前庄": "頭前庄",
}


def norm_st(name: str) -> str:
    s = str(name or "").strip()
    return STATION_ALIASES.get(s, s)


def build_payload(monthly_dir: Path) -> dict:
    month_dirs = sorted([p for p in monthly_dir.iterdir() if p.is_dir() and (p / "meta.json").exists()])
    if not month_dirs:
        raise SystemExit(f"找不到任何月資料於 {monthly_dir}，請先執行 python fetch_mrt_od.py")

    months: list[str] = []
    # Compact per-YM structures for instant client-side range filtering
    ym_sys_daily: dict[str, list] = {}          # ym -> [[date, in_sum, is_wknd], ...]
    ym_sys_hr: dict[str, list[list[int]]] = {}  # ym -> [wk_24, we_24]
    ym_st_tot: dict[str, dict[str, list[int]]] = {}   # ym -> st -> [tot_in, tot_out, am_in, am_out, pm_in, pm_out]
    ym_st_hr: dict[str, dict[str, list[list[int]]]] = {}  # ym -> st -> [wk_in24, wk_out24, we_in24, we_out24]
    ym_od_frames = []
    all_stations_set: set[str] = set()

    for m_dir in month_dirs:
        ym = m_dir.name
        months.append(ym)

        daily = pd.read_parquet(m_dir / "daily_station.parquet")
        daily["station"] = daily["station"].map(norm_st)
        daily = daily.groupby(["date", "is_wknd", "station"], as_index=False)[["in_cnt", "out_cnt"]].sum()

        sh = pd.read_parquet(m_dir / "station_hour.parquet")
        sh["station"] = sh["station"].map(norm_st)
        sh = sh.groupby(["is_wknd", "hour", "station"], as_index=False)[["in_cnt", "out_cnt"]].sum()

        od = pd.read_parquet(m_dir / "od_pair.parquet")
        od["origin"] = od["origin"].map(norm_st)
        od["dest"] = od["dest"].map(norm_st)
        od = od.groupby(["origin", "dest"], as_index=False)[["total", "am_wk", "pm_wk", "wk_tot", "we_tot"]].sum()
        od["ym"] = ym
        ym_od_frames.append(od)

        all_stations_set.update(daily["station"].unique().tolist())

        # System daily
        sd = daily.groupby(["date", "is_wknd"], as_index=False)["in_cnt"].sum().sort_values("date")
        ym_sys_daily[ym] = [[r.date, int(r.in_cnt), int(r.is_wknd)] for r in sd.itertuples(index=False)]

        # System 24h weekday/weekend
        shr = sh.groupby(["is_wknd", "hour"], as_index=False)["in_cnt"].sum()
        wk24, we24 = [0] * 24, [0] * 24
        for r in shr.itertuples(index=False):
            hr = int(r.hour)
            if 0 <= hr < 24:
                if int(r.is_wknd) == 0:
                    wk24[hr] = int(r.in_cnt)
                else:
                    we24[hr] = int(r.in_cnt)
        ym_sys_hr[ym] = [wk24, we24]

        # Per-station totals & AM/PM weekday peaks
        st_tot_df = daily.groupby("station", as_index=False)[["in_cnt", "out_cnt"]].sum()
        sh_wk = sh[sh["is_wknd"] == 0]
        am_df = sh_wk[sh_wk["hour"].isin([7, 8, 9])].groupby("station", as_index=False)[["in_cnt", "out_cnt"]].sum()
        pm_df = sh_wk[sh_wk["hour"].isin([17, 18, 19])].groupby("station", as_index=False)[["in_cnt", "out_cnt"]].sum()
        am_m = {r.station: (int(r.in_cnt), int(r.out_cnt)) for r in am_df.itertuples(index=False)}
        pm_m = {r.station: (int(r.in_cnt), int(r.out_cnt)) for r in pm_df.itertuples(index=False)}
        ym_st_tot[ym] = {
            r.station: [
                int(r.in_cnt), int(r.out_cnt),
                am_m.get(r.station, (0, 0))[0], am_m.get(r.station, (0, 0))[1],
                pm_m.get(r.station, (0, 0))[0], pm_m.get(r.station, (0, 0))[1],
            ]
            for r in st_tot_df.itertuples(index=False)
        }

        # Per-station 24h (weekday & weekend, in & out)
        st_hr_map: dict[str, list[list[int]]] = {}
        for r in sh.itertuples(index=False):
            hr = int(r.hour)
            if not (0 <= hr < 24):
                continue
            arr = st_hr_map.get(r.station)
            if arr is None:
                arr = [[0] * 24, [0] * 24, [0] * 24, [0] * 24]
                st_hr_map[r.station] = arr
            if int(r.is_wknd) == 0:
                arr[0][hr] += int(r.in_cnt)
                arr[1][hr] += int(r.out_cnt)
            else:
                arr[2][hr] += int(r.in_cnt)
                arr[3][hr] += int(r.out_cnt)
        ym_st_hr[ym] = st_hr_map

    # Station metadata (only stations with coordinates)
    stations = [
        {"name": st, "lat": STATION_COORDS[st][0], "lon": STATION_COORDS[st][1]}
        for st in sorted(all_stations_set)
        if st in STATION_COORDS
    ]

    # Aggregated OD corridors & top 5 dest per origin
    od_all = pd.concat(ym_od_frames, ignore_index=True).groupby(["origin", "dest"], as_index=False)[
        ["total", "am_wk", "pm_wk", "wk_tot", "we_tot"]
    ].sum()
    od_clean = od_all[od_all["origin"] != od_all["dest"]].copy()
    top_dest_map = {}
    for orig, grp in od_clean.groupby("origin"):
        top5 = grp.sort_values("total", ascending=False).head(5)
        top_dest_map[orig] = [[r.dest, int(r.total)] for r in top5.itertuples(index=False)]

    od_top_union = pd.concat([
        od_clean.nlargest(200, "total"),
        od_clean.nlargest(120, "am_wk"),
        od_clean.nlargest(120, "pm_wk"),
        od_clean.nlargest(120, "we_tot"),
    ]).drop_duplicates(["origin", "dest"])
    od_rows = [
        [r.origin, r.dest, int(r.total), int(r.am_wk), int(r.pm_wk), int(r.we_tot)]
        for r in od_top_union.itertuples(index=False)
    ]

    ntmetro_path = Path("data/ntmetro_summary.json")
    ntmetro = json.loads(ntmetro_path.read_text(encoding="utf-8")) if ntmetro_path.exists() else {"months": [], "monthly": {}}

    return {
        "months": months,
        "lines": LINE_STATIONS,
        "stations": stations,
        "ym_sys_daily": ym_sys_daily,
        "ym_sys_hr": ym_sys_hr,
        "ym_st_tot": ym_st_tot,
        "ym_st_hr": ym_st_hr,
        "top_dest": top_dest_map,
        "od_rows": od_rows,
        "ntmetro": ntmetro,
    }


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant" data-theme="light">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>雙北捷運深度分析儀表板</title>
  <link rel="icon" type="image/svg+xml" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Ctext y='.9em' font-size='88'%3E%F0%9F%9A%87%3C/text%3E%3C/svg%3E" />
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>
  <style>
    :root { --bg:#f4f6f9;--surface:#fff;--surface2:#f8fafc;--border:#e5e7eb;--text:#111827;--muted:#6b7280;--accent:#2563eb;--grid:rgba(15,23,42,.08); }
    html[data-theme="dark"] { --bg:#0b1120;--surface:#111827;--surface2:#1e293b;--border:#263348;--text:#f3f4f6;--muted:#9ca3af;--accent:#60a5fa;--grid:rgba(148,163,184,.16); }
    *{box-sizing:border-box}
    body{margin:0;font-family:'Segoe UI','Microsoft JhengHei',system-ui,sans-serif;background:var(--bg);color:var(--text);line-height:1.5}
    .wrap{max-width:1280px;margin:0 auto;padding:18px 16px 40px}
    header{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}
    h1{margin:0;font-size:24px}.sub{font-size:12.5px;color:var(--muted);margin-top:2px}
    .tabs,.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px}
    .tabs{border-bottom:1px solid var(--border);padding-bottom:10px;margin-bottom:14px}
    button,select,input{font:inherit;font-size:13px;padding:6px 11px;border-radius:8px;border:1px solid var(--border);background:var(--surface);color:var(--text)}
    button{cursor:pointer}button.active{background:var(--accent);color:#fff;border-color:var(--accent)}
    .card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:14px 16px;margin-bottom:16px}
    .kpi-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin-bottom:14px}
    .kpi{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:12px 14px}
    .kpi .lbl,.kpi .note{font-size:12px;color:var(--muted)}.kpi .val{font-size:22px;font-weight:700;margin:2px 0}
    .grid-2{display:grid;grid-template-columns:1.5fr 1fr;gap:16px}
    @media(max-width:960px){.grid-2{grid-template-columns:1fr}}
    #map{height:490px;border-radius:10px;border:1px solid var(--border)}
    html[data-theme="dark"] .leaflet-tile-pane{filter:invert(100%) hue-rotate(180deg) brightness(92%) contrast(92%)}
    .chart-wrap{position:relative;height:330px;width:100%}.chart-wrap.sm{height:245px}
    .legend{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:var(--muted);margin-top:8px}
    .dot{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:4px;vertical-align:middle}
    .pills{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
    .pill{display:inline-flex;align-items:center;gap:5px;font-size:12.5px;padding:4px 10px;border-radius:999px;color:#fff;cursor:pointer}
    table{width:100%;border-collapse:collapse;font-size:13px}
    th,td{padding:7px 10px;border-bottom:1px solid var(--border);text-align:right;white-space:nowrap}
    th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}
    th{background:var(--surface2);color:var(--muted)}
    .hidden{display:none !important}
    footer{text-align:center;font-size:12px;color:var(--muted);margin-top:16px}
  </style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>🚇 雙北捷運深度分析儀表板</h1>
      <div class="sub" id="subTitle"></div>
    </div>
    <button id="themeBtn" onclick="toggleTheme()">🌙 深色</button>
  </header>

  <div class="controls" style="background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:8px 12px;">
    <span style="font-size:13px;color:var(--muted);">時間區間：</span>
    <select id="startYm" onchange="onRangeChange()"></select>
    <span style="font-size:13px;color:var(--muted);">～</span>
    <select id="endYm" onchange="onRangeChange()"></select>
    <button onclick="setPreset(1)">近 1 月</button>
    <button onclick="setPreset(3)">近 3 月</button>
    <button onclick="setPreset(6)">近 6 月</button>
    <button onclick="setPreset(999)">全部</button>
  </div>

  <div class="tabs">
    <button class="active" data-tab="tidal" onclick="switchTab('tidal')">🗺️ 通勤潮汐地圖</button>
    <button data-tab="compare" onclick="switchTab('compare')">⚖️ 多站比較</button>
    <button data-tab="od" onclick="switchTab('od')">🔀 OD 通勤走廊</button>
    <button data-tab="trend" onclick="switchTab('trend')">📈 趨勢與平假日對比</button>
    <button data-tab="sanying" onclick="switchTab('sanying')">🚆 頂埔 × 三鶯線觀察</button>
  </div>

  <div class="kpi-grid" id="kpiGrid"></div>

  <!-- TAB 1: 通勤潮汐地圖 -->
  <section id="tab-tidal">
    <div class="controls">
      <button class="t-btn active" data-t="am" onclick="setTidal('am')">平日早尖峰 (07–09)</button>
      <button class="t-btn" data-t="pm" onclick="setTidal('pm')">平日晚尖峰 (17–19)</button>
      <button class="t-btn" data-t="tot" onclick="setTidal('tot')">全日總運量</button>
    </div>
    <div class="grid-2">
      <div class="card">
        <div id="map"></div>
        <div class="legend">
          <span><i class="dot" style="background:#2563eb"></i>淨進站（藍色＝居住／出發型）</span>
          <span><i class="dot" style="background:#dc2626"></i>淨出站（紅色＝就業／商業吸引型）</span>
          <span>圓點大小＝該時段總流量；點擊站點或右側下拉選單切換</span>
        </div>
      </div>
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:6px;">
          <div style="display:flex;gap:5px;flex-wrap:wrap;align-items:center;">
            <select id="stLineSel" onchange="populateMapStations()" style="font-size:13px;max-width:130px;"></select>
            <select id="stSelect" onchange="selectStation(this.value)" style="font-size:14px;font-weight:600;max-width:160px;"></select>
          </div>
          <div style="display:flex;gap:4px;">
            <button id="stDayWk" class="active" onclick="setStDayMode('wk')" style="font-size:12px;padding:4px 8px;">平日</button>
            <button id="stDayWe" onclick="setStDayMode('we')" style="font-size:12px;padding:4px 8px;">假日</button>
          </div>
        </div>
        <div class="sub" id="stMeta" style="margin-bottom:10px;"></div>
        <div class="chart-wrap sm"><canvas id="stChart"></canvas></div>
        <div id="stTopDest" style="margin-top:12px;font-size:13px;"></div>
      </div>
    </div>
    <div class="grid-2" style="grid-template-columns:1fr 1fr;margin-top:16px;">
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
          <h3 id="rankOutTitle" style="margin:0;">🔴 平日早尖峰 淨出站排行 Top 15（就業核心）</h3>
          <button id="rankOutToggle" onclick="toggleRankAll('out')" style="font-size:12px;padding:4px 9px;">顯示全部</button>
        </div>
        <div style="max-height:420px;overflow:auto;"><table><thead><tr><th>排名</th><th>車站</th><th>淨出站人次</th><th>總進出</th></tr></thead><tbody id="rankOutBody"></tbody></table></div>
      </div>
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
          <h3 id="rankInTitle" style="margin:0;">🔵 平日早尖峰 淨進站排行 Top 15（居住核心）</h3>
          <button id="rankInToggle" onclick="toggleRankAll('in')" style="font-size:12px;padding:4px 9px;">顯示全部</button>
        </div>
        <div style="max-height:420px;overflow:auto;"><table><thead><tr><th>排名</th><th>車站</th><th>淨進站人次</th><th>總進出</th></tr></thead><tbody id="rankInBody"></tbody></table></div>
      </div>
    </div>
  </section>

  <!-- TAB 2: 多站比較 -->
  <section id="tab-compare" class="hidden">
    <div class="card">
      <div class="controls">
        <select id="cmpLineSel" onchange="populateCmpStations()" style="min-width:140px;"></select>
        <select id="cmpAddSel" style="min-width:165px;"></select>
        <button onclick="addCmpStation()">＋ 加入車站（最多 5 站）</button>
        <span style="flex:1"></span>
        <select id="cmpMetric" onchange="renderCompare()">
          <option value="in">進站人次</option>
          <option value="out">出站人次</option>
          <option value="tot">進出合計</option>
          <option value="net">淨進出 (進−出)</option>
        </select>
        <button id="cmpMode24" class="active" onclick="setCmpMode('24h')">24 小時分布</button>
        <button id="cmpModeMo" onclick="setCmpMode('mo')">逐月趨勢</button>
        <select id="cmpDayType" onchange="renderCompare()">
          <option value="wk">平日</option>
          <option value="we">假日</option>
        </select>
      </div>
      <div class="pills" id="cmpPills"></div>
      <div class="chart-wrap" style="margin-top:12px;height:380px;"><canvas id="cmpChart"></canvas></div>
      <div class="sub" style="margin-top:8px;">點擊上方站名標籤可移除該站；圖表會套用最上方的「時間區間」。</div>
    </div>
  </section>

  <!-- TAB 3: OD 通勤走廊 -->
  <section id="tab-od" class="hidden">
    <div class="card">
      <div class="controls">
        <select id="odMode" onchange="renderOd()">
          <option value="2">全日總流量</option>
          <option value="3">平日早尖峰 (07–09)</option>
          <option value="4">平日晚尖峰 (17–19)</option>
          <option value="5">假日總流量</option>
        </select>
        <input id="odSearch" placeholder="篩選站名（如：頂埔、板橋、台北車站）" oninput="renderOd()" style="min-width:250px;" />
        <span class="sub">（OD 走廊為全期彙總）</span>
      </div>
      <table><thead><tr><th>排名</th><th>進站 → 出站</th><th>總旅運人次</th></tr></thead><tbody id="odBody"></tbody></table>
    </div>
  </section>

  <!-- TAB 4: 趨勢與平假日對比 -->
  <section id="tab-trend" class="hidden">
    <div class="card">
      <h3 style="margin:0 0 8px;">全系統逐日總旅運量（人次）</h3>
      <div class="chart-wrap"><canvas id="dailyChart"></canvas></div>
    </div>
    <div class="grid-2" style="grid-template-columns:1fr 1fr;">
      <div class="card">
        <h3 style="margin:0 0 8px;">月度總旅運量（人次）</h3>
        <div class="chart-wrap sm"><canvas id="monthlyChart"></canvas></div>
      </div>
      <div class="card">
        <h3 style="margin:0 0 8px;">平日 vs. 假日 24 小時進站曲線</h3>
        <div class="chart-wrap sm"><canvas id="hrCmpChart"></canvas></div>
      </div>
    </div>
  </section>

  <!-- TAB 5: 頂埔 × 三鶯線 & 新北捷運觀察 -->
  <section id="tab-sanying" class="hidden">
    <div class="card" style="background:var(--surface2);">
      <div style="font-size:13px;">🚆 <b>觀察重點：</b>新北捷運三鶯線已於 <b>2026-06-30</b> 正式通車試營運（7–8 月免費、9 月起收費常態營運）。下方同時整合 <b>台北捷運（頂埔／永寧／土城）</b> 與 <b>新北捷運公司官方運量（三鶯線 LB01–LB12、淡海輕軌、安坑輕軌、環狀線）</b>。</div>
    </div>
    <div class="grid-2" style="grid-template-columns:1fr 1fr;">
      <div class="card">
        <h3 style="margin:0 0 8px;">北捷：頂埔 / 永寧 / 土城 逐月總進站量（人次）</h3>
        <div class="chart-wrap sm"><canvas id="sanyingChart"></canvas></div>
      </div>
      <div class="card">
        <h3 style="margin:0 0 8px;">新北捷運：各路線逐月總進站量（人次）</h3>
        <div class="chart-wrap sm"><canvas id="ntLineChart"></canvas></div>
      </div>
    </div>
    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
        <h3 style="margin:0;">新北捷運 各站運量明細表</h3>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <select id="ntLineSel" onchange="renderNtmetro()">
            <option value="LB" selected>LB 三鶯線（LB01–LB12）</option>
            <option value="V">V 淡海輕軌（V01–V28）</option>
            <option value="K">K 安坑輕軌（K01–K09）</option>
            <option value="Y">Y 環狀線（Y07–Y20）</option>
          </select>
          <select id="ntMonthSel" onchange="renderNtmetro()"></select>
        </div>
      </div>
      <div class="chart-wrap sm" style="margin-bottom:12px;"><canvas id="ntStBarChart"></canvas></div>
      <table><thead><tr><th>站號</th><th>站名</th><th>月進站人次</th><th>月出站人次</th><th>日均進站</th></tr></thead><tbody id="ntStBody"></tbody></table>
    </div>
  </section>

  <footer>資料來源：臺北市資料大平臺（臺北捷運各站分時進出量統計）｜ 地圖圖資：國土測繪中心 NLSC</footer>
</div>
<script>
const P = __PAYLOAD__;
const COLORS = ['#2563eb','#dc2626','#059669','#d97706','#7c3aed'];
let curTidal = 'am', curSt = '台北車站', curStDay = 'wk';
let cmpStations = ['台北車站', '板橋', '頂埔'].filter(s => P.stations.some(x => x.name === s));
let cmpMode = '24h';
let map, layer, charts = {};

(function(){ const s=localStorage.getItem('mrt_theme')||'light'; document.documentElement.setAttribute('data-theme',s); updateBtn(); })();
function toggleTheme(){ const n=document.documentElement.getAttribute('data-theme')==='dark'?'light':'dark'; document.documentElement.setAttribute('data-theme',n); localStorage.setItem('mrt_theme',n); updateBtn(); onRangeChange(); }
function updateBtn(){ document.getElementById('themeBtn').textContent=document.documentElement.getAttribute('data-theme')==='dark'?'☀️ 淺色':'🌙 深色'; }
function css(n){ return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
function fmt(n){ return Number(n||0).toLocaleString('en-US'); }
function destroy(k){ if(charts[k]){ charts[k].destroy(); charts[k]=null; } }
function scales(){ return {x:{ticks:{color:css('--muted')},grid:{color:css('--grid')}},y:{ticks:{color:css('--muted')},grid:{color:css('--grid')}}}; }

function getRangeYms(){
  let s = document.getElementById('startYm').value || P.months[0];
  let e = document.getElementById('endYm').value || P.months[P.months.length-1];
  if(s > e) [s, e] = [e, s];
  return P.months.filter(ym => ym >= s && ym <= e);
}
function setPreset(n){
  const ms = P.months;
  document.getElementById('startYm').value = n >= ms.length ? ms[0] : ms[Math.max(0, ms.length - n)];
  document.getElementById('endYm').value = ms[ms.length - 1];
  onRangeChange();
}
function aggStationTotals(yms){
  const mapSt = {};
  for(const st of P.stations) mapSt[st.name] = [0,0,0,0,0,0];
  for(const ym of yms){
    const obj = P.ym_st_tot[ym] || {};
    for(const [st, arr] of Object.entries(obj)){
      if(!mapSt[st]) continue;
      for(let i=0;i<6;i++) mapSt[st][i] += arr[i];
    }
  }
  return mapSt;
}
function aggStationHour(st, yms){
  const out = [Array(24).fill(0), Array(24).fill(0), Array(24).fill(0), Array(24).fill(0)];
  for(const ym of yms){
    const arr = (P.ym_st_hr[ym] || {})[st];
    if(!arr) continue;
    for(let t=0;t<4;t++) for(let h=0;h<24;h++) out[t][h] += arr[t][h];
  }
  return out;
}

function switchTab(t){
  document.querySelectorAll('.tabs button').forEach(b=>b.classList.toggle('active', b.dataset.tab===t));
  ['tidal','compare','od','trend','sanying'].forEach(id=>document.getElementById('tab-'+id).classList.toggle('hidden', id!==t));
  if(t==='tidal') setTimeout(()=>map.invalidateSize(), 100);
  if(t==='compare') renderCompare();
  if(t==='od') renderOd();
  if(t==='trend') renderTrend();
  if(t==='sanying') renderSanying();
}
function onRangeChange(){
  renderKpis(); renderMap(); selectStation(curSt);
  if(!document.getElementById('tab-compare').classList.contains('hidden')) renderCompare();
  if(!document.getElementById('tab-trend').classList.contains('hidden')) renderTrend();
  if(!document.getElementById('tab-sanying').classList.contains('hidden')) renderSanying();
}

function renderKpis(){
  const yms = getRangeYms();
  let totalTrips = 0, daysCount = 0;
  for(const ym of yms){
    const rows = P.ym_sys_daily[ym] || [];
    daysCount += rows.length;
    for(const r of rows) totalTrips += r[1];
  }
  const avgDay = Math.round(totalTrips / Math.max(1, daysCount));
  const stTot = aggStationTotals(yms);
  const topEntry = Object.entries(stTot).sort((a,b)=>(b[1][0]+b[1][1])-(a[1][0]+a[1][1]))[0];
  const topAmOut = Object.entries(stTot).sort((a,b)=>(a[1][2]-a[1][3])-(b[1][2]-b[1][3]))[0];

  document.getElementById('subTitle').textContent = `顯示區間：${yms[0]} ~ ${yms[yms.length-1]}（${yms.length} 個月 / ${daysCount} 天・${P.stations.length} 站）`;
  document.getElementById('kpiGrid').innerHTML = `
    <div class="kpi"><div class="lbl">區間總旅運人次</div><div class="val">${fmt(totalTrips)}</div><div class="note">日均 ${fmt(avgDay)} 人次</div></div>
    <div class="kpi"><div class="lbl">總運量最高車站</div><div class="val">${topEntry?topEntry[0]:'-'}</div><div class="note">${topEntry?fmt(topEntry[1][0]+topEntry[1][1])+' 進出人次':'-'}</div></div>
    <div class="kpi"><div class="lbl">早尖峰最大吸引站</div><div class="val" style="color:#dc2626">${topAmOut?topAmOut[0]:'-'}</div><div class="note">早尖峰淨出站最高（就業核心）</div></div>
    <div class="kpi"><div class="lbl">涵蓋車站數</div><div class="val">${P.stations.length}</div><div class="note">含板南／淡水／松山／中和／文湖／環狀</div></div>`;
}

function initMap(){
  map = L.map('map').setView([25.042, 121.525], 12);
  L.tileLayer('https://wmts.nlsc.gov.tw/wmts/EMAP/default/GoogleMapsCompatible/{z}/{y}/{x}',{attribution:'&copy; NLSC',maxZoom:18}).addTo(map);
  layer = L.layerGroup().addTo(map);
}
function setTidal(t){
  curTidal = t;
  document.querySelectorAll('.t-btn').forEach(b=>b.classList.toggle('active', b.dataset.t===t));
  renderMap();
}
function renderMap(){
  layer.clearLayers();
  const stTot = aggStationTotals(getRangeYms());
  const vals = P.stations.map(s => {
    const a = stTot[s.name] || [0,0,0,0,0,0];
    return curTidal==='am' ? a[2]+a[3] : curTidal==='pm' ? a[4]+a[5] : a[0]+a[1];
  });
  const maxV = Math.max(...vals, 1);
  P.stations.forEach((s, idx) => {
    const a = stTot[s.name] || [0,0,0,0,0,0];
    const val = vals[idx];
    const net = curTidal==='am' ? a[2]-a[3] : curTidal==='pm' ? a[4]-a[5] : a[0]-a[1];
    const color = curTidal==='tot' ? '#2563eb' : (net >= 0 ? '#2563eb' : '#dc2626');
    const r = Math.max(4, Math.min(20, 3.5 + Math.sqrt(val / maxV) * 16));
    L.circleMarker([s.lat, s.lon], { radius:r, color:'#fff', weight: s.name===curSt?2.5:1, fillColor:color, fillOpacity: s.name===curSt?0.95:0.78 })
      .bindTooltip(`${s.name}（${net>=0?'淨進':'淨出'} ${fmt(Math.abs(net))}）`)
      .on('click', () => selectStation(s.name))
      .addTo(layer);
  });
  renderTidalRanks(stTot);
}
let rankShowAllOut = false, rankShowAllIn = false;
function toggleRankAll(side){
  if(side==='out') rankShowAllOut = !rankShowAllOut; else rankShowAllIn = !rankShowAllIn;
  renderTidalRanks(aggStationTotals(getRangeYms()));
}
function renderTidalRanks(stTot){
  const label = curTidal==='am' ? '平日早尖峰' : curTidal==='pm' ? '平日晚尖峰' : '全日';
  const rows = P.stations.map(s => {
    const a = stTot[s.name] || [0,0,0,0,0,0];
    const net = curTidal==='am' ? a[2]-a[3] : curTidal==='pm' ? a[4]-a[5] : a[0]-a[1];
    const sum = curTidal==='am' ? a[2]+a[3] : curTidal==='pm' ? a[4]+a[5] : a[0]+a[1];
    return { name:s.name, net, sum };
  });
  const allOut = rows.filter(r => r.net < 0).sort((a,b) => a.net - b.net);
  const allIn = rows.filter(r => r.net > 0).sort((a,b) => b.net - a.net);
  const topOut = rankShowAllOut ? allOut : allOut.slice(0, 15);
  const topIn = rankShowAllIn ? allIn : allIn.slice(0, 15);
  document.getElementById('rankOutTitle').textContent = `🔴 ${label} 淨出站排行 ${rankShowAllOut?'全部 ('+allOut.length+' 站)':'Top 15'}（吸引核心）`;
  document.getElementById('rankInTitle').textContent = `🔵 ${label} 淨進站排行 ${rankShowAllIn?'全部 ('+allIn.length+' 站)':'Top 15'}（出發核心）`;
  document.getElementById('rankOutToggle').textContent = rankShowAllOut ? '收合 Top 15' : `顯示全部 (${allOut.length})`;
  document.getElementById('rankInToggle').textContent = rankShowAllIn ? '收合 Top 15' : `顯示全部 (${allIn.length})`;
  const rowHtml = (r, i, color) => `<tr style="cursor:pointer" onclick="selectStation('${r.name}');map.setView([${(P.stations.find(x=>x.name===r.name)||{}).lat||25.04},${(P.stations.find(x=>x.name===r.name)||{}).lon||121.52}],14);"><td>#${i+1}</td><td><b>${r.name}</b></td><td style="color:${color};font-weight:600">${fmt(Math.abs(r.net))}</td><td>${fmt(r.sum)}</td></tr>`;
  document.getElementById('rankOutBody').innerHTML = topOut.map((r,i) => rowHtml(r, i, '#dc2626')).join('');
  document.getElementById('rankInBody').innerHTML = topIn.map((r,i) => rowHtml(r, i, '#2563eb')).join('');
}
function setStDayMode(m){
  curStDay = m;
  document.getElementById('stDayWk').classList.toggle('active', m==='wk');
  document.getElementById('stDayWe').classList.toggle('active', m==='we');
  selectStation(curSt);
}
function selectStation(name){
  if(!P.stations.some(x => x.name === name)) name = P.stations[0].name;
  curSt = name;
  // Sync cascading line + station dropdown on the map panel
  const stLineSel = document.getElementById('stLineSel');
  const sel = document.getElementById('stSelect');
  if(stLineSel && sel){
    const curLine = (P.lines || []).find(l => l.id === stLineSel.value);
    if(!curLine || !curLine.stations.some(([c,n]) => n === name)){
      const found = (P.lines || []).find(l => l.stations.some(([c,n]) => n === name));
      if(found){ stLineSel.value = found.id; populateMapStations(); }
    }
    if(sel.value !== name) sel.value = name;
  }
  const yms = getRangeYms();
  const a = (aggStationTotals(yms))[name] || [0,0,0,0,0,0];
  document.getElementById('stMeta').textContent = `區間總進出 ${fmt(a[0]+a[1])} ｜ 早尖峰淨${(a[2]-a[3])>=0?'進':'出'} ${fmt(Math.abs(a[2]-a[3]))} ｜ 晚尖峰淨${(a[4]-a[5])>=0?'進':'出'} ${fmt(Math.abs(a[4]-a[5]))}`;
  const hr = aggStationHour(name, yms);
  const inData = curStDay==='wk' ? hr[0] : hr[2];
  const outData = curStDay==='wk' ? hr[1] : hr[3];
  destroy('st');
  charts.st = new Chart(document.getElementById('stChart'), {
    type:'line',
    data:{ labels:Array.from({length:24},(_,i)=>String(i).padStart(2,'0')), datasets:[
      { label:`進站（${curStDay==='wk'?'平日':'假日'}）`, data:inData, borderColor:'#2563eb', tension:0.25, pointRadius:0 },
      { label:`出站（${curStDay==='wk'?'平日':'假日'}）`, data:outData, borderColor:'#dc2626', tension:0.25, pointRadius:0 }
    ]},
    options:{ responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });
  const td = P.top_dest[name] || [];
  document.getElementById('stTopDest').innerHTML = `<b>從「${name}」出發前 5 大目的地（全期）：</b>` +
    (td.length ? `<ol style="margin:6px 0 0;padding-left:20px;">${td.map(x=>`<li>${x[0]}：<b>${fmt(x[1])}</b> 人次</li>`).join('')}</ol>` : '無資料');
}

/* TAB 2: 多站比較 */
function renderCmpPills(){
  document.getElementById('cmpPills').innerHTML = cmpStations.map((st,i)=>`<span class="pill" style="background:${COLORS[i%COLORS.length]}" onclick="removeCmpStation('${st}')">${st} ✕</span>`).join('');
}
function addCmpStation(){
  const st = document.getElementById('cmpAddSel').value;
  if(!st || cmpStations.includes(st) || cmpStations.length >= 5) return;
  cmpStations.push(st);
  renderCmpPills(); renderCompare();
}
function removeCmpStation(st){
  cmpStations = cmpStations.filter(x => x !== st);
  renderCmpPills(); renderCompare();
}
function setCmpMode(m){
  cmpMode = m;
  document.getElementById('cmpMode24').classList.toggle('active', m==='24h');
  document.getElementById('cmpModeMo').classList.toggle('active', m==='mo');
  document.getElementById('cmpDayType').style.display = m==='24h' ? 'inline-block' : 'none';
  renderCompare();
}
function renderCompare(){
  destroy('cmp');
  const metric = document.getElementById('cmpMetric').value;
  const dayType = document.getElementById('cmpDayType').value;
  const yms = getRangeYms();
  let labels = [], datasets = [];

  if(cmpMode === '24h'){
    labels = Array.from({length:24},(_,i)=>String(i).padStart(2,'0')+':00');
    datasets = cmpStations.map((st, i) => {
      const hr = aggStationHour(st, yms);
      const inA = dayType==='wk' ? hr[0] : hr[2];
      const outA = dayType==='wk' ? hr[1] : hr[3];
      const data = inA.map((v, idx) => metric==='in'?v : metric==='out'?outA[idx] : metric==='tot'?v+outA[idx] : v-outA[idx]);
      return { label:st, data, borderColor:COLORS[i%COLORS.length], tension:0.25, pointRadius:1 };
    });
  } else {
    labels = yms;
    datasets = cmpStations.map((st, i) => {
      const data = yms.map(ym => {
        const a = (P.ym_st_tot[ym] || {})[st] || [0,0,0,0,0,0];
        return metric==='in'?a[0] : metric==='out'?a[1] : metric==='tot'?a[0]+a[1] : a[0]-a[1];
      });
      return { label:st, data, borderColor:COLORS[i%COLORS.length], tension:0.2, pointRadius:3 };
    });
  }
  charts.cmp = new Chart(document.getElementById('cmpChart'), {
    type:'line', data:{ labels, datasets },
    options:{ responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{position:'bottom',labels:{color:css('--text')}}}, scales:scales() }
  });
}

function renderOd(){
  const col = Number(document.getElementById('odMode').value);
  const kw = document.getElementById('odSearch').value.trim();
  const rows = P.od_rows.filter(r => !kw || r[0].includes(kw) || r[1].includes(kw)).sort((a,b) => b[col]-a[col]).slice(0, 40);
  document.getElementById('odBody').innerHTML = rows.map((r,i)=>`<tr><td>#${i+1}</td><td><b>${r[0]}</b> → <b>${r[1]}</b></td><td>${fmt(r[col])}</td></tr>`).join('');
}
function renderTrend(){
  const yms = getRangeYms();
  const dDates=[], dVals=[], mVals=[], wk=Array(24).fill(0), we=Array(24).fill(0);
  for(const ym of yms){
    const rows = P.ym_sys_daily[ym] || [];
    let ms = 0;
    for(const r of rows){ dDates.push(r[0]); dVals.push(r[1]); ms += r[1]; }
    mVals.push(ms);
    const hr = P.ym_sys_hr[ym] || [Array(24).fill(0), Array(24).fill(0)];
    for(let h=0;h<24;h++){ wk[h]+=hr[0][h]; we[h]+=hr[1][h]; }
  }
  destroy('daily');
  charts.daily = new Chart(document.getElementById('dailyChart'), {
    type:'line', data:{ labels:dDates, datasets:[{ label:'全系統進站人次', data:dVals, borderColor:'#2563eb', pointRadius:0, tension:0.15 }] },
    options:{ responsive:true, maintainAspectRatio:false, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });
  destroy('monthly');
  charts.monthly = new Chart(document.getElementById('monthlyChart'), {
    type:'bar', data:{ labels:yms, datasets:[{ label:'月總運量', data:mVals, backgroundColor:'#2563eb99', borderRadius:4 }] },
    options:{ responsive:true, maintainAspectRatio:false, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });
  destroy('hrcmp');
  charts.hrcmp = new Chart(document.getElementById('hrCmpChart'), {
    type:'line', data:{ labels:Array.from({length:24},(_,i)=>String(i).padStart(2,'0')), datasets:[
      { label:'平日', data:wk, borderColor:'#2563eb', pointRadius:0, tension:0.25 },
      { label:'假日', data:we, borderColor:'#059669', pointRadius:0, tension:0.25 }
    ]},
    options:{ responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });
}
function renderSanying(){
  destroy('sanying');
  const yms = getRangeYms();
  const cols = {'頂埔':'#dc2626','永寧':'#2563eb','土城':'#059669'};
  charts.sanying = new Chart(document.getElementById('sanyingChart'), {
    type:'line',
    data:{ labels:yms, datasets:Object.keys(cols).map(st=>({ label:st, data:yms.map(ym=>((P.ym_st_tot[ym]||{})[st]||[0])[0]), borderColor:cols[st], tension:0.2 })) },
    options:{ responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });
  renderNtmetro();
}
function renderNtmetro(){
  const nt = P.ntmetro || { months:[], monthly:{} };
  if(!nt.months || !nt.months.length) return;
  const lineNames = { LB:'LB 三鶯線', V:'V 淡海輕軌', K:'K 安坑輕軌', Y:'Y 環狀線' };
  const lineColors = { LB:'#dc2626', V:'#059669', K:'#d97706', Y:'#7c3aed' };
  destroy('ntLine');
  charts.ntLine = new Chart(document.getElementById('ntLineChart'), {
    type:'line',
    data:{
      labels: nt.months,
      datasets: ['LB','Y','V','K'].map(lid => ({
        label: lineNames[lid],
        data: nt.months.map(ym => (((nt.monthly[ym]||{}).line_totals||{})[lid]||{}).in || null),
        borderColor: lineColors[lid], tension:0.2, spanGaps:false
      }))
    },
    options:{ responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });

  const lid = document.getElementById('ntLineSel').value;
  const ym = document.getElementById('ntMonthSel').value || nt.months[nt.months.length-1];
  const stMap = ((nt.monthly[ym]||{}).stations) || {};
  const list = Object.values(stMap).filter(s => s.line === lid).sort((a,b) => a.code.localeCompare(b.code, undefined, {numeric:true}));
  destroy('ntStBar');
  charts.ntStBar = new Chart(document.getElementById('ntStBarChart'), {
    type:'bar',
    data:{ labels:list.map(s=>s.code+' '+s.name), datasets:[
      { label:`${ym} 進站`, data:list.map(s=>s.in), backgroundColor:'#2563eb99', borderRadius:3 },
      { label:`${ym} 出站`, data:list.map(s=>s.out), backgroundColor:'#dc262699', borderRadius:3 }
    ]},
    options:{ responsive:true, maintainAspectRatio:false, interaction:{mode:'index',intersect:false}, plugins:{legend:{labels:{color:css('--text')}}}, scales:scales() }
  });
  document.getElementById('ntStBody').innerHTML = list.length
    ? list.map(s=>`<tr><td><b>${s.code}</b></td><td>${s.name}</td><td>${fmt(s.in)}</td><td>${fmt(s.out)}</td><td>${fmt(Math.round(s.in/Math.max(1,s.days)))}</td></tr>`).join('')
    : `<tr><td colspan="5" style="text-align:center;color:var(--muted);">（${ym} 尚無 ${lineNames[lid]} 資料 — 例：三鶯線自 2026-07 起有完整月報）</td></tr>`;
}

function initControls(){
  const ymOpts = P.months.map(ym => `<option value="${ym}">${ym}</option>`).join('');
  document.getElementById('startYm').innerHTML = ymOpts;
  document.getElementById('endYm').innerHTML = ymOpts;
  document.getElementById('startYm').value = P.months[0];
  document.getElementById('endYm').value = P.months[P.months.length - 1];

  const lineOpts = (P.lines || []).map(l => `<option value="${l.id}">${l.name}</option>`).join('');
  document.getElementById('stLineSel').innerHTML = lineOpts;
  document.getElementById('cmpLineSel').innerHTML = lineOpts;
  populateMapStations();
  populateCmpStations();
  renderCmpPills();

  const nt = P.ntmetro || { months:[] };
  if(nt.months && nt.months.length){
    document.getElementById('ntMonthSel').innerHTML = nt.months.slice().reverse().map(ym => `<option value="${ym}">${ym}</option>`).join('');
  }
}
function populateMapStations(){
  const lid = document.getElementById('stLineSel').value;
  const line = (P.lines || []).find(l => l.id === lid) || (P.lines || [])[0];
  if(!line) return;
  const avail = new Set(P.stations.map(s => s.name));
  document.getElementById('stSelect').innerHTML = line.stations
    .filter(([code, name]) => avail.has(name))
    .map(([code, name]) => `<option value="${name}">${code} ${name}</option>`)
    .join('');
}
function populateCmpStations(){
  const lid = document.getElementById('cmpLineSel').value;
  const line = (P.lines || []).find(l => l.id === lid) || (P.lines || [])[0];
  if(!line) return;
  const avail = new Set(P.stations.map(s => s.name));
  document.getElementById('cmpAddSel').innerHTML = line.stations
    .filter(([code, name]) => avail.has(name))
    .map(([code, name]) => `<option value="${name}">${code} ${name}</option>`)
    .join('');
}

initControls(); initMap(); onRangeChange();
</script>
</body>
</html>
"""


def main() -> int:
    payload = build_payload(Path("data/monthly"))
    html = HTML_TEMPLATE.replace("__PAYLOAD__", json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    Path("data").mkdir(exist_ok=True)
    Path("docs").mkdir(exist_ok=True)
    Path("data/dashboard.html").write_text(html, encoding="utf-8")
    Path("docs/index.html").write_text(html, encoding="utf-8")
    print(f"[OK] data/dashboard.html & docs/index.html ({len(html)/1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
