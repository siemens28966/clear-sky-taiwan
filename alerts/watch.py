#!/usr/bin/env python3
"""天氣監測：特定拍攝地點的夜晚預報晴朗時，用 ntfy 推播到手機。

用法：
  python alerts/watch.py --dry-run        只印出評估結果，不推播、不記錄
  python alerts/watch.py --test-notify    送一則測試通知（確認手機收得到）
  python alerts/watch.py                  正式執行（排程每 1–3 小時跑一次）
  python alerts/watch.py --force          忽略「同一晚只通知一次」的記錄

環境變數：
  NTFY_TOPIC     必填（正式推播時）。ntfy 主題名稱，等於密碼，要夠長夠隨機。
  CWA_API_KEY    選填。中央氣象署開放資料授權碼；沒設就略過 CWA。
  WINDY_API_KEY  選填。Windy Point Forecast API key；沒設就略過 Windy。
  STATE_FILE     選填。記錄已通知過的檔案路徑，預設 alerts/state.json。
"""
import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

import history  # 預報與實況紀錄（同資料夾的 history.py）
import live  # 即時影像：衛星與攝影機（同資料夾的 live.py）

TZ = timezone(timedelta(hours=8))  # 台灣固定 UTC+8，不用 zoneinfo（Windows 可能沒裝 tzdata）
HERE = Path(__file__).resolve().parent
HOUR = timedelta(hours=1)

# ---------------------------------------------------------------- 天文（低精度，誤差約數分鐘）

D2R = math.pi / 180


def _norm(a):
    return a % 360


def _jd(dt):
    return dt.timestamp() / 86400 + 2440587.5


def _ecl_to_eq(lon, lat, eps):
    x = math.cos(lat * D2R) * math.cos(lon * D2R)
    y = math.cos(eps * D2R) * math.cos(lat * D2R) * math.sin(lon * D2R) - math.sin(eps * D2R) * math.sin(lat * D2R)
    z = math.sin(eps * D2R) * math.cos(lat * D2R) * math.sin(lon * D2R) + math.cos(eps * D2R) * math.sin(lat * D2R)
    return _norm(math.atan2(y, x) / D2R), math.asin(z) / D2R


def _sun(J):
    n = J - 2451545
    L = _norm(280.460 + 0.9856474 * n)
    g = _norm(357.528 + 0.9856003 * n)
    lon = _norm(L + 1.915 * math.sin(g * D2R) + 0.020 * math.sin(2 * g * D2R))
    ra, dec = _ecl_to_eq(lon, 0, 23.439 - 0.0000004 * n)
    return lon, ra, dec


def _moon(J):
    T = (J - 2451545) / 36525
    s = lambda a: math.sin(a * D2R)
    c = lambda a: math.cos(a * D2R)
    lon = _norm(218.32 + 481267.883 * T + 6.29 * s(134.9 + 477198.85 * T) - 1.27 * s(259.2 - 413335.38 * T)
                + 0.66 * s(235.7 + 890534.23 * T) + 0.21 * s(269.9 + 954397.70 * T)
                - 0.19 * s(357.5 + 35999.05 * T) - 0.11 * s(186.6 + 966404.05 * T))
    lat = (5.13 * s(93.3 + 483202.03 * T) + 0.28 * s(228.2 + 960400.87 * T)
           - 0.28 * s(318.3 + 6003.18 * T) - 0.17 * s(217.6 - 407332.20 * T))
    par = (0.9508 + 0.0518 * c(134.9 + 477198.85 * T) + 0.0095 * c(259.2 - 413335.38 * T)
           + 0.0078 * c(235.7 + 890534.23 * T) + 0.0028 * c(269.9 + 954397.70 * T))
    ra, dec = _ecl_to_eq(lon, lat, 23.439 - 0.0130 * T)
    return lon, ra, dec, par


def _alt(ra, dec, lst, lat):
    return math.asin(math.sin(dec * D2R) * math.sin(lat * D2R)
                     + math.cos(dec * D2R) * math.cos(lat * D2R) * math.cos((lst - ra) * D2R)) / D2R


