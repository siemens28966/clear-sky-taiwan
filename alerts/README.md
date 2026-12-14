# 星空天氣通知

定時檢查幾個拍攝地點的夜間預報，多個來源都說晴朗時，用 ntfy 推播到手機。

## 運作方式

- **地點**：`config.json` 的 `sites`（鳶峰、昆陽、大雪山、塔塔加、陽明山鞍部）。座標是估的，差幾公里沒關係，想精準可以自己改。
- **來源**（各算一票，每個來源的內部票數取平均，避免模型多的來源灌票）：
  - **Open-Meteo**：ECMWF、GFS、ICON、JMA 四個模型的分層雲量（免費，不用 key）
  - **7Timer!**：天文用預報（免費，不用 key）
  - **CWA 中央氣象署**：鄉鎮天氣現象（要 `CWA_API_KEY`，沒設就略過）
  - **Windy**：Point Forecast API（要 `WINDY_API_KEY`，沒設就略過）
- **判斷**：只看天文暗夜（太陽低於地平線 18°）。高山站的低雲（雲海）不算，中高雲照算。
  某個序列「至少 `min_clear_hours` 小時雲量 ≤ `clear_cloud_pct`%」就算晴朗；
  至少 `min_sources` 個來源可用，且一致度 ≥ `min_vote_ratio` 才推播。
- **月光**：只在通知裡標示（無月光小時數、月相照明），不影響是否推播。
- **狀態改變才再通知**：`state.json` 記錄每個地點每一晚上次通知時的狀態（晴朗／轉差）。
  - 沒通知過、現在晴朗 → 通知「預報晴朗」；沒通知過、現在不適合 → 不通知（不吵你）。
  - 上次通知晴朗、現在轉差（即時資料否決，或多數預報明顯改判）→ 通知「狀況轉差」並說明原因。
  - 轉差之後又轉晴 → 通知「再次轉晴」。狀態沒變就不重複。
  - 防呆：預報來源暫時抓不到不算轉差；預報剛好壓在門檻上來回跳動時，要明顯變差（一致度 ≤ 40%）才算；
    每個地點每晚最多通知 `max_notifications_per_night`（預設 6）次。
  - 一次執行裡的所有結果會合併成一則通知。

## 即時影像（第二階段）

預報說晴朗之後，如果那一晚在 `veto_within_hours`（預設 6 小時）內開始或已經開始，會再看「現在」的天空；
有明確的雲就**否決這次推播**（不記錄，下次執行會再檢查）。更遠的夜晚雲況還會變，不用現況否決。

- **衛星**（`live.py`）：Himawari-9 第 13 頻道（10.4µm 紅外線），資料來自 RAMMB SLIDER，免費不用 key，約有 20–30 分鐘延遲。
  地點周圍約 10 公里裡，亮度溫度比目前氣溫冷 `cold_margin`（預設 6°C）以上的像素占 40% 以上，就判定有中高雲。
  灰階換算依官方色條反推，用海面晴空驗證過（約 24°C）。
  **限制**：看不到貼地的低雲和霧。對高山站這是好事（雲海在腳下），但對陽明山鞍部這類低海拔站，衛星抓不到低雲。
  所以衛星只用來否決，不會因為「衛星沒看到雲」而讓預報變成晴朗。
- **氣象署即時測站**（`obs`，免 key）：氣象署網站會擋程式，但它的開放資料檔放在 S3（`cwaopendata.s3.ap-northeast-1.amazonaws.com`），
  不需要授權碼。每個地點在 `config.json` 的 `obs` 填附近測站的站號；測站目前的「天氣現象」含雨／靄／霧／雪／雷／陰就否決推播。
  離地點 1.5 公里以上的測站，通知會標註「代用測站：距幾公里、海拔幾公尺」。
  - 鳶峰、昆陽：昆陽站（C0H990，離昆陽不到 1 公里）、合歡山站（A0Z080）
  - 塔塔加：鹿林山站（C0H9Z0）　大雪山：雪山橋站（C0FB20，約 5 公里、海拔 2006m）　陽明山鞍部：鞍部站（466910，本地）
  - 想換測站：到 `https://cwaopendata.s3.ap-northeast-1.amazonaws.com/Observation/O-A0001-001.json` 找站號與座標。
  - 注意：測站的雨量欄位是累積值，不拿來判斷，只看「天氣現象」文字。
