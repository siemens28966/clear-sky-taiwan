"""產生儀表板網頁（單一 index.html + img/ 資料夾，開啟就能看，不需要伺服器；放上 GitHub Pages 也行）。

每個地點一張卡片：今晚判定、各預報來源雲量、逐時雲量圖、氣象署測站觀測、衛星雲圖裁切、攝影機畫面。
由 watch.py --dashboard 呼叫。
"""
import io
import math
from datetime import timedelta
from html import escape as h
from pathlib import Path

import live

GOOD, WARN, BAD, MUTE = "#3ecf8e", "#f5a524", "#ef6461", "#8b93a7"


def _ago(dt, label="", stale_min=None):
    """帶時間戳的 <span>；瀏覽器端的 script 會把它改成「HH:MM（N 分鐘前）」並持續更新。沒有 script 時顯示靜態時間。"""
    if dt is None:
        return ""
    st = f' data-stale="{stale_min}"' if stale_min else ""
    return (f'<span class="ago" data-ts="{int(dt.timestamp())}" data-label="{h(label)}"{st}>'
            f'{h(label)}{dt:%H:%M}</span>')


def _moon_text(r):
    il = round(r["illum"] * 100)
    if r["moonless"] >= len(r["hours"]):
        return f"月亮全夜在地平線下（月相照明 {il}%）"
    return f"無月光 {r['moonless']} 小時／暗夜 {len(r['hours'])} 小時（月相照明 {il}%）"


def _verdict(entry):
    nights = entry["nights"]
    if not nights:
        return "無資料", MUTE, "預報來源都沒有回應，或目前沒有可評估的暗夜", None
    n = nights[0]
    if n["pass"] and not n.get("veto"):
        return "適合拍攝", GOOD, "預報晴朗，即時資料沒有反對", n
    if n["pass"]:
        return "預報晴朗，但即時資料不支持", WARN, n["veto"], n
    return "預報不適合", BAD, "多數預報來源判定雲量偏多", n


def _timeline_svg(timeline):
    pts = [p for p in timeline if p["cloud"] is not None]
    if not pts:
        return ""
    w, hgt, bw = 4, 70, 4
    W = len(timeline) * w
    out = [f'<svg viewBox="0 0 {W} {hgt + 16}" class="chart" preserveAspectRatio="none" role="img" '
           f'aria-label="未來逐時平均雲量，深色為天文暗夜">']
    for i, p in enumerate(timeline):
        if p["dark"]:
            out.append(f'<rect x="{i * w}" y="0" width="{w}" height="{hgt}" fill="#1c2540"/>')
    for i, p in enumerate(timeline):
        if p["cloud"] is None:
            continue
        ch = max(1.0, p["cloud"] / 100 * hgt)
        col = (GOOD if p["cloud"] <= 30 else WARN if p["cloud"] <= 60 else BAD) if p["dark"] else "#4b5368"
        out.append(f'<rect x="{i * w + 0.4}" y="{hgt - ch:.1f}" width="{bw - 0.8}" height="{ch:.1f}" fill="{col}"/>')
    for i, p in enumerate(timeline):
        if p["t"].hour in (0, 12):
            out.append(f'<line x1="{i * w}" y1="0" x2="{i * w}" y2="{hgt + 2}" stroke="#2c3550" stroke-width="0.4"/>'
                       f'<text x="{i * w + 1}" y="{hgt + 11}" font-size="7" fill="#8b93a7">'
                       f'{p["t"]:%m/%d} {"0時" if p["t"].hour == 0 else "中午"}</text>')
    out.append("</svg>")
    return "".join(out)


def _pills(r):
    out = []
    for g, per in r["groups"].items():
        for name, p in per.items():
            cls = "ok" if p["ok"] else "no"
            out.append(f'<span class="pill {cls}" title="{h(g)}">{h(name)} {round(p["mean"])}%</span>')
    return "".join(out)


