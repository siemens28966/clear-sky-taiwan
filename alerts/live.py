"""即時影像檢查（第二階段）：衛星雲圖與現場攝影機。

這些檢查看的是「現在」的天空，用來確認或否決預報，不用來預測。
- 衛星：Himawari-9 第 13 頻道（10.4µm 紅外線），RAMMB SLIDER 圖塊，免費免 key。
        雲頂比地面冷很多 = 中高雲。看不到貼地的低雲或霧（對高山站反而是好事）。
- 攝影機：config 裡填圖片網址；有 ANTHROPIC_API_KEY 時用 Claude 看圖判斷雲量。
"""
import base64
import io
import json
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

SLIDER = "https://slider.cira.colostate.edu"
TILE = 688
ZOOM = 3  # 第 13 頻道原生解析度 2 公里，zoom 3 就是原生


def _get(url, **kw):
    r = requests.get(url, timeout=30, **kw)
    r.raise_for_status()
    return r


def himawari_pixel(lat, lon, zoom=ZOOM):
    """經緯度 → Himawari 全圓盤圖在該 zoom 的像素座標（SLIDER 設定檔的投影參數）。"""
    lon0, alt = 140.69, 42171.7
    rp, re = 6356.7523, 6378.137
    phi = math.atan((rp ** 2 / re ** 2) * math.tan(math.radians(lat)))
    rl = rp / math.sqrt(1 - (1 - rp ** 2 / re ** 2) * math.cos(phi) ** 2)
    d = math.radians(lon - lon0)
    r1 = alt - rl * math.cos(phi) * math.cos(d)
    r2 = -rl * math.cos(phi) * math.sin(d)
    r3 = rl * math.sin(phi)
    sn = math.sqrt(r1 * r1 + r2 * r2 + r3 * r3)
    x, y = math.atan(-r2 / r1), math.asin(r3 / sn)
    px5 = (x + 0.15186500549316406) / 1.4e-5
    py5 = (0.15186500549316406 - y) / 1.4e-5
    f = 2 ** (zoom - 5)
    return px5 * f, py5 * f


def index_to_celsius(v):
    """SLIDER 第 13 頻道圖塊的調色盤索引 → 亮度溫度（°C）。
    由官方色條反推：暖端每格 0.5°C（索引 114.8 = 0°C），-30°C 以下改成彩色、每格 1°C。
    用東海／南海晴空海面（索引約 67）驗證 ≈ 24°C，與實際海溫相符。"""
    return (114.8 - v) / 2 if v <= 174.7 else -30 - (v - 174.7)