def sky_at(dt, lat, lon):
    """回傳 (太陽仰角, 月亮仰角, 月亮照明比例 0–1)。月亮仰角含視差修正。"""
    J = _jd(dt)
    lst = _norm(280.46061837 + 360.98564736629 * (J - 2451545) + lon)
    slon, sra, sdec = _sun(J)
    mlon, mra, mdec, par = _moon(J)
    sun_alt = _alt(sra, sdec, lst, lat)
    moon_alt = _alt(mra, mdec, lst, lat) - par * math.cos(_alt(mra, mdec, lst, lat) * D2R)
    illum = (1 - math.cos((mlon - slon) * D2R)) / 2
    return sun_alt, moon_alt, illum


# ---------------------------------------------------------------- 資料來源
# 每個來源回傳 {群組名: {序列名: {整點起始時間(台灣時區): 有效雲量 %}}}
# 群組 = 一個獨立的資料來源（Open-Meteo、7Timer、CWA、Windy）；同群組內的多個模型各自一條序列。

def http_json(method, url, **kw):
    last = None
    for attempt in range(3):
        try:
            r = requests.request(method, url, timeout=30, **kw)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (attempt + 1))  # GitHub Actions 的出口 IP 是共用的，免費 API 偶爾會逾時或限流，稍等再試
    raise last


def eff_cloud(total, low, mid, high, low_w):
    """有效雲量：高山站的低雲在腳下（雲海），權重壓低；中高雲照算。"""
    if low is None and low_w >= 0.5 and total is not None:
        return total  # 低雲對這個地點很重要，但沒有低雲分層資料：用總雲量，不要低估
    parts = [mid, high, None if low is None else low * low_w]
    parts = [p for p in parts if p is not None]
    if not parts:
        return total  # 沒有分層資料（較遠的預報常如此）就用總雲量；total 也是 None 時回傳 None，呼叫端會略過
    return max(parts)


def fill(series, start, end, val):
    t = start.replace(minute=0, second=0, microsecond=0)
    while t < end:
        series[t] = val
        t += HOUR


MODEL_LABEL = {"ecmwf_ifs025": "ECMWF", "gfs_seamless": "GFS", "icon_seamless": "ICON", "jma_seamless": "JMA"}


_OM_HOURLY = {}  # 站名 → Open-Meteo 逐時資料（prefetch_open_meteo 一次抓完所有地點）


def prefetch_open_meteo(sites, models, days=9):
    """所有地點合併成一次請求。GitHub Actions 的出口 IP 是共用的，免費 API 對單一 IP 有限額，
    每個地點各打一次很容易被限流或逾時。"""
    d = http_json("GET", "https://api.open-meteo.com/v1/forecast", params={
        "latitude": ",".join(str(s["lat"]) for s in sites), "longitude": ",".join(str(s["lon"]) for s in sites),
        "hourly": "cloud_cover,cloud_cover_low,cloud_cover_mid,cloud_cover_high",
        "models": ",".join(models), "timezone": "Asia/Taipei", "forecast_days": days})
    for site, one in zip(sites, d if isinstance(d, list) else [d]):
        _OM_HOURLY[site["name"]] = one["hourly"]


def src_open_meteo(site, cfg):
    models = cfg["models"]
    h = _OM_HOURLY.get(site["name"])
    if h is None:  # 沒預抓到（或預抓失敗）就單獨抓這個地點
        prefetch_open_meteo([site], models, cfg.get("forecast_days", 9))
        h = _OM_HOURLY[site["name"]]
    times = [datetime.fromisoformat(t).replace(tzinfo=TZ) for t in h["time"]]
    out = {}
    for m in models:
        get = lambda k: h.get(f"{k}_{m}")  # noqa: E731
        tot, low, mid, high = get("cloud_cover"), get("cloud_cover_low"), get("cloud_cover_mid"), get("cloud_cover_high")
        if not tot:
            continue
        s = {}
        for i, t in enumerate(times):
            v = eff_cloud(tot[i], (low or [None] * len(times))[i], (mid or [None] * len(times))[i],
                          (high or [None] * len(times))[i], site["low_cloud_weight"])
            if v is not None:
                s[t] = v
        if s:
            out[MODEL_LABEL.get(m, m)] = s
    return {"Open-Meteo": out}


SEVEN_TIMER_PCT = {1: 3, 2: 13, 3: 25, 4: 38, 5: 50, 6: 63, 7: 75, 8: 88, 9: 97}


