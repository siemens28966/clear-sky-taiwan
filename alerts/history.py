"""把每次執行的預報與實況追加到 CSV，之後用來比對「原先預報」和「實際狀況」。

一個月兩個檔：
  forecast-YYYY-MM.csv  每個地點、每個還沒結束的夜晚，當下各來源的預報雲量與判定
  observed-YYYY-MM.csv  每個地點當下的實況（衛星、測站、相機星星數），並附上「這一小時」各來源的預報雲量
雲量、比例都是百分比；空白代表當下沒有資料。
"""
import csv
from pathlib import Path

# 欄位固定；改欄位時要換檔名，不然同一個檔案裡前後對不起來
MODELS = ("ECMWF", "GFS", "ICON", "JMA", "7Timer", "CWA", "Windy-GFS")
FORECAST_COLS = ("執行時間", "地點", "夜晚", "幾小時後開始", "暗夜時數", "預報晴朗", "一致度", "來源數", "即時否決",
                 *(f"{m}雲量" for m in MODELS))
OBSERVED_COLS = ("執行時間", "地點", "天色夠暗", "月亮在地平線上", "月相照明", "衛星時間", "衛星冷雲比例",
                 "測站天氣", "相機", "相機代用", "相機判定", "星星數", "相機說明",
                 *(f"{m}本小時雲量" for m in MODELS))


def _append(path, cols, rows):
    new = not path.exists()
    # utf-8-sig：新檔開頭加 BOM，Excel 打開中文才不會亂碼
    with path.open("a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(cols)
        w.writerows(rows)


def _pct(v):
    return "" if v is None else round(v)


def record(outdir, now, site, groups, results, details, sky):
    """details：live_checks 的第三個回傳值（可為 None）；sky：(太陽仰角, 月亮仰角, 月相照明 0–1)。"""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y-%m-%d %H:%M")

    rows = []
    for r in results:
        mean = {name: p["mean"] for per in r["groups"].values() for name, p in per.items()}
        lead = max(0.0, (r["hours"][0]["t"] - now).total_seconds() / 3600)
        rows.append((stamp, site["name"], r["label"].isoformat(), round(lead, 1), len(r["hours"]), int(r["pass"]),
                     round(r["score"] * 100), r["n_groups"], r.get("veto") or "",
                     *(_pct(mean.get(m)) for m in MODELS)))
    _append(outdir / f"forecast-{now:%Y-%m}.csv", FORECAST_COLS, rows)

    details = details or {}
    sat = details.get("sat") or {}
    sat_time = f"{sat['time']:%H:%M}" if sat.get("ok") else ""
    sat_frac = round(sat["frac"] * 100) if sat.get("ok") else ""
    obs = "；".join(f"{o['weather'] or '暫無'}" for o in details.get("obs", []) if o.get("ok"))
    cams = [(c["cam"], c["res"]) for c in details.get("cams", []) if c["res"] is not None]
    cam, res = cams[0] if cams else ({}, {})
    hour = now.replace(minute=0, second=0, microsecond=0)
    series = {name: s for g in groups.values() for name, s in g.items()}
    sun_alt, moon_alt, illum = sky
    _append(outdir / f"observed-{now:%Y-%m}.csv", OBSERVED_COLS, [(
        stamp, site["name"], int(sun_alt < -12), int(moon_alt > -0.5), round(illum * 100), sat_time, sat_frac, obs,
        cam.get("label", ""), int(bool(cam.get("proxy"))) if cam else "",
        res.get("state", "無法判定") if cam else "", res.get("stars", ""), res.get("note") or res.get("why", ""),
        *(_pct(series.get(m, {}).get(hour)) for m in MODELS))])

    readme = outdir / "README.md"
    if not readme.exists():
        readme.write_text("# 預報與實況紀錄\n\n由 clear-sky-taiwan 每次執行時自動追加，欄位說明見 main 分支的 "
                          "`alerts/history.py` 和 `alerts/README.md`。\n", encoding="utf-8")