- **攝影機**：在 `config.json` 的 `webcams` 填圖片網址（`url`）或 YouTube 直播的影片 ID（`youtube`）。
  YouTube 直播不需要 yt-dlp：直接抓它持續更新的即時縮圖（`maxresdefault_live.jpg`，1280×720）。兩種判斷方式：
  - **`"method": "stars"`（本機數星星，不用 API、免費）**：適合全天域星空相機。圓形範圍內的星星數 ≥ `stars_clear`
    = 晴朗、< `stars_overcast` = 雲太多（會否決推播），中間是部分有雲。太陽高於 −12° 時天還沒黑，不判斷。
    鳶峰使用臺北天文館全天域直播（`WPyTRZKGgNk`），晴朗夜晚實測約 213–216 顆。
    塔塔加使用**鹿林天文台**全天域相機（離塔塔加約 5 公里，`"proxy": true`，通知會標註代用），
    晴朗夜晚實測約 2,370 顆（影像解析度高，數字比鳶峰大很多，所以門檻各自設定）。
    `max_age_min` 設定後，影像超過這麼多分鐘沒更新（相機當機）就不採用。
  - **省略 method（用 Claude 看圖）**：需要環境變數 `ANTHROPIC_API_KEY`（可放在 `alerts/.env`）。沒有 key 就略過。
    陽明山鞍部設了**二子坪**停車場監視器（`d9KuXrPCWYU`）作為代用（`"proxy": true`），通知會標註
    「二子坪影像代用，非陽明山鞍部本地」。這台是一般監視器，沒有簡單可靠的本機判斷法，所以沒有 key 時不會執行。
  - **校正星星門檻**：`python alerts/live.py` 會數一次星星並把當下畫面存到 `alerts/snap/`。有雲的夜晚多跑幾次，
    看星星數掉到多少，再調整 `stars_clear`、`stars_overcast`。月光很亮的夜晚星星數會自然變少。

## 儀表板網頁

```powershell
python alerts/watch.py --dashboard --dry-run   # 只產生網頁，不推播、不記錄
python alerts/watch.py --dashboard             # 正式執行（推播）並同時更新網頁
```

輸出在 `alerts/dashboard/`：`index.html`＋`img/`（衛星裁切與攝影機畫面）。雙擊 `index.html` 就能看，手機版面也能用。
每個地點一張卡片：今晚判定與原因、各預報來源雲量、未來逐時雲量圖、氣象署測站現況、衛星雲圖裁切、攝影機畫面
（擷取當下的一張，附「開啟即時來源」連結）。這是靜態頁面，要重新執行指令才會更新。
VS Code 裡也可以用預覽伺服器 `dashboard`（`.claude/launch.json`）。

## 第一次設定

1. 手機裝 **ntfy** App（iOS / Android），訂閱一個自取的主題名稱。名稱等於密碼，要夠長夠隨機，例如：

   ```powershell
   python -c "import secrets; print('stars-' + secrets.token_urlsafe(12))"
   ```

2. 本機測試：

   ```powershell
   $env:NTFY_TOPIC = "上面產生的名稱"
   python alerts/watch.py --test-notify
   python alerts/watch.py --dry-run
   ```

## 排程執行（二選一）

**A. GitHub Actions（不用開電腦）**：把專案推到 GitHub，在 Settings → Secrets and variables → Actions 新增 `NTFY_TOPIC`（必填）、`CWA_API_KEY`、`WINDY_API_KEY`（選填）。排程設定在 `.github/workflows/clear-sky-taiwan.yml`，預設每 2 小時一次。要放儀表板網頁（GitHub Pages）的話，免費帳號需要公開 repo；公開 repo 閒置 60 天後 GitHub 會停掉排程。

**B. 這台 Windows 電腦**（電腦要開著）：用工作排程器每 2 小時跑一次，動作填
`python "<專案路徑>\alerts\watch.py"`，並在系統環境變數設定 `NTFY_TOPIC`。

## 常用參數

`--dry-run` 只評估不推播；`--force` 忽略「已通知過」；`--test-notify` 送測試通知。

## 目前限制

- CWA 與 Windy 的程式碼尚未用真的 key 測試過（Open-Meteo、7Timer、推播流程已用真實資料測過）。
- 星星計數法只用一個晴朗夜晚的畫面校正，雲的情況是用模擬（模糊、加霧）驗證的，**還沒看過真實有雲的畫面**。
  第一次遇到有雲的夜晚，建議跑 `python alerts/live.py` 看實際數字。
- 二子坪的 Claude 看圖判斷：影像抓取已驗證，但送去 Claude 的那一步因為沒有 API key，只用模擬回應測過。
- 氣象署（CWA）網站的衛星雲圖會擋程式存取（回 403），所以改用 Himawari 原始圖塊。
- 衛星的「冷雲頂」判斷是經驗門檻，可能在晴朗夜晚輕微誤判（地面輻射冷卻會讓地表看起來偏冷）；如果發現晴天被否決，調高 `cold_margin`。
- 預報是模型輸出，山區雲況本來就難預測；通知是「值得出門的機會」，不是保證。

## 儀表板總覽

- 最上方是「今晚各地點」總覽：每個地點一格，顯示晴朗／雲多／預報晴朗但即時資料不支持。
- 其下是「未來一週夜間總覽」（8 個夜晚）。7Timer 只預報 3 天，第 4 天之後只剩 Open-Meteo 的模型（標 ¹），且預報越遠越不準，只能當作參考；推播仍用原本標準（至少 `min_sources` 個來源）。