def src_seven_timer(site, cfg):
    d = http_json("GET", "http://www.7timer.info/bin/astro.php", params={
        "lon": site["lon"], "lat": site["lat"], "ac": 0, "unit": "metric", "output": "json", "tzshift": 0})
    init = datetime.strptime(d["init"], "%Y%m%d%H").replace(tzinfo=timezone.utc)
    s = {}
    for p in d["dataseries"]:
        t = (init + timedelta(hours=p["timepoint"])).astimezone(TZ)
        v = SEVEN_TIMER_PCT.get(p["cloudcover"])
        if v is None:
            continue
        fill(s, t - timedelta(hours=1, minutes=30), t + timedelta(hours=1, minutes=30), v)  # 3 小時一格
    return {"7Timer": {"7Timer": s}}


def cwa_wx_to_pct(text):
    if any(k in text for k in ("雨", "雪", "雷", "霧")):
        return 100
    for key, v in (("多雲時陰", 80), ("陰", 90), ("多雲時晴", 35), ("晴時多雲", 20), ("多雲", 60), ("晴", 5)):
        if key in text:
            return v
    return 70


def src_cwa(site, cfg):
    key = os.environ.get("CWA_API_KEY")
    town = cfg["townships"].get(site["name"])
    if not key or not town:
        return {}
    d = http_json("GET", f"https://opendata.cwa.gov.tw/api/v1/rest/datastore/{cfg['dataset']}",
                  params={"Authorization": key, "LocationName": town, "ElementName": "天氣現象", "format": "JSON"})
    s = {}
    for block in d["records"]["Locations"]:
        for loc in block["Location"]:
            if loc["LocationName"] != town:
                continue
            for el in loc["WeatherElement"]:
                for tm in el["Time"]:
                    start = datetime.fromisoformat(tm.get("StartTime") or tm["DataTime"]).astimezone(TZ)
                    end = datetime.fromisoformat(tm["EndTime"]).astimezone(TZ) if tm.get("EndTime") else start + timedelta(hours=3)
                    fill(s, start, end, cwa_wx_to_pct(tm["ElementValue"][0].get("Weather", "")))
    return {"CWA": {"CWA": s}} if s else {}


def src_windy(site, cfg):
    key = os.environ.get("WINDY_API_KEY")
    if not key:
        return {}
    out = {}
    for model in cfg["models"]:
        d = http_json("POST", "https://api.windy.com/api/point-forecast/v2", json={
            "lat": site["lat"], "lon": site["lon"], "model": model, "key": key,
            "parameters": ["lclouds", "mclouds", "hclouds"], "levels": ["surface"]})
        s = {}
        for i, ms in enumerate(d["ts"]):
            t = datetime.fromtimestamp(ms / 1000, TZ).replace(minute=0, second=0, microsecond=0)
            v = eff_cloud(None, d["lclouds-surface"][i], d["mclouds-surface"][i], d["hclouds-surface"][i],
                          site["low_cloud_weight"])
            fill(s, t - timedelta(hours=1), t + timedelta(hours=2), v)  # 3 小時一格
        out[f"Windy-{model.upper()}"] = s
    return {"Windy": out} if out else {}


SOURCES = {"open_meteo": src_open_meteo, "seven_timer": src_seven_timer, "cwa": src_cwa, "windy": src_windy}

# ---------------------------------------------------------------- 評估


def dark_nights(site, now, horizon_h):
    """找出天文暗夜（太陽仰角 < -18°），依「傍晚日期」分成一晚一晚。
    開始時間落在未來 horizon_h 小時內的夜晚都納入，而且一律取「整晚」，不會只看被窗口切掉的前幾個小時
    （否則一晚剛進入窗口時，只憑開頭 2 小時就可能發出通知）。已經開始的夜晚只取還沒過去的部分。"""
    nights = {}
    t = now.replace(minute=0, second=0, microsecond=0)
    end = now + timedelta(hours=horizon_h)
    while t < end + timedelta(hours=16):  # 多掃 16 小時，涵蓋最後一晚的後半夜
        mid = t + timedelta(minutes=30)
        if mid > now:
            sun_alt, moon_alt, illum = sky_at(mid, site["lat"], site["lon"])
            if sun_alt < -18:
                label = (mid - timedelta(hours=12)).date()
                nights.setdefault(label, []).append({"t": t, "moon_up": moon_alt > -0.5, "illum": illum})
        t += HOUR
    return {k: v for k, v in nights.items() if v[0]["t"] < end}