def satellite_check(site, air_temp_c, now_utc=None, box=2, cold_margin=8.0):
    """回傳 {'ok', 'cloudy', 'frac', 'min_bt', 'air', 'age_min', 'time'}；失敗時 ok=False。
    cloudy：地點周圍 (2*box+1)² 個像素（約 10 公里見方）裡，亮度溫度低於氣溫 cold_margin 度以上的
    比例 ≥ 40%。亮度溫度比地面氣溫冷很多，代表雲頂遠高於地點。"""
    from PIL import Image
    now_utc = now_utc or datetime.now(timezone.utc)
    times = _get(f"{SLIDER}/data/json/himawari/full_disk/band_13/latest_times.json").json()["timestamps_int"]
    px, py = himawari_pixel(site["lat"], site["lon"])
    row, col = int(py // TILE), int(px // TILE)
    last_err = None
    for ts in times[:4]:  # 最新一張可能還沒上傳完，往前試幾張
        ts = str(ts)
        t = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        url = (f"{SLIDER}/data/imagery/{ts[:4]}/{ts[4:6]}/{ts[6:8]}/himawari---full_disk/band_13/{ts}/"
               f"{ZOOM:02d}/{row:03d}_{col:03d}.png")
        try:
            im = Image.open(io.BytesIO(_get(url).content))
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
        age = (now_utc - t).total_seconds() / 60
        if age > 120:
            return {"ok": False, "why": f"最新衛星圖已是 {round(age)} 分鐘前"}
        cx, cy = int(px - col * TILE), int(py - row * TILE)
        temps = [index_to_celsius(im.getpixel((x, y)))
                 for y in range(max(0, cy - box), min(TILE, cy + box + 1))
                 for x in range(max(0, cx - box), min(TILE, cx + box + 1))]
        cold = [bt for bt in temps if bt < air_temp_c - cold_margin]
        frac = len(cold) / len(temps)
        return {"ok": True, "cloudy": frac >= 0.4, "frac": frac, "min_bt": min(temps),
                "median_bt": sorted(temps)[len(temps) // 2], "air": air_temp_c, "age_min": round(age),
                "time": t.astimezone(timezone(timedelta(hours=8))),
                "tile": im, "cx": cx, "cy": cy}  # 圖塊本身留給儀表板裁切顯示
    return {"ok": False, "why": f"抓不到衛星圖塊：{last_err}"}


# 全台衛星圖範圍（含周邊海域，才看得到從哪裡飄過來的雲）
TW_BOX = {"lat": (19.0, 28.5), "lon": (115.0, 127.0)}
TW_STEP = 0.015  # 輸出圖每像素幾度（約 1.6 公里，比衛星原生 2 公里稍細）


def himawari_pixels(lat, lon, zoom=ZOOM):
    """himawari_pixel 的 numpy 向量版。lat、lon 是同形狀的陣列（度）。"""
    import numpy as np
    rp, re = 6356.7523, 6378.137
    la, lo = np.radians(lat), np.radians(lon - 140.69)
    phi = np.arctan((rp ** 2 / re ** 2) * np.tan(la))
    rl = rp / np.sqrt(1 - (1 - rp ** 2 / re ** 2) * np.cos(phi) ** 2)
    r1 = 42171.7 - rl * np.cos(phi) * np.cos(lo)
    r2 = -rl * np.cos(phi) * np.sin(lo)
    r3 = rl * np.sin(phi)
    sn = np.sqrt(r1 * r1 + r2 * r2 + r3 * r3)
    x, y = np.arctan(-r2 / r1), np.arcsin(r3 / sn)
    f = 2 ** (zoom - 5)
    return (x + 0.15186500549316406) / 1.4e-5 * f, (0.15186500549316406 - y) / 1.4e-5 * f


def _colorize(bt):
    """亮度溫度（°C）→ 好讀的 RGB：暖（地表、海面）暗，冷（雲頂）亮；低於 -30°C 的高雲依溫度染色。"""
    import numpy as np
    g = np.clip((28 - bt) / 68.0, 0, 1) ** 0.85 * 235
    rgb = np.stack([g, g, g], axis=-1)
    cold = np.clip((-30 - bt) / 40.0, 0, 1)[..., None]
    tint = np.array([60, 200, 255]) * (1 - cold) + np.array([255, 235, 80]) * cold
    m = (bt < -30)[..., None]
    return np.where(m, tint, rgb).astype("uint8")


def taiwan_satellite(now_utc=None):
    """抓 Himawari-9 第 13 頻道，重新投影成「北在上、經緯度等距」的台灣周邊圖。
    回傳 {'ok','img','time','age_min','lat','lon'}，img 左上角是 (lat 最大, lon 最小)，每像素 TW_STEP 度，
    所以地點位置是簡單的線性換算。"""
    import numpy as np
    from PIL import Image
    now_utc = now_utc or datetime.now(timezone.utc)
    lats = np.arange(TW_BOX["lat"][1], TW_BOX["lat"][0], -TW_STEP)
    lons = np.arange(TW_BOX["lon"][0], TW_BOX["lon"][1], TW_STEP)
    LON, LAT = np.meshgrid(lons, lats)
    px, py = himawari_pixels(LAT, LON)
    c0, c1, r0, r1 = int(px.min() // TILE), int(px.max() // TILE), int(py.min() // TILE), int(py.max() // TILE)
    times = _get(f"{SLIDER}/data/json/himawari/full_disk/band_13/latest_times.json").json()["timestamps_int"]
    last_err = None
    for ts in times[:4]:
        ts = str(ts)
        t = datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        idx = np.zeros(((r1 - r0 + 1) * TILE, (c1 - c0 + 1) * TILE), dtype="float32")
        try:
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    url = (f"{SLIDER}/data/imagery/{ts[:4]}/{ts[4:6]}/{ts[6:8]}/himawari---full_disk/band_13/{ts}/"
                           f"{ZOOM:02d}/{r:03d}_{c:03d}.png")
                    idx[(r - r0) * TILE:(r - r0 + 1) * TILE, (c - c0) * TILE:(c - c0 + 1) * TILE] = \
                        np.array(Image.open(io.BytesIO(_get(url).content)))
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
        age = (now_utc - t).total_seconds() / 60
        if age > 120:
            return {"ok": False, "why": f"最新衛星圖已是 {round(age)} 分鐘前"}
        ix = np.clip((px - c0 * TILE).round().astype(int), 0, idx.shape[1] - 1)
        iy = np.clip((py - r0 * TILE).round().astype(int), 0, idx.shape[0] - 1)
        v = idx[iy, ix]
        bt = np.where(v <= 174.7, (114.8 - v) / 2, -30 - (v - 174.7))  # 同 index_to_celsius
        return {"ok": True, "bt": bt, "img": Image.fromarray(_colorize(bt)), "time": t.astimezone(timezone(timedelta(hours=8))),
                "age_min": round(age), "lat": TW_BOX["lat"], "lon": TW_BOX["lon"], "step": TW_STEP}
    return {"ok": False, "why": f"抓不到衛星圖塊：{last_err}"}


# 雲分類（只用 10.4µm 紅外線的亮度溫度：雲頂越冷＝越高）
HIGH_BT, MID_BT = -30.0, -10.0  # 高雲 < -30°C；中雲 -30～-10°C
# 較暖的低雲不分類：夜間陸地（尤其高山）本來就比海面冷，單靠一個頻道分不出「冷地表」和「低雲」，硬分只會把山區標成有雲。


def cloud_map(sat):
    """回傳 (RGB 雲分類圖, 分類陣列)。0＝晴空或只有低雲（看不出來）、2＝中雲、3＝高雲。"""
    import numpy as np
    from PIL import Image
    bt = sat["bt"]
    cls = np.zeros(bt.shape, dtype="uint8")
    cls[bt < MID_BT] = 2
    cls[bt < HIGH_BT] = 3
    base = (np.clip((28 - bt) / 68.0, 0, 1) ** 0.85 * 80).astype("uint8")  # 暗底，保留地形／雲紋當背景
    rgb = np.stack([base, base, base + 10], axis=-1).astype("uint8")
    rgb[cls == 2] = (120, 185, 255)
    rgb[cls == 3] = (255, 255, 255)
    return Image.fromarray(rgb), cls


def cloud_stats(sat, sites, outline, radius_km=25, cold_margin=6.0):
    """全台（簡化輪廓向外擴一點）的中、高雲覆蓋率（%），以及各地點周圍 radius_km 內
    「雲頂比地點氣溫冷 cold_margin 度以上」的比例（等於和地點同高度或更高的雲）。"""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter
    bt = sat["bt"]
    _, cls = cloud_map(sat)
    H, W = bt.shape
    la1, lo0, step = sat["lat"][1], sat["lon"][0], sat["step"]
    poly = Image.new("L", (W, H), 0)
    ImageDraw.Draw(poly).polygon([((lo - lo0) / step, (la1 - la) / step) for lo, la in outline], fill=255)
    island = np.array(poly.filter(ImageFilter.MaxFilter(15))) > 0  # 向外擴約 12 公里，涵蓋近岸與簡化輪廓的誤差
    n = int(island.sum())
    out = {"taiwan": {"high": round(float((cls[island] == 3).sum()) / n * 100),
                      "mid": round(float((cls[island] == 2).sum()) / n * 100)}, "sites": {}}
    yy, xx = np.mgrid[0:H, 0:W]
    for st in sites:
        try:
            air = air_temp(st)
        except Exception:  # noqa: BLE001
            out["sites"][st["name"]] = None
            continue
        cx, cy = (st["lon"] - lo0) / step, (la1 - st["lat"]) / step
        r = radius_km / (111.0 * step)
        m = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
        out["sites"][st["name"]] = {"cloud": round(float((bt[m] < air - cold_margin).mean()) * 100), "air": air,
                                    "high": round(float((cls[m] == 3).mean()) * 100)}
    return out


_air_cache = {}


def prefetch_air_temps(sites):
    """所有地點的目前氣溫合併成一次請求；失敗就略過，air_temp() 會再逐站補抓。"""
    try:
        d = _get("https://api.open-meteo.com/v1/forecast", params={
            "latitude": ",".join(str(s["lat"]) for s in sites), "longitude": ",".join(str(s["lon"]) for s in sites),
            "elevation": ",".join(str(s.get("elev", 0)) for s in sites), "current": "temperature_2m",
            "timezone": "Asia/Taipei"}).json()
        for site, one in zip(sites, d if isinstance(d, list) else [d]):
            _air_cache[site["name"]] = one["current"]["temperature_2m"]
    except Exception:  # noqa: BLE001
        pass


def air_temp(site):
    """目前氣溫（Open-Meteo，依地點海拔修正）。"""
    if site["name"] in _air_cache:
        return _air_cache[site["name"]]
    last = None
    for _ in range(3):
        try:
            d = _get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": site["lat"], "longitude": site["lon"], "current": "temperature_2m",
                "elevation": site.get("elev"), "timezone": "Asia/Taipei"}).json()
            return d["current"]["temperature_2m"]
        except Exception as e:  # noqa: BLE001
            last = e
    raise last


# ---------------------------------------------------------------- 氣象署即時地面觀測（免 key）
# 氣象署網站會擋程式，但開放資料的檔案放在 S3 上，不需要授權碼。
# 山區測站的「天氣現象」（晴／多雲／陰／陰有雨／陰有靄…）就是現場即時狀況，離拍攝地點很近。

CWA_OBS_FILES = ("O-A0003-001", "O-A0001-001")  # 署屬有人站＋自動站（10 分鐘）、自動站（1 小時）
CWA_BAD_WEATHER = ("雨", "靄", "霧", "雪", "雷", "雹", "陰")
_obs_cache = None


def _km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    x = math.sin((lat2 - lat1) * p / 2) ** 2 + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(x))


