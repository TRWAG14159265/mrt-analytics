# 雙北捷運深度分析儀表板（MRT Analytics）

整合 **臺北市資料大平臺（`data.taipei`）** 與 **新北捷運** 統計資料，提供四合一深度分析：
1. **🗺️ 通勤潮汐地圖（NLSC）**：平日早尖峰（07–09）vs. 晚尖峰（17–19）各站「進站 − 出站」紅藍氣泡圖。
2. **🔀 OD 起訖走廊排行**：A 站 → B 站熱門通勤路線（支援早／晚尖峰／假日切換與車站關鍵字搜尋）。
3. **📈 趨勢與平日／假日對比**：逐日總運量、月度運量、全系統 24 小時進出站曲線。
4. **🚇 頂埔 × 三鶯線觀察站**：追蹤 2026-06-30 三鶯線通車前後，頂埔（BL01）與永寧（BL02）的逐月進出站與尖峰變化。

## 快速開始

```powershell
cd C:\Users\William\.gemini\antigravity\scratch\mrt-analytics

# 1. 抓取近 12 個月北捷逐時 OD 並壓縮存成 Parquet（支援中斷續抓）
python fetch_mrt_od.py --start 2025-12 --end 2026-11

# 2. 產生互動儀表板（同步輸出 data\dashboard.html 與 docs\index.html）
python build_dashboard.py
```

之後想往前補資料只要執行例如：
```powershell
python fetch_mrt_od.py --start 2024-01 --end 2025-11
python build_dashboard.py
```