def evaluate(site, nights, groups, conf):
    results = []
    for label, hrs in sorted(nights.items()):
        if len(hrs) < 2:
            continue
        need = min(conf["min_clear_hours"], len(hrs))
        gres = {}
        for gname, series in groups.items():
            per = {}
            for sname, s in series.items():
                vals = [s[h["t"]] for h in hrs if h["t"] in s]
                if len(vals) < 0.6 * len(hrs):
                    continue
                clear_h = sum(v <= conf["clear_cloud_pct"] for v in vals)
                per[sname] = {"mean": sum(vals) / len(vals), "clear_h": clear_h, "ok": clear_h >= need}
            if per:
                gres[gname] = per
        # 群組分數：群組內「判定晴朗」的序列比例；再對各群組取平均，避免模型多的來源灌票
        gscore = {g: sum(p["ok"] for p in per.values()) / len(per) for g, per in gres.items()}
        score = sum(gscore.values()) / len(gscore) if gscore else 0
        moonless = [h for h in hrs if not h["moon_up"]]
        results.append({
            "label": label, "hours": hrs, "groups": gres, "gscore": gscore, "score": score,
            "n_groups": len(gscore), "moonless": len(moonless),
            "illum": sum(h["illum"] for h in hrs) / len(hrs),
            "pass": len(gscore) >= conf["min_sources"] and score >= conf["min_vote_ratio"],
        })
    return results


def moon_text(r):
    il = round(r["illum"] * 100)
    if r["moonless"] >= len(r["hours"]):
        return f"月亮全夜在地平線下（月相照明約 {il}%）"
    return f"無月光 {r['moonless']} 小時／暗夜 {len(r['hours'])} 小時（月相照明約 {il}%）"


KIND_TEXT = {"clear": "晴朗", "clear_again": "再次轉晴", "worse": "狀況轉差", "cam_clear": "實拍晴朗"}
KIND_TITLE = {"clear": "預報晴朗", "clear_again": "再次轉晴", "worse": "狀況轉差", "cam_clear": "實拍晴朗"}
KIND_ICON = {"clear": "🌌", "clear_again": "🌌", "worse": "⚠️", "cam_clear": "🌌"}


def prev_entry(v):
    """讀取上次通知的記錄。舊格式只存時間字串（代表當時通知的是晴朗）。"""
    if v is None:
        return None
    if isinstance(v, str):
        return {"status": "clear", "time": v, "count": 1}
    return v


def decide(r, veto, prev, conf, force=False):
    """比對『上次通知時的狀態』與『現在的狀態』，回傳 (通知種類或 None, 原因)。
    狀態只有兩種：clear（預報晴朗且即時資料沒有反對）／bad（其他）。
      沒通知過 → 現在 clear：通知晴朗；現在 bad：不吵你
      上次 clear → 現在 bad：通知轉差；現在 clear：不重複
      上次 bad  → 現在 clear：通知再次轉晴
    防呆：資料不足（來源失敗）不算轉差；預報剛好壓在門檻上來回跳動時，要明顯變差才算；每晚最多通知幾次。"""
    clear = r["pass"] and not veto
    last = None if (force or prev is None) else prev["status"]
    if prev and prev["count"] >= conf.get("max_notifications_per_night", 6) and not force:
        return None, None
    if clear:
        return (None, None) if last == "clear" else (("clear" if last is None else "clear_again"), None)
    if last != "clear":
        return None, None
    if veto:
        return "worse", veto
    if r["n_groups"] < conf["min_sources"]:
        return None, None  # 預報來源暫時抓不到，不是真的變差
    if r["score"] > conf["min_vote_ratio"] - 0.2:
        return None, None  # 只是在門檻附近跳動
    return "worse", "多數預報來源改判雲量偏多"


def camera_clear(details):
    """回傳目前判定晴朗的相機結果，沒有就 None。天還沒黑時相機不會判定晴朗。"""
    for c in (details or {}).get("cams", []):
        res = c["res"]
        if res and res.get("ok") and res.get("state") == "clear":
            return res
    return None