def cwa_stations():
    """下載一次，回傳 {站號: 最新一筆觀測}。同一站在兩個檔案都有時，取觀測時間較新、且天氣現象有效的。"""
    global _obs_cache
    if _obs_cache is not None:
        return _obs_cache
    out = {}
    for f in CWA_OBS_FILES:
        try:
            r = _get(f"https://cwaopendata.s3.ap-northeast-1.amazonaws.com/Observation/{f}.json")
            stations = json.loads(r.content.decode("utf-8-sig"))["cwaopendata"]["dataset"]["Station"]
        except Exception:  # noqa: BLE001 — 其中一個檔案失敗不影響另一個
            continue
        for s in stations:
            w = s["WeatherElement"]
            wx = w.get("Weather")
            wx = None if wx in (None, "", "-99") else wx  # 整點資料的天氣現象常晚幾分鐘才補上
            c = next(x for x in s["GeoInfo"]["Coordinates"] if x["CoordinateName"] == "WGS84")
            rec = {"id": s["StationId"], "name": s["StationName"], "time": datetime.fromisoformat(s["ObsTime"]["DateTime"]),
                   "weather": wx, "rh": w.get("RelativeHumidity"), "alt": float(s["GeoInfo"]["StationAltitude"]),
                   "lat": float(c["StationLatitude"]), "lon": float(c["StationLongitude"])}
            old = out.get(rec["id"])
            # 有天氣現象的優先（即使稍舊）；同樣有或沒有時取較新的
            if old is None or (rec["weather"] is not None, rec["time"]) > (old["weather"] is not None, old["time"]):
                out[rec["id"]] = rec
    _obs_cache = out
    return out