def _sat_block(sat, idx, outdir, site):
    if not sat:
        return ""
    if not sat.get("ok"):
        return f'<div class="live-row"><b>衛星</b><span class="muted">無法取得：{h(sat.get("why", ""))}</span></div>'
    from PIL import ImageDraw
    im, cx, cy, half = sat["tile"], sat["cx"], sat["cy"], 40
    box = (max(0, cx - half), max(0, cy - half), min(688, cx + half), min(688, cy + half))
    crop = im.convert("RGB").crop(box).resize(((box[2] - box[0]) * 4, (box[3] - box[1]) * 4))
    d = ImageDraw.Draw(crop)
    mx, my = (cx - box[0]) * 4, (cy - box[1]) * 4
    d.ellipse([mx - 10, my - 10, mx + 10, my + 10], outline=(255, 255, 255), width=2)
    d.line([mx - 18, my, mx - 10, my], fill=(255, 255, 255), width=2)
    d.line([mx + 10, my, mx + 18, my], fill=(255, 255, 255), width=2)
    d.line([mx, my - 18, mx, my - 10], fill=(255, 255, 255), width=2)
    d.line([mx, my + 10, mx, my + 18], fill=(255, 255, 255), width=2)
    name = f"sat_{idx}.png"
    crop.save(outdir / "img" / name)
    state = ('<span class="badge" style="background:%s">有中高雲</span>' % BAD) if sat["cloudy"] \
        else ('<span class="badge" style="background:%s">未見中高雲</span>' % GOOD)
    txt = (f'衛星圖時間 {sat["time"]:%H:%M}，周圍約 10 公里 {round(sat["frac"] * 100)}% 的範圍有比氣溫'
           f'（{sat["air"]:.0f}°C）冷很多的雲頂，最冷 {sat["min_bt"]:.0f}°C。')
    return (f'<div class="live-row"><div class="sat"><img src="img/{name}" alt="{h(site["name"])} 衛星雲圖裁切" '
            f'width="240" loading="lazy"></div><div><b>衛星</b> {state}<br><span class="muted">{h(txt)}'
            f'<br>Himawari-9 紅外線，約 {2 * half * 2} 公里見方；灰階越亮雲頂越冷，彩色是非常冷的高雲。'
            f'看不到貼地低雲。</span></div></div>')


def _obs_block(obs):
    if not obs:
        return ""
    rows = []
    for o in obs:
        if not o.get("ok"):
            rows.append(f'<li class="muted">{h(o.get("why", ""))}</li>')
        else:
            c = BAD if o["bad"] else GOOD
            rows.append(f'<li><span class="dot" style="background:{c}"></span>{h(o["text"])}</li>')
    return f'<div class="live-row"><b>氣象署測站</b></div><ul class="obs">{"".join(rows)}</ul>'


def _cam_block(cams, idx, outdir, site, now, hotlink=True):
    out = []
    for j, c in enumerate(cams):
        cam, res = c["cam"], c["res"]
        url = live.cam_url(cam)
        src = (f'https://www.youtube.com/watch?v={cam["youtube"]}' if cam.get("youtube") else url) or ""
        proxy = "（代用影像，非本地）" if cam.get("proxy") else ""
        img_html = '<div class="muted">沒有網址</div>'
        if url and hotlink:
            # 公開網頁不轉存別人的影像：直接嵌入原始來源，瀏覽器每分鐘重新載入一次（見頁面底部的 script）
            img_html = (f'<img class="live" src="{h(url)}" data-base="{h(url)}" alt="{h(cam["label"])}" '
                        f'referrerpolicy="no-referrer" loading="lazy">')
        elif url:
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(live._get(url, headers={"User-Agent": "Mozilla/5.0"}).content)).convert("RGB")
                im.thumbnail((960, 960))
                name = f"cam_{idx}_{j}.jpg"
                im.save(outdir / "img" / name, quality=82)
                img_html = f'<img src="img/{name}" alt="{h(cam["label"])}" loading="lazy">'
            except Exception as e:  # noqa: BLE001
                img_html = f'<div class="muted">抓不到畫面：{h(str(e))}</div>'
        if res is None:
            verdict = '<span class="muted">未判斷（沒有設定 API key；這台沒有本機判斷法）</span>'
        elif not res.get("ok"):
            verdict = f'<span class="muted">{h(res.get("why", ""))}</span>'
        else:
            col = {"clear": GOOD, "partly": WARN, "overcast": BAD, "fog": BAD}.get(res["state"], MUTE)
            word = {"clear": "晴朗", "partly": "部分有雲", "overcast": "雲多", "fog": "霧", "dark": "天還沒黑"}.get(res["state"], res["state"])
            verdict = f'<span class="badge" style="background:{col}">{h(word)}</span> {h(res.get("note", ""))}'
        when = "上圖是即時畫面（每分鐘自動更新）" if hotlink else f"擷取於 {now:%H:%M}"
        checked = res.get("checked_at") if isinstance(res, dict) else None
        frame = res.get("frame_time") if isinstance(res, dict) else None
        ft = f'（影像檔時間 {frame:%H:%M}）' if frame else ""
        out.append(f'<figure class="cam">{img_html}<div class="muted frametime"></div><figcaption><b>{h(cam["label"])}</b>{h(proxy)} · '
                   f'{when} · <a href="{h(src)}" target="_blank" rel="noopener">開啟即時來源</a>'
                   f'<br><span class="muted">{"判定所用畫面：" if checked else "判定："}</span>{_ago(checked, "", 60)}{h(ft)}'
                   f'<span class="muted">{"　→　" if checked else ""}</span>{verdict}'
                   f'<span class="stalenote" hidden></span>'
                   f'</figcaption></figure>')
    return f'<div class="cams">{"".join(out)}</div>' if out else ""


CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;font:15px/1.55 system-ui,-apple-system,"Noto Sans TC","Microsoft JhengHei",sans-serif;background:#0b0f1a;color:#e6e9f2}
header{padding:20px 20px 4px;max-width:1280px;margin:0 auto}
h1{margin:0 0 4px;font-size:22px}
.sub{color:#8b93a7;font-size:13px}
main{max-width:1280px;margin:0 auto;padding:12px 20px 40px;display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px}
@media(max-width:480px){main{grid-template-columns:1fr;padding:12px}}
.card{background:#131a2b;border:1px solid #232c45;border-radius:14px;padding:16px;min-width:0}
.card h2{margin:0;font-size:18px;display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.elev{color:#8b93a7;font-size:12px;font-weight:400}
.verdict{margin:8px 0 2px;padding:10px 12px;border-radius:10px;border-left:5px solid;background:#0f1525}
.verdict b{font-size:16px}
.verdict .why{display:block;color:#aab1c5;font-size:13px}
.night{margin:12px 0 0;padding-top:10px;border-top:1px solid #232c45}
.night .t{font-weight:600}
.night .m{color:#8b93a7;font-size:13px}
.pill{display:inline-block;margin:4px 4px 0 0;padding:1px 8px;border-radius:99px;font-size:12px;border:1px solid}
.pill.ok{color:#3ecf8e;border-color:#245a45;background:#10241d}
.pill.no{color:#ef6461;border-color:#5a2a2a;background:#241414}
.badge{display:inline-block;padding:0 8px;border-radius:6px;font-size:12px;color:#0b0f1a;font-weight:600}
.chart{width:100%;height:96px;display:block;margin-top:6px;border-radius:6px}
.sec{margin:14px 0 4px;font-size:13px;color:#8b93a7;letter-spacing:.04em}
.live-row{display:flex;flex-wrap:wrap;gap:12px;align-items:flex-start;margin:8px 0}
.live-row>div:last-child{flex:1 1 200px;min-width:0}
.live-row .sat img{border-radius:8px;display:block;max-width:100%;height:auto}
.obs{margin:4px 0 0;padding:0;list-style:none;font-size:14px}
.obs li{margin:3px 0}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px}
.cams{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:10px;margin-top:8px}
.cam{margin:0}
.cam img{width:100%;border-radius:8px;display:block;background:#000}
.cam figcaption{font-size:13px;color:#aab1c5;margin-top:4px}
.muted{color:#8b93a7;font-size:13px}
.wide{grid-column:1/-1}
.ago.stale{color:#f5a524;font-weight:600}
.stalenote{display:block;color:#f5a524;font-size:12px;margin-top:2px}
.stalenote[hidden]{display:none}
.frametime{font-size:12px;margin-top:2px}
.tabs{display:flex;gap:8px;margin:6px 0}
.tab{background:#0f1525;color:#aab1c5;border:1px solid #2c3550;border-radius:999px;padding:6px 14px;font-size:13px;cursor:pointer}
.tab.on{background:#1c2a52;color:#fff;border-color:#4a6ad8}
.satimg[hidden]{display:none}
.cloudstat{margin:10px 0}
.cloudstat .big{display:flex;gap:10px;flex-wrap:wrap;align-items:baseline;font-size:15px;margin-bottom:6px}
.cloudstat .big b{font-size:20px}
.sitecloud{border-collapse:collapse;width:100%;font-size:13px}
.sitecloud th{text-align:left;color:#8b93a7;font-weight:500;padding:4px 6px;border-bottom:1px solid #2c3550}
.sitecloud td{padding:5px 6px;border-bottom:1px solid #1c2540}
.satwrap{position:relative;max-width:900px;margin:8px auto}
.satwrap img{width:100%;height:auto;display:block;border-radius:10px}
.satwrap .overlay{position:absolute;inset:0;width:100%;height:100%}

.top h2{font-size:18px;margin:4px 0 10px}
.sumhead{font-size:14px;font-weight:500;color:#8b93a7;margin-left:6px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
.tile{display:flex;flex-direction:column;gap:2px;background:#0f1525;border:1px solid;border-left-width:5px;border-radius:12px;padding:10px 12px;text-decoration:none;color:#e6e9f2}
.tile .tn{font-size:15px;font-weight:600}
.tile b{font-size:17px}
.tile small{color:#aab1c5;font-size:12px;line-height:1.35}

.scroll{overflow-x:auto;margin-top:8px}
.outlook{border-collapse:separate;border-spacing:4px;width:100%}
.outlook th{font-weight:500;font-size:12px;color:#8b93a7;text-align:center;line-height:1.3}
.outlook th.site{text-align:left;color:#e6e9f2;font-size:14px;white-space:nowrap;padding-right:8px}
.outlook td{text-align:center;border-radius:8px;padding:6px 4px;min-width:72px;white-space:nowrap;cursor:default}
.outlook td b{font-size:14px}
.outlook td small{display:block;color:#aab1c5;font-size:11px}
.c-good{background:#10241d;color:#3ecf8e}
.c-warn{background:#2a2110;color:#f5a524}
.c-bad{background:#241414;color:#ef6461}
.c-mute{background:#171d2f;color:#8b93a7}
.far{opacity:.72}

a{color:#7aa7ff}
footer{max-width:1280px;margin:0 auto;padding:0 20px 40px;color:#8b93a7;font-size:12px}
"""


WEEKDAY = "一二三四五六日"


def _cell(r, veto):
    series = [p for per in r["groups"].values() for p in per.values()]
    cloud = sum(p["mean"] for p in series) / len(series) if series else None
    ok = sum(p["ok"] for p in series)
    if veto:
        cls, txt = "warn", "即時否決"
    elif r["pass"]:
        cls, txt = "good", "晴朗"
    elif r["score"] >= 0.3:
        cls, txt = "warn", "不確定"
    else:
        cls, txt = "bad", "雲多"
    tip = (f'{r["label"]:%m/%d} 夜：{txt}；{r["n_groups"]} 個來源、{len(series)} 個預報序列中 {ok} 個判定晴朗；'
           f'{_moon_text(r)}' + (f'；{veto}' if veto else ""))
    small = f'雲 {cloud:.0f}%' if cloud is not None else "雲 —"
    return cls, txt, small + f'<br>月 {round(r["illum"] * 100)}%', tip, r["n_groups"]


def _outlook_table(report):
    labels = sorted({r["label"] for e in report for r in (e.get("outlook") or [])})[:8]
    if not labels:
        return ""
    head = "".join(
        f'<th class="{"far" if i >= 3 else ""}">{lb:%m/%d}<br>（{WEEKDAY[lb.weekday()]}）</th>' for i, lb in enumerate(labels))
    rows = []
    for e in report:
        vetoes = {r["label"]: r.get("veto") for r in e["nights"]}
        by = {r["label"]: r for r in (e.get("outlook") or [])}
        tds = []
        for i, lb in enumerate(labels):
            r = by.get(lb)
            far = " far" if i >= 3 else ""
            if r is None or not r["groups"]:
                tds.append(f'<td class="c-mute{far}">—<small>無資料</small></td>')
                continue
            cls, txt, small, tip, ng = _cell(r, vetoes.get(lb))
            solo = "" if ng >= 2 else ' <span title="只有 1 個預報來源">¹</span>'
            tds.append(f'<td class="c-{cls}{far}" title="{h(tip)}"><b>{txt}</b>{solo}<small>{small}</small></td>')
        rows.append(f'<tr><th class="site">{h(e["site"]["name"])}</th>{"".join(tds)}</tr>')
    return (f'<section class="card wide"><h2>未來一週夜間總覽</h2>'
            f'<div class="muted">每格：判定、夜間平均雲量、月相照明。¹ = 只有 1 個預報來源（7Timer 只預報 3 天，第 4 天之後只剩 Open-Meteo 的模型）。'
            f'<b>預報越遠越不準</b>：雲量大約 3–5 天後準確度明顯下降，淡色的格子（第 4 天起）只能當作「大概哪幾天有機會」，不要據此決定出遠門。'
            f'游標移到格子上可看細節。</div>'
            f'<div class="scroll"><table class="outlook"><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div></section>')


def _tonight(report, now):
    """最上方的「今晚」總覽：每個地點一格，一眼看出今晚能不能拍。"""
    tiles, label = [], None
    for e in report:
        v, color, why, n = _verdict(e)
        if n is not None:
            label = label or n["label"]
        if n is None:
            short, sub = "無資料", "預報來源沒有回應"
        elif v == "適合拍攝":
            short, sub = "晴朗", f"{n['n_groups']} 個來源一致度 {round(n['score'] * 100)}%"
        elif n["pass"]:
            short, sub = "預報晴朗，即時不支持", n["veto"]
        else:
            short, sub = "雲多", f"一致度僅 {round(n['score'] * 100)}%"
        series = [p for per in n["groups"].values() for p in per.values()] if n else []
        cloud = f'夜間雲量約 {sum(p["mean"] for p in series) / len(series):.0f}%' if series else ""
        moon = _moon_text(n) if n else ""
        tiles.append(f'<a class="tile" href="#site{report.index(e)}" style="border-color:{color}">'
                     f'<span class="tn">{h(e["site"]["name"])}</span>'
                     f'<b style="color:{color}">{h(short)}</b>'
                     f'<small>{h(sub)}</small><small>{h(cloud)}</small><small>{h(moon)}</small></a>')
    night = f"{label:%m/%d} 夜" if label else "今晚"
    ok = sum(1 for e in report if _verdict(e)[0] == "適合拍攝")
    head = f"{ok} 個地點適合拍攝" if ok else "目前沒有適合拍攝的地點"
    return (f'<section class="wide top"><h2>{night}總覽 <span class="sumhead">{head}</span> '
            f'<span class="sumhead">判定時間 {_ago(now, "", 90)}</span></h2>'
            f'<div class="tiles">{"".join(tiles)}</div></section>')


# 台灣本島簡化輪廓（備用，只在找不到海岸線檔時使用）
_CRUDE = [(121.54, 25.30), (121.75, 25.15), (121.93, 25.00), (121.87, 24.60), (121.62, 24.00), (121.37, 23.10),
          (121.15, 22.75), (120.90, 22.35), (120.85, 21.90), (120.70, 22.00), (120.60, 22.35), (120.27, 22.60),
          (120.10, 23.00), (120.15, 23.45), (120.15, 23.75), (120.50, 24.25), (120.70, 24.60), (120.90, 24.85),
          (121.05, 25.05), (121.40, 25.18)]


def _load_coast():
    """海岸線：Natural Earth 10m（公有領域），已裁成台灣周邊（coast_taiwan.json）。
    回傳 (所有線段, 台灣本島的輪廓)；本島 = 落在台灣範圍內點數最多的那一條線。"""
    f = Path(__file__).with_name("coast_taiwan.json")
    try:
        import json
        lines = [[tuple(pt) for pt in ln] for ln in json.loads(f.read_text(encoding="utf-8"))]
    except Exception:  # noqa: BLE001
        return [], _CRUDE
    island = max((ln for ln in lines if all(21.5 <= la <= 25.6 and 119.8 <= lo <= 122.3 for lo, la in ln)),
                 key=len, default=None)
    return lines, island or _CRUDE


COAST_LINES, TAIWAN_OUTLINE = _load_coast()


def _taiwan_sat_block(sat, report, outdir, stats=None):
    """全台衛星雲圖：台灣周邊的紅外線圖，疊上台灣輪廓、各拍攝地點與經緯線。"""
    if not sat:
        return ""
    if not sat.get("ok"):
        return (f'<section class="card wide"><h2>全台衛星雲圖</h2>'
                f'<div class="muted">無法取得：{h(sat.get("why", ""))}</div></section>')
    img = sat["img"]
    img.save(outdir / "img" / "sat_taiwan_ir.png", optimize=True)
    live.cloud_map(sat)[0].save(outdir / "img" / "sat_taiwan_cloud.png", optimize=True)
    W, H = img.size
    (la1, la0), (lo0, lo1), step = (sat["lat"][1], sat["lat"][0]), sat["lon"], sat["step"]
    X = lambda lon: (lon - lo0) / step  # noqa: E731
    Y = lambda lat: (la1 - lat) / step  # noqa: E731
    out = [f'<svg viewBox="0 0 {W} {H}" class="overlay" preserveAspectRatio="xMidYMid meet">']
    for lat in range(int(la0) + 1, int(la1) + 1, 2):
        out.append(f'<line x1="0" y1="{Y(lat):.0f}" x2="{W}" y2="{Y(lat):.0f}" stroke="#fff" stroke-opacity=".18"/>'
                   f'<text x="4" y="{Y(lat) - 4:.0f}" fill="#fff" fill-opacity=".6" font-size="13">{lat}°N</text>')
    for lon in range(int(lo0) + 1, int(lo1) + 1, 2):
        out.append(f'<line x1="{X(lon):.0f}" y1="0" x2="{X(lon):.0f}" y2="{H}" stroke="#fff" stroke-opacity=".18"/>'
                   f'<text x="{X(lon) + 3:.0f}" y="{H - 5}" fill="#fff" fill-opacity=".6" font-size="13">{lon}°E</text>')
    for ln in COAST_LINES:  # 真實海岸線（本島以外的陸地／島嶼用較細的線）
        pts = " ".join(f"{X(lo):.1f},{Y(la):.1f}" for lo, la in ln)
        out.append(f'<polyline points="{pts}" fill="none" stroke="#ffd34d" stroke-width="{1.5 if ln is TAIWAN_OUTLINE else 0.8}" '
                   f'stroke-opacity="{.95 if ln is TAIWAN_OUTLINE else .5}" stroke-linejoin="round"/>')
    if not COAST_LINES:
        pts = " ".join(f"{X(lo):.1f},{Y(la):.1f}" for lo, la in TAIWAN_OUTLINE)
        out.append(f'<polygon points="{pts}" fill="none" stroke="#ffd34d" stroke-width="1.6" stroke-opacity=".9"/>')
    for e in report:
        st = e["site"]
        n = (e["nights"] or [None])[0]
        col = MUTE if n is None else (GOOD if n["pass"] and not n.get("veto") else WARN if n["pass"] else BAD)
        x, y = X(st["lon"]), Y(st["lat"])
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{col}" stroke="#000" stroke-width="1.5"/>')
    # 標籤（避開重疊：相距約 8 公里內的地點合併成一個標籤，例如鳶峰／昆陽、冷水坑／鞍部）
    groups = []
    for e in report:
        st = e["site"]
        for g in groups:
            if math.hypot(st["lat"] - g[0]["lat"], st["lon"] - g[0]["lon"]) < 0.08:
                g.append(st)
                break
        else:
            groups.append([st])
    for g in groups:
        name = g[0]["name"]
        for st in g[1:]:
            name += "／" + st["name"].removeprefix("陽明山" if name.startswith("陽明山") else "")
        x, y = X(g[0]["lon"]), Y(g[0]["lat"])
        left = g[0]["name"] in ("大雪山", "塔塔加")
        dy = {"福壽山": -1, "鳶峰": 13}.get(g[0]["name"], 4)  # 福壽山和鳶峰南北很近，一個往上、一個往下
        out.append(f'<text x="{x + (-9 if left else 9):.1f}" y="{y + dy:.1f}" fill="#fff" font-size="14" font-weight="600" '
                   f'text-anchor="{"end" if left else "start"}" stroke="#000" stroke-width="3" paint-order="stroke">'
                   f'{h(name)}</text>')
    out.append("</svg>")
    # ---- 雲量數字
    stat_html = ""
    if stats:
        tw = stats["taiwan"]
        rows = []
        for e in report:
            st = e["site"]
            x = stats["sites"].get(st["name"])
            if not x:
                rows.append(f'<tr><td>{h(st["name"])}</td><td colspan="2" class="muted">沒有氣溫資料，無法判斷</td></tr>')
                continue
            cls_, word = (BAD, "有雲") if x["cloud"] >= 40 else (WARN, "部分有雲") if x["cloud"] >= 10 else (GOOD, "未見雲")
            rows.append(f'<tr><td>{h(st["name"])}</td><td><b style="color:{cls_}">{x["cloud"]}%</b> {word}</td>'
                        f'<td class="muted">氣溫 {x["air"]:.0f}°C，雲頂比這冷 6°C 以上才算</td></tr>')
        stat_html = (f'<div class="cloudstat"><div class="big"><span>全台中高雲覆蓋 <b>{tw["mid"] + tw["high"]}%</b></span>'
                     f'<span class="muted">（高雲 {tw["high"]}%、中雲 {tw["mid"]}%；範圍為台灣本島向外約 12 公里）</span></div>'
                     f'<table class="sitecloud"><thead><tr><th>地點</th><th>周圍 25 公里的衛星雲量</th><th></th></tr></thead>'
                     f'<tbody>{"".join(rows)}</tbody></table></div>')
    txt = (f'衛星圖時間 {_ago(sat["time"], "", 90)}，Himawari-9 第 13 頻道（10.4µm 紅外線），約 1.6 公里／像素。'
           f'<b>紅外線圖</b>：看的是溫度，不是可見光；越亮＝越冷＝雲頂越高，黃、青色是 -30°C 以下的高雲。'
           f'<b>雲分類圖</b>：白＝高雲（&lt; -30°C）、藍＝中雲（-30～-10°C）。'
           f'黃色線是海岸線（Natural Earth 10m），圓點顏色對應各地點今晚的判定。'
           f'<b>限制</b>：只有一個紅外線頻道，貼地的低雲、霧、雲海分不出來（夜間山區地表本來就很冷，硬分類只會誤判），'
           f'所以「雲量」是中高雲，以及和地點同高度或更高的雲；低雲請看測站與相機。')
    return (f'<section class="card wide"><h2>全台衛星雲圖</h2>'
            f'<div class="tabs"><button class="tab on" data-show="ir">紅外線</button>'
            f'<button class="tab" data-show="cloud">雲分類（真實雲量）</button></div>'
            f'<div class="satwrap"><img class="satimg" data-k="ir" src="img/sat_taiwan_ir.png" width="{W}" height="{H}" alt="台灣周邊紅外線衛星圖">'
            f'<img class="satimg" data-k="cloud" src="img/sat_taiwan_cloud.png" width="{W}" height="{H}" alt="台灣周邊雲分類圖" hidden>'
            f'{"".join(out)}</div>{stat_html}<div class="muted">{txt}</div></section>')


def render(report, conf, now, outdir, tw_sat=None, tw_stats=None):
    outdir = Path(outdir)
    (outdir / "img").mkdir(parents=True, exist_ok=True)
    cards = []
    for idx, e in enumerate(report):
        site = e["site"]
        label, color, why, _ = _verdict(e)
        parts = [f'<h2>{h(site["name"])}<span class="elev">海拔約 {site.get("elev", "?")} m</span></h2>',
                 f'<div class="verdict" style="border-color:{color}"><b style="color:{color}">{h(label)}</b>'
                 f'<span class="why">{h(why)}</span></div>']
        for r in e["nights"]:
            h0, h1 = r["hours"][0]["t"], r["hours"][-1]["t"] + timedelta(hours=1)
            tag = ""
            if r["pass"] and r.get("veto"):
                tag = f' <span class="badge" style="background:{WARN}">即時否決</span>'
            elif r["pass"]:
                tag = f' <span class="badge" style="background:{GOOD}">晴朗</span>'
            parts.append(f'<div class="night"><span class="t">{r["label"]:%m/%d} 夜</span>{tag} '
                         f'<span class="m">暗夜 {h0:%H:%M}–{h1:%H:%M}（{len(r["hours"])} 小時）· '
                         f'各來源一致度 {round(r["score"] * 100)}%（{r["n_groups"]} 個來源）</span>'
                         f'<div class="m">{h(_moon_text(r))}</div><div>{_pills(r)}</div></div>')
        parts.append('<div class="sec">未來逐時平均雲量（深色底 = 天文暗夜；綠 ≤30%、橘 ≤60%、紅 &gt;60%）</div>')
        parts.append(_timeline_svg(e["timeline"]))
        lv = e.get("live")
        if lv:
            parts.append('<div class="sec">現在的狀況（即時）</div>')
            parts.append(_sat_block(lv["sat"], idx, outdir, site))
            parts.append(_obs_block(lv["obs"]))
            parts.append(_cam_block(lv["cams"], idx, outdir, site, now,
                                    hotlink=conf.get("dashboard", {}).get("hotlink_cams", True)))
        cards.append(f'<section class="card" id="site{idx}">{"".join(parts)}</section>')

    # 只列這次真的有資料的來源（沒設 key 的 CWA／Windy 會自動略過，不列）
    used = list(dict.fromkeys(g for e in report for r in e["nights"] for g in r["groups"]))
    src_names = "、".join(used) if used else "無"
    doc = f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>星空天氣儀表板</title><style>{CSS}</style></head>
<body><header><h1>星空天氣儀表板</h1>
<div class="sub">判定與資料更新於 {now:%Y-%m-%d} {_ago(now, "", 90)}（台灣時間，約每 30 分鐘重算一次；攝影機畫面是即時的，判定不是）· 預報來源：{h(src_names)}</div></header>
<main>{_tonight(report, now)}{_taiwan_sat_block(tw_sat, report, outdir, tw_stats)}{_outlook_table(report)}{"".join(cards)}</main>
<footer>預報是模型輸出，山區雲況本來就難預測；「即時」資料（衛星約 20–30 分鐘延遲、測站每 10–60 分鐘更新、
攝影機畫面為擷取當下的一張）只用來否決預報，不能保證晴朗。標示「代用」的測站或影像不在拍攝地點本地。
除了攝影機畫面（直接嵌入原始來源、每分鐘重新載入），其餘內容在每次排程執行時更新。<br>
資料來源：Open-Meteo、7Timer!、Natural Earth（海岸線，公有領域）、中央氣象署開放資料、Himawari-9 衛星圖（RAMMB／CIRA SLIDER，JMA）、
臺北天文館、國立中央大學鹿林天文台、陽明山國家公園管理處。本頁與上述單位無關。</footer>
<script>
setInterval(function () {{
  document.querySelectorAll("img.live").forEach(function (im) {{
    var b = im.dataset.base; im.src = b + (b.indexOf("?") < 0 ? "?" : "&") + "t=" + Date.now();
  }});
}}, 60000);
document.querySelectorAll(".tab").forEach(function (b) {{
  b.addEventListener("click", function () {{
    document.querySelectorAll(".tab").forEach(function (x) {{ x.classList.toggle("on", x === b); }});
    document.querySelectorAll(".satimg").forEach(function (im) {{ im.hidden = im.dataset.k !== b.dataset.show; }});
  }});
}});
function fmtAgo(el) {{
  var ts = +el.dataset.ts * 1000, d = new Date(ts), m = Math.round((Date.now() - ts) / 60000);
  var hh = ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
  var ago = m < 1 ? "剛剛" : m < 90 ? m + " 分鐘前" : (m / 60).toFixed(1) + " 小時前";
  el.textContent = (el.dataset.label || "") + hh + "（" + ago + "）";
  var stale = el.dataset.stale && m > +el.dataset.stale;
  el.classList.toggle("stale", !!stale);
  var fig = el.closest("figure.cam");
  if (fig) {{ var n = fig.querySelector(".stalenote"); if (n) {{ n.hidden = !stale; n.textContent = "⚠ 這個判定是 " + ago + " 的畫面，上方即時畫面可能已經不同；判定約每 30 分鐘更新一次。"; }} }}
}}
function tickAgo() {{ document.querySelectorAll(".ago").forEach(fmtAgo); }}
tickAgo(); setInterval(tickAgo, 30000);
function stampFrame(im) {{
  var t = im.parentNode.querySelector(".frametime"), d = new Date();
  if (t) t.textContent = "上圖載入於 " + ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2) + ":" + ("0" + d.getSeconds()).slice(-2) + "（畫面本身的時間以影像上的時間為準）";
}}
document.querySelectorAll("img.live").forEach(function (im) {{ im.addEventListener("load", function () {{ stampFrame(im); }}); if (im.complete) stampFrame(im); }});
function failed(im) {{
  var d = document.createElement("div"); d.className = "muted";
  d.textContent = "畫面暫時載入不了，請開啟即時來源"; im.replaceWith(d);
}}
document.querySelectorAll("img.live").forEach(function (im) {{
  im.addEventListener("error", function () {{ failed(im); }}, {{once: true}});
  if (im.complete && im.naturalWidth === 0) failed(im);
}});
</script>
</body></html>"""
    (outdir / "index.html").write_text(doc, encoding="utf-8")
    print(f"儀表板已產生：{outdir / 'index.html'}")