def decide_with_camera(r, veto, cam, prev, conf, force=False):
    """相機實拍優先於預報。cam 只在「今晚」且相機看到晴朗時有值：
      每地點每晚第一次看到 → 通知「實拍晴朗」（預報通知過也照發）；先前轉差後又看到 → 再次轉晴。
      看過實拍晴朗之後，預報單獨改判不算轉差，要即時資料（相機雲多、衛星、測站）否決才算。"""
    if prev and not force and prev["count"] >= conf.get("max_notifications_per_night", 6):
        return None, None
    if cam:
        if force or not (prev and prev.get("cam")):
            return "cam_clear", None
        return ("clear_again" if prev["status"] == "bad" else None), None
    if prev and prev.get("cam") and not r["pass"] and not veto and not force:
        return None, None
    return decide(r, veto, prev, conf, force)


def confirm_change(state, key, prev, kind, now, conf, force=False):
    """狀態變化（轉差／再次轉晴）要連續 confirm_checks 次檢查都成立才通知，避免星星數、雲量在門檻附近來回跳動。
    第一次看到只記在 state 的 cand 欄位；中間斷掉（又變回原狀態）或隔太久就重算。首次的「預報晴朗」不用等。"""
    need = 1 if force else conf.get("confirm_checks", 2)
    if prev is None or need <= 1:
        return kind
    if kind in (None, "clear", "cam_clear"):
        for k in ("cand", "cand_n", "cand_t"):
            prev.pop(k, None)
        state[key] = prev
        return kind
    fresh = prev.get("cand_t") and (now - datetime.fromisoformat(prev["cand_t"])) <= timedelta(minutes=conf.get("confirm_window_min", 100))
    n = prev.get("cand_n", 0) + 1 if (prev.get("cand") == kind and fresh) else 1
    prev.update(cand=kind, cand_n=n, cand_t=now.isoformat(timespec="minutes"))
    state[key] = prev
    return kind if n >= need else None


def build_message(site, r, kind="clear"):
    h0, h1 = r["hours"][0]["t"], r["hours"][-1]["t"] + HOUR
    lines = []
    if kind == "worse":
        lines += [f"原因：{r.get('why_bad')}", "先前通知過這晚晴朗，現況已經不同。", ""]
    elif kind == "cam_clear":
        cam = r["cam"]
        proxy = f"（代用影像，非{site['name']}本地）" if cam.get("proxy") else ""
        lines.append(f"{cam['checked_at']:%H:%M} {cam['label']}相機拍到晴朗星空{proxy}：{cam['note']}")
        if r.get("veto"):
            lines.append(f"注意：{r['veto']}")
        if not r["pass"]:
            lines.append("注意：預報原本不看好這一晚")
        lines.append("")
    elif kind == "clear_again":
        lines += ["先前通知後曾轉差，現在又轉晴。", ""]
    lines += [f"{r['label']:%m/%d} 夜 天文暗夜 {h0:%H:%M}–{h1:%H:%M}（{len(r['hours'])} 小時）",
             f"各來源一致度 {round(r['score'] * 100)}%（{r['n_groups']} 個來源）", moon_text(r), ""]
    for g, per in r["groups"].items():
        lines.append(" ".join(f"{n} {round(p['mean'])}%{'✓' if p['ok'] else '✗'}" for n, p in per.items()))
    lines.append("")
    lines.append(f"（雲量為暗夜平均；✓ = 至少 {CONF['min_clear_hours']} 小時雲量 ≤ {CONF['clear_cloud_pct']}%）")
    if r.get("live"):
        lines.append("")
        lines.append("即時影像：")
        lines.extend(r["live"])
    return "\n".join(lines)