def obs_check(site, station_ids, now_utc=None, max_age_min=120):
    """回傳 [{'ok', 'bad', 'text'}...]，每個測站一筆。bad：天氣現象含雨／靄／霧／雪／雷／陰。"""
    now_utc = now_utc or datetime.now(timezone.utc)
    stations = cwa_stations()
    res = []
    for sid in station_ids:
        s = stations.get(sid)
        if not s:
            res.append({"ok": False, "why": f"氣象署資料裡找不到測站 {sid}（或目前沒有天氣現象）"})
            continue
        age = (now_utc - s["time"]).total_seconds() / 60
        if age > max_age_min:
            res.append({"ok": False, "why": f"{s['name']}站資料已是 {round(age)} 分鐘前"})
            continue
        dist = _km(site["lat"], site["lon"], s["lat"], s["lon"])
        where = f"{s['name']}站" + (f"（代用測站：距{dist:.0f}公里、海拔{s['alt']:.0f}m）" if dist >= 1.5 else "")
        rh = f"，濕度 {s['rh']}%" if s.get("rh") not in (None, "-99") else ""
        if s["weather"] is None:
            res.append({"ok": True, "bad": False, "weather": None,
                        "text": f"{where} {s['time']:%H:%M}：天氣現象暫無資料{rh}"})
            continue
        res.append({"ok": True, "bad": any(k in s["weather"] for k in CWA_BAD_WEATHER), "weather": s["weather"],
                    "text": f"{where} {s['time']:%H:%M}：{s['weather']}{rh}"})
    return res