def live_checks(site, conf, now):
    """跑即時檢查，回傳 (veto 原因或 None, 要附在通知裡的說明行 list, 給儀表板用的 details)。"""
    lc = conf.get("live", {})
    notes, veto = [], None
    details = {"sat": None, "obs": [], "cams": []}
    if lc.get("satellite"):
        try:
            ta = live.air_temp(site)
            s = live.satellite_check(site, ta, cold_margin=site.get("sat_cold_margin", lc.get("cold_margin", 6.0)))
        except Exception as e:  # noqa: BLE001
            s = {"ok": False, "why": str(e)}
        details["sat"] = s
        if not s["ok"]:
            print(f"  [衛星] 無法判斷：{s['why']}")
        else:
            desc = (f"衛星 {s['time']:%H:%M}（{s['age_min']} 分鐘前）：周圍約 10 公里 {round(s['frac'] * 100)}% 的範圍"
                    f"有比氣溫（{s['air']:.0f}°C）冷 {lc.get('cold_margin', 6):.0f}°C 以上的雲頂，最冷 {s['min_bt']:.0f}°C")
            print(f"  [衛星] {desc}")
            if s["cloudy"]:
                veto = "衛星顯示目前有中高雲"
            else:
                notes.append(f"衛星 {s['time']:%H:%M}：目前未見中高雲（看不到貼地低雲，只供參考）")
    if lc.get("obs") and site.get("obs"):
        try:
            details["obs"] = live.obs_check(site, site["obs"])
            for o in details["obs"]:
                if not o["ok"]:
                    print(f"  [氣象署測站] {o['why']}")
                    continue
                print(f"  [氣象署測站] {o['text']}")
                notes.append(f"氣象署 {o['text']}")
                if o["bad"]:
                    veto = veto or f"氣象署測站目前回報「{o['weather']}」"
        except Exception as e:  # noqa: BLE001
            details["obs"] = [{"ok": False, "why": str(e)}]
            print(f"  [氣象署測站] 失敗：{e}")
    dark = sky_at(now, site["lat"], site["lon"])[0] < -12  # 太陽低於 -12°（航海曙暮光結束）才算夠黑
    for cam in site.get("webcams", []):
        try:
            w = live.webcam_check(cam, dark=dark)
        except Exception as e:  # noqa: BLE001
            print(f"  [攝影機 {cam.get('label')}] 失敗：{e}")
            details["cams"].append({"cam": cam, "res": {"ok": False, "why": str(e)}})
            continue
        details["cams"].append({"cam": cam, "res": w})
        if w is None:
            continue
        if not w["ok"]:
            print(f"  [攝影機 {cam.get('label')}] {w['why']}")
            continue
        tag = f"{w['label']}攝影機" + (f"（代用影像，非{site['name']}本地）" if w["proxy"] else "")
        pct = f" {w['cloud_pct']}%" if w.get("cloud_pct") is not None else ""
        print(f"  [攝影機] {tag}：{w['state']}{pct} {w.get('note', '')}")
        notes.append(f"{tag}：{w['state']}，{w.get('note', '')}")
        if w["state"] in ("overcast", "fog") or (w.get("cloud_pct") or 0) >= 70:
            veto = veto or f"{w['label']}攝影機顯示滿天雲或霧"
    return veto, notes, details


# ---------------------------------------------------------------- 推播與記錄


def ntfy_send(server, topic, title, message, priority=3, tags=("stars",)):
    # 用 JSON 發佈，標題和內文才能放中文
    r = requests.post(server, json={"topic": topic, "title": title, "message": message,
                                    "priority": priority, "tags": list(tags)}, timeout=30)
    r.raise_for_status()