# ---------------------------------------------------------------- 攝影機（需 ANTHROPIC_API_KEY）

PROMPT = ("這是一個戶外天空／山景的即時攝影機畫面，我要判斷今晚能不能拍星空。請只回傳 JSON，不要其他文字："
          '{"state": "clear|partly|overcast|fog|dark|unusable", "cloud_pct": 0-100 或 null, "note": "一句話"}。'
          "clear=幾乎無雲、partly=部分雲、overcast=滿天雲、fog=霧或低雲罩住視野、"
          "dark=夜間太暗看不出、unusable=鏡頭被遮擋或畫面不是天空。")


def count_stars(im, circle=(640, 385, 230), thr=18, min_peak=60):
    """數全天域相機畫面裡的星星（純本機影像處理，不需 API）。
    做法：每個像素減掉周圍的模糊背景，找比背景亮 thr 以上的局部最亮點，
    再要求周圍一圈（半徑 5 的 16 點）至少 14 點比它暗 thr 以上——星星是孤立的點；
    被城市光照亮的雲，亮部邊緣和顆粒只有部分方向比較暗，不能算。相鄰的像素只算一顆。
    circle=(中心x, 中心y, 半徑)：只數這個圓裡面，避開邊緣的樹木與遮蔽物。"""
    import numpy as np
    from PIL import ImageFilter
    g = im.convert("L")
    a = np.asarray(g, dtype=np.int16)
    res = a - np.asarray(g.filter(ImageFilter.GaussianBlur(6)), dtype=np.int16)
    mx = np.asarray(g.filter(ImageFilter.MaxFilter(5)), dtype=np.int16)
    cx, cy, r = circle
    yy, xx = np.ogrid[:a.shape[0], :a.shape[1]]
    mask = (xx - cx) ** 2 + (yy - cy) ** 2 <= r * r
    peak = (a == mx) & (res >= thr) & (a >= min_peak) & mask
    ring = [(round(5 * math.sin(k * math.pi / 8)), round(5 * math.cos(k * math.pi / 8))) for k in range(16)]
    darker = sum((a - np.roll(a, (-dy, -dx), (0, 1)) >= thr).astype(np.int8) for dy, dx in ring)
    pts = set(map(tuple, np.argwhere(peak & (darker >= 14)).tolist()))
    n = 0
    while pts:  # 相距 2 像素以內的峰值屬於同一顆
        stack, n = [pts.pop()], n + 1
        while stack:
            y, x = stack.pop()
            for q in [(y + dy, x + dx) for dy in range(-2, 3) for dx in range(-2, 3)]:
                if q in pts:
                    pts.remove(q)
                    stack.append(q)
    return n


def youtube_live_streams(channel, tries=3, wait=3):
    """讀頻道的「直播」分頁，回傳目前直播中的 [(標題, 影片ID)]（不需 API key）。
    YouTube 偶爾會回沒有影片清單的頁面，所以最多讀 tries 次；都失敗（或版面改了）才丟例外。"""
    for i in range(1, tries + 1):
        try:
            return _youtube_live_once(channel)
        except Exception as e:  # noqa: BLE001
            print(f"[直播清單] 第 {i}/{tries} 次讀取失敗：{e}")
            if i == tries:
                raise
            time.sleep(wait)