def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(path, state):
    Path(path).write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    global CONF
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(HERE / "config.json"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    ap.add_argument("--dashboard", nargs="?", const=str(HERE / "dashboard"), metavar="DIR",
                    help="額外產生儀表板網頁（預設輸出到 alerts/dashboard/）")
    ap.add_argument("--history", metavar="DIR", help="把這次的預報與實況追加到 DIR 裡的 CSV（--dry-run 時也會寫）")
    args = ap.parse_args()

    env_file = HERE / ".env"  # 本機用：放 NTFY_TOPIC=... 等，已加入 .gitignore；已有的環境變數優先
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

    CONF = conf = json.loads(Path(args.config).read_text(encoding="utf-8"))
    topic = os.environ.get("NTFY_TOPIC", "").strip()

    if args.test_notify:
        if not topic:
            sys.exit("請先設定環境變數 NTFY_TOPIC")
        ntfy_send(conf["ntfy_server"], topic, "星空通知測試", "收到這則表示通知設定成功 ✨")
        print("已送出測試通知")
        return

    now = datetime.now(TZ)
    state_path = os.environ.get("STATE_FILE") or str(HERE / "state.json")
    state = load_state(state_path)
    sent = 0
    pending = []
    report = []  # 給儀表板用：每個地點的完整結果

    live.resolve_youtube(conf)  # 直播重開過的相機，先換成現在的影片 ID

    om = conf["sources"].get("open_meteo", {})
    if om.get("enabled"):
        try:
            prefetch_open_meteo(conf["sites"], om["models"], om.get("forecast_days", 9))
        except Exception as e:  # noqa: BLE001 — 失敗就讓各地點稍後各自再試
            print(f"[警告] Open-Meteo 批次請求失敗，改為逐站請求：{e}")
    if conf.get("live", {}).get("satellite"):
        live.prefetch_air_temps(conf["sites"])

    for site in conf["sites"]:
        print(f"== {site['name']} ==")
        groups = {}
        for sname, scfg in conf["sources"].items():
            if not scfg.get("enabled"):
                continue
            try:
                got = SOURCES[sname](site, scfg)
            except Exception as e:  # noqa: BLE001
                print(f"  [警告] {sname} 失敗：{e}")
                continue
            if not got:
                print(f"  [略過] {sname}（沒有資料或沒設 API key）")
            groups.update(got)

        nights = dark_nights(site, now, conf["horizon_hours"])
        tonight = (now - timedelta(hours=12)).date()  # 和 dark_nights 的夜晚標籤同一套算法
        watch_cam = bool(site.get("webcams")) and sky_at(now, site["lat"], site["lon"])[0] < -12
        # 儀表板和紀錄檔都需要每個地點的現況；天黑後有相機的地點也要看，才能通知實拍晴朗
        live_cache = live_checks(site, conf, now) if args.dashboard or args.history or watch_cam else None
        results = evaluate(site, nights, groups, conf)
        outlook = None
        if args.dashboard:
            # 未來一週總覽：第 4 天之後只剩 Open-Meteo 一個來源（7Timer 只預報 3 天），所以放寬成 1 個來源，
            # 由儀表板標示每個夜晚有幾個來源、可靠度如何。通知仍然使用原本的標準（至少 2 個來源）。
            outlook = evaluate(site, dark_nights(site, now, conf.get("outlook_hours", 192)), groups,
                               dict(conf, min_sources=1))
        if args.dashboard:
            dark_set = {h["t"] for hrs in nights.values() for h in hrs}
            t0, timeline = now.replace(minute=0, second=0, microsecond=0), []
            for k in range(conf["horizon_hours"]):
                t = t0 + k * HOUR
                vals = [s[t] for g in groups.values() for s in g.values() if t in s]
                timeline.append({"t": t, "cloud": sum(vals) / len(vals) if vals else None, "dark": t in dark_set})
            report.append({"site": site, "nights": results, "outlook": outlook, "timeline": timeline,
                           "live": live_cache[2] if live_cache else None})
        for r in results:
            tag = "晴朗" if r["pass"] else "不適合"
            if not r["pass"] and args.dashboard:
                r["veto"] = None
            print(f"  {r['label']:%m/%d} 夜：{tag}  一致度 {round(r['score'] * 100)}%  {moon_text(r)}")
            for g, per in r["groups"].items():
                print("     " + " ".join(f"{n}:{round(p['mean'])}%{'✓' if p['ok'] else '✗'}" for n, p in per.items()))
            key = f"{site['name']}|{r['label']}"
            veto = None
            prev = prev_entry(state.get(key))
            cam = r["cam"] = camera_clear(live_cache[2]) if live_cache and r["label"] == tonight else None
            seen = bool(prev and prev.get("cam"))  # 這一晚通知過實拍晴朗
            # 即時影像只對「快到或正在進行」的夜晚有意義；更遠的夜晚雲況還會變，不用現況否決
            if ((r["pass"] or cam or seen)
                    and r["hours"][0]["t"] - now <= timedelta(hours=conf.get("live", {}).get("veto_within_hours", 6))):
                if live_cache is None:
                    live_cache = live_checks(site, conf, now)
                veto, notes, _ = live_cache
                r["live"] = notes
                r["veto"] = veto
                if veto:
                    print(f"  → {'預報晴朗，但' if r['pass'] else '即時資料：'}{veto}")
            kind, why = decide_with_camera(r, veto, cam, prev, conf, args.force)
            raw = kind
            kind = confirm_change(state, key, prev, kind, now, conf, args.force)
            if raw and not kind:
                print(f"  → 偵測到「{KIND_TEXT[raw]}」（{why or '預報'}），再確認一次才通知")
            if kind:
                r["why_bad"] = why
                pending.append((site, r, key, kind))
                print(f"  → 會通知：{r['label']:%m/%d} 夜{KIND_TEXT[kind]}" + (f"（{why}）" if why else ""))
        if args.history:
            try:
                history.record(args.history, now, site, groups, results, live_cache[2] if live_cache else None,
                               sky_at(now, site["lat"], site["lon"]))
            except Exception as e:  # noqa: BLE001 — 紀錄失敗不能擋住通知
                print(f"  [警告] 寫紀錄失敗：{e}")

    if pending and not args.dry_run:
        if not topic:
            sys.exit("有需要通知的狀態變化，但沒有設定環境變數 NTFY_TOPIC")
        # 同一次執行的結果合併成一則通知，避免一次跳出一堆
        kinds = {k for *_, k in pending}
        # 用代用相機判定實拍晴朗的地點，標題也要註明
        proxied = {s["name"] for s, r, _, k in pending if k == "cam_clear" and r["cam"]["proxy"]}
        if len(pending) == 1:
            site, r, _, kind = pending[0]
            title = (f"{KIND_ICON[kind]} {site['name']} {r['label']:%m/%d} 夜{KIND_TITLE[kind]}"
                     + ("（代用影像）" if proxied else ""))
            body = build_message(site, r, kind)
        else:
            names = "、".join(dict.fromkeys(s["name"] + ("（代用）" if s["name"] in proxied else "") for s, *_ in pending))
            if len(kinds) == 1:
                kind = next(iter(kinds))
                title = (f"{KIND_ICON[kind]} 實拍晴朗：{names}" if kind == "cam_clear"
                         else f"{KIND_ICON[kind]} {len(pending)} 個夜晚{KIND_TITLE[kind]}：{names}")
            else:
                good = sum(k != "worse" for *_, k in pending)
                title = f"星空狀況更新：{good} 個晴朗、{len(pending) - good} 個轉差（{names}）"
            body = "\n\n".join(f"■ {s['name']}\n{build_message(s, r, k)}" for s, r, _, k in pending)
        best = any(k != "worse" and r["moonless"] >= 4 and r["score"] >= 0.8 for _, r, _, k in pending)
        only_worse = kinds == {"worse"}
        ntfy_send(conf["ntfy_server"], topic, title, body, 4 if best else 3,
                  ("warning",) if only_worse else (("stars", "milky_way") if best else ("stars",)))
        for _, r, key, kind in pending:
            old = prev_entry(state.get(key))
            state[key] = {"status": "bad" if kind == "worse" else "clear", "time": now.isoformat(timespec="minutes"),
                          "count": (old["count"] if old else 0) + 1}
            seen_at = state[key]["time"] if kind == "cam_clear" else (old or {}).get("cam")
            if seen_at:
                state[key]["cam"] = seen_at
        sent = len(pending)
        print(f"→ 已推播 1 則通知（涵蓋 {sent} 個夜晚的狀態）")
    elif pending:
        print(f"（dry-run）有 {len(pending)} 個夜晚的狀態需要通知")

    if args.dashboard:
        import dashboard
        tw_sat = None
        if conf.get("live", {}).get("satellite", True):
            try:
                tw_sat = live.taiwan_satellite()
            except Exception as e:  # noqa: BLE001
                tw_sat = {"ok": False, "why": str(e)}
        tw_stats = None
        if tw_sat and tw_sat.get("ok"):
            try:
                tw_stats = live.cloud_stats(tw_sat, conf["sites"], dashboard.TAIWAN_OUTLINE,
                                            cold_margin=conf.get("live", {}).get("cold_margin", 6))
            except Exception as e:  # noqa: BLE001
                print(f"  [警告] 衛星雲量統計失敗：{e}")
        dashboard.render(report, conf, now, Path(args.dashboard), tw_sat, tw_stats)

    if not args.dry_run:
        cutoff = (now - timedelta(days=5)).isoformat()
        state = {k: v for k, v in state.items() if prev_entry(v)["time"] >= cutoff}
        save_state(state_path, state)
    print(f"完成：推播 {sent} 則")


if __name__ == "__main__":
    main()