def _youtube_live_once(channel):
    r = _get(f"https://www.youtube.com/{channel}/streams",
             headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "zh-TW"})
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text, re.S)
    if not m:
        raise ValueError(f"頻道頁面裡沒有影片清單（{_page_hint(r)}）")

    def find(o, key):
        if isinstance(o, dict):
            if key in o:
                yield o[key]
            for v in o.values():
                yield from find(v, key)
        elif isinstance(o, list):
            for v in o:
                yield from find(v, key)

    out = []
    for item in find(json.loads(m.group(1)), "lockupViewModel"):
        live_now = any(b.get("badgeStyle") == "THUMBNAIL_OVERLAY_BADGE_STYLE_LIVE"
                       for b in find(item, "thumbnailBadgeViewModel"))
        title = item.get("metadata", {}).get("lockupMetadataViewModel", {}).get("title", {}).get("content")
        if live_now and title and item.get("contentId"):
            out.append((title, item["contentId"]))
    if not out:
        raise ValueError(f"頻道頁面裡找不到任何直播中的影片（{_page_hint(r)}）")
    return out


def _page_hint(r):
    """診斷用：回應的網址、大小、標題，以及頁面裡有哪些已知的版面記號。"""
    title = re.search(r"<title>(.*?)</title>", r.text, re.S)
    marks = [k for k in ("ytInitialData", "lockupViewModel", "videoRenderer", "consent.youtube.com", "recaptcha")
             if k in r.text]
    return (f"網址 {r.url.split('?')[0]}，{len(r.text)} 字元，標題「{title.group(1).strip()[:60] if title else '無'}」，"
            f"含 {', '.join(marks) or '無已知記號'}")


def resolve_youtube(conf):
    """直播重開會換影片 ID。有設 youtube_title 的相機，到頻道的直播清單找標題含這段字的直播，
    換成它現在的 ID；頻道讀不到或找不到標題，就沿用設定裡的 youtube。不會丟例外。"""
    default = conf.get("live", {}).get("youtube_channel")
    lists = {}
    for site in conf["sites"]:
        for cam in site.get("webcams", []):
            title, channel = cam.get("youtube_title"), cam.get("youtube_channel", default)
            if not title or not channel:
                continue
            if channel not in lists:
                try:
                    lists[channel] = youtube_live_streams(channel)
                except Exception as e:  # noqa: BLE001 — 找不到新網址不能擋住整次執行
                    print(f"[警告] 讀不到 YouTube 頻道 {channel}，沿用設定裡的直播網址：{e}")
                    lists[channel] = None
            if lists[channel] is None:
                continue
            ids = [vid for name, vid in lists[channel] if title in name]
            old = cam.get("youtube")
            if not ids:
                print(f"[警告] {cam['label']}：頻道上沒有直播中的「{title}」，沿用設定裡的網址 {old}")
            elif old in ids:
                print(f"[直播網址] {cam['label']}：{old}（設定的網址仍在直播）")
            else:
                cam["youtube"] = ids[0]
                print(f"[直播網址] {cam['label']}：直播換了網址，{old} → {ids[0]}")


def cam_url(cam):
    if cam.get("youtube"):  # YouTube 直播：直接抓它持續更新的即時縮圖（1280×720），不需要 yt-dlp
        return f"https://i.ytimg.com/vi/{cam['youtube']}/maxresdefault_live.jpg"
    return cam.get("url")


def stars_check(cam, dark):
    """method = "stars" 的相機：用星星數判斷。星星多 = 晴朗；星星消失 = 有雲。"""
    from PIL import Image
    if not dark:
        return {"ok": True, "state": "dark", "cloud_pct": None, "note": "天還沒黑，星星法無法判斷",
                "label": cam["label"], "proxy": bool(cam.get("proxy"))}
    try:
        r = _get(cam_url(cam), headers={"User-Agent": "Mozilla/5.0"})
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:  # 直播重開會換新的影片 ID
            return {"ok": False, "why": f"{cam['label']} 的直播網址已失效（可能重開了新直播），不列入判斷"}
        raise
    if cam.get("max_age_min") and r.headers.get("Last-Modified"):  # 影像沒在更新（相機當機）就不要用
        from email.utils import parsedate_to_datetime
        age = (datetime.now(timezone.utc) - parsedate_to_datetime(r.headers["Last-Modified"])).total_seconds() / 60
        if age > cam["max_age_min"]:
            return {"ok": False, "why": f"{cam['label']} 影像已 {round(age)} 分鐘沒更新"}
    im = Image.open(io.BytesIO(r.content))
    frame_time = None
    if r.headers.get("Last-Modified"):  # 影像檔本身的更新時間（有些來源不提供）
        from email.utils import parsedate_to_datetime
        frame_time = parsedate_to_datetime(r.headers["Last-Modified"]).astimezone(timezone(timedelta(hours=8)))
    circle = tuple(cam.get("circle", (640, 385, 230)))
    cx, cy, rad = circle
    # 整片全黑＝相機沒訊號。不能當成「0 顆星＝滿天雲」，否則會誤否決預報。
    if im.convert("L").crop((cx - rad, cy - rad, cx + rad, cy + rad)).getextrema()[1] < 40:
        return {"ok": False, "why": f"{cam['label']} 畫面是黑的（相機沒有訊號），不列入判斷"}
    n = count_stars(im, circle)
    clear_n, over_n = cam.get("stars_clear", 100), cam.get("stars_overcast", 25)
    state = "clear" if n >= clear_n else ("partly" if n >= over_n else "overcast")
    return {"ok": True, "state": state, "stars": n, "cloud_pct": None,
            "note": f"數到 {n} 顆星（≥{clear_n} 晴朗、<{over_n} 雲太多）",
            "label": cam["label"], "proxy": bool(cam.get("proxy")),
            "checked_at": datetime.now(timezone(timedelta(hours=8))), "frame_time": frame_time}


def webcam_check(cam, dark=True, model="claude-haiku-5-5"):
    """cam: {'url' 或 'youtube':..., 'label':..., 'proxy': bool, 'method': 'stars'|省略}。
    method=stars：本機數星星，不用 API。其他：需要 ANTHROPIC_API_KEY，用 Claude 看圖；沒 key 或沒網址就回 None。"""
    if cam.get("method") == "stars":
        return stars_check(cam, dark)
    key = os.environ.get("ANTHROPIC_API_KEY")
    url = cam_url(cam)
    if not key or not url:
        return None
    r = _get(url, headers={"User-Agent": "Mozilla/5.0"})
    ctype = r.headers.get("content-type", "image/jpeg").split(";")[0]
    if not ctype.startswith("image/"):
        return {"ok": False, "why": f"{cam['label']} 回傳的不是圖片（{ctype}）"}
    body = {"model": model, "max_tokens": 200, "messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": ctype,
                                     "data": base64.b64encode(r.content).decode()}},
        {"type": "text", "text": PROMPT + ("補充說明：" + cam["hint"] if cam.get("hint") else "")}]}]}
    resp = requests.post("https://api.anthropic.com/v1/messages", timeout=60, json=body, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    resp.raise_for_status()
    text = resp.json()["content"][0]["text"]
    out = json.loads(text[text.index("{"):text.rindex("}") + 1])
    out.update(ok=True, label=cam["label"], proxy=bool(cam.get("proxy")),
               checked_at=datetime.now(timezone(timedelta(hours=8))))
    return out


if __name__ == "__main__":
    # 校正用：python alerts/live.py  → 對設定裡每台 method=stars 的相機數一次星星，並把當下畫面存到 alerts/snap/。
    # 有雲的夜晚多跑幾次，看星星數掉到多少，再調整 config.json 的 stars_clear / stars_overcast。
    import sys
    from pathlib import Path
    from PIL import Image
    here = Path(__file__).resolve().parent
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cfg = json.loads((here / "config.json").read_text(encoding="utf-8"))
    (here / "snap").mkdir(exist_ok=True)
    resolve_youtube(cfg)
    for site in cfg["sites"]:
        for cam in site.get("webcams", []):
            if cam.get("method") != "stars":
                continue
            data = _get(cam_url(cam), headers={"User-Agent": "Mozilla/5.0"}).content
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = here / "snap" / f"{site['name']}_{stamp}.jpg"
            path.write_bytes(data)
            n = count_stars(Image.open(io.BytesIO(data)), tuple(cam.get("circle", (640, 385, 230))))
            print(f"{site['name']} {cam['label']}：{n} 顆星（畫面已存 {path.name}）")
