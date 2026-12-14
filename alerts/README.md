# 星空天氣通知（clear-sky-taiwan）

定時檢查台灣幾個深空拍攝地點的夜間天氣，多個預報來源都說晴朗、而且即時影像沒有反對時，用 ntfy 推播到手機；
同時產生一個儀表板網頁（今晚各地點總覽、未來一週、衛星雲圖、測站、攝影機）。

- 儀表板：https://siemens28966.github.io/clear-sky-taiwan/
- 程式碼：https://github.com/siemens28966/clear-sky-taiwan
- 檔案：`watch.py`（主程式、預報、判斷、通知）、`live.py`（衛星、測站、攝影機）、`dashboard.py`（網頁）、
  `config.json`（設定）、`coast_taiwan.json`（海岸線）

## 運作方式

- **地點**：`config.json` 的 `sites`（鳶峰、昆陽、大雪山、塔塔加、陽明山鞍部）。座標與海拔想精準可以自己改。
  - 大雪山目前用的是大雪山森林遊樂區的座標，**打算改標在大雪山林道 50K**，座標還沒取得（見〈待辦〉）。
  - 高山站的 `low_cloud_weight` 設 0～0.3：雲海在腳下，低雲不算；陽明山鞍部設 1.0，低雲照算。
- **預報來源**（各算一票，每個來源的內部票數取平均，避免模型多的來源灌票）：
  - **Open-Meteo**：ECMWF、GFS、ICON、JMA 四個模型的分層雲量，預報約 9 天（免費，不用 key）。所有地點合併成一次請求，並會重試，避免 GitHub 共用 IP 被限流。
  - **7Timer!**：天文用預報，只有 3 天（免費，不用 key）。
  - **CWA 中央氣象署**：鄉鎮天氣現象（要 `CWA_API_KEY`，沒設就略過）。
  - **Windy**：Point Forecast API（要 `WINDY_API_KEY`，沒設就略過）。
- **判斷**：只看天文暗夜（太陽低於地平線 18°）。某個序列「至少 `min_clear_hours` 小時雲量 ≤ `clear_cloud_pct`%」就算晴朗；
  至少 `min_sources` 個來源可用，且一致度 ≥ `min_vote_ratio` 才算預報晴朗。
- **看多遠**：`horizon_hours`（預設 40）內開始的夜晚才會評估推播，而且一律用「整晚」評估。
  12 月暗夜約 19:00 開始，所以第一次「預報晴朗」通知大約在**拍攝前一天凌晨 03:00 之後的第一次排程**（03:17 左右）。
  想晚一點通知就調小，例如 24。
- **月光**：只在通知裡標示（無月光小時數、月相照明），不影響是否推播。

## 通知規則

`state.json` 記錄每個地點每一晚上次通知時的狀態（晴朗／轉差）。

| 上次通知 | 現在 | 結果 |
|---|---|---|
| 沒通知過 | 晴朗 | 通知「預報晴朗」 |
| 沒通知過 | 不適合 | 不通知（不吵你） |
| 晴朗 | 轉差 | 通知「狀況轉差」並說明原因 |
| 轉差 | 又轉晴 | 通知「再次轉晴」 |
| 狀態沒變 | | 不重複 |

- 「轉差」＝即時資料否決，或多數預報明顯改判（一致度 ≤ 40%）。
- 防呆：預報來源暫時抓不到不算轉差；預報壓在門檻附近跳動時，要明顯變差才算；每個地點每晚最多通知 `max_notifications_per_night`（預設 6）次。
- **連續確認**：轉差／再次轉晴要連續 `confirm_checks`（預設 2）次檢查都成立才通知（`confirm_window_min` 內），避免星星數或雲量在門檻附近來回跳動時狂發通知。第一次的「預報晴朗」不用等。
- 一次執行裡的所有結果合併成一則通知。舊格式的 `state.json`（只存時間字串）會被當成「通知過晴朗」。

## 即時影像（只用來否決）

預報晴朗後，若那一晚在 `veto_within_hours`（預設 6 小時）內開始或已經開始，會再看「現在」的天空；
有明確的雲就**否決**（轉差通知會說明原因）。更遠的夜晚雲況還會變，不用現況否決。
即時資料只否決、不加分：沒看到雲不代表晴朗。

- **衛星**：Himawari-9 第 13 頻道（10.4µm 紅外線），RAMMB SLIDER 圖塊，免費免 key，約 20–30 分鐘延遲。
  地點周圍約 10 公里內，亮度溫度比目前氣溫冷 `cold_margin`（預設 6°C）以上的像素占 40% 以上，判定有中高雲。
  **限制**：看不到貼地的低雲和霧。對高山站是好事（雲海在腳下），對陽明山鞍部這類低海拔站，衛星抓不到低雲。
- **氣象署即時測站**（`obs`，免 key）：氣象署網站會擋程式，但開放資料檔放在 S3（`cwaopendata.s3.ap-northeast-1.amazonaws.com`），不需要授權碼。
  測站的「天氣現象」含雨／靄／霧／雪／雷／雹／陰就否決。整點資料的天氣現象常晚幾分鐘才補上，缺的時候顯示「暫無資料」，不當成否決也不當成找不到測站。
  離地點 1.5 公里以上的測站，會標註「代用測站：距幾公里、海拔幾公尺」。
  - 鳶峰、昆陽：昆陽站（C0H990，不到 1 公里）、合歡山站（A0Z080）
  - 塔塔加：鹿林山站（C0H9Z0）　大雪山：雪山橋站（C0FB20，海拔 2006 m）　陽明山鞍部：鞍部站（466910，本地）
  - 想換測站：到 `https://cwaopendata.s3.ap-northeast-1.amazonaws.com/Observation/O-A0001-001.json` 找站號與座標。雨量欄位是累積值，不拿來判斷。
- **攝影機**（`webcams`）：填圖片網址（`url`）或 YouTube 直播影片 ID（`youtube`，直接抓即時縮圖，不需要 yt-dlp）。
  - **`"method": "stars"`（本機數星星，不用 API）**：圓形範圍內的星星數 ≥ `stars_clear` 晴朗、< `stars_overcast` 雲太多（否決）。太陽高於 −12° 時不判斷。
    - 鳶峰：臺北天文館全天域直播（`WPyTRZKGgNk`），晴朗約 213–316 顆；已用真實有雲畫面（216 → 127 → 39 → 13）把門檻調成 ≥150 晴朗、<60 否決。
    - 塔塔加：**鹿林天文台**全天域相機（離塔塔加約 5 公里，`"proxy": true`，通知會標註代用），晴朗約 2,370–2,960 顆，門檻 ≥1500／<700。
    - `max_age_min`：影像超過這麼多分鐘沒更新（相機當機）就不採用。
  - **省略 `method`（用 Claude 看圖）**：需要 `ANTHROPIC_API_KEY`；沒有 key 就略過。陽明山鞍部的**二子坪**監視器（`d9KuXrPCWYU`，代用）屬於這種，目前沒有 key，所以不會判斷，只在儀表板顯示畫面。
  - **校正門檻**：`python alerts/live.py` 會數一次星星並把畫面存到 `alerts/snap/`。月光很亮的夜晚星星數會自然變少。
  - 昆陽、大雪山目前沒有相機；昆陽離鳶峰很近，但先不代用鳶峰相機。
- **代用資料一律標註**：代用的測站、影像，通知和儀表板都會寫出來。

## 儀表板網頁

```powershell
python alerts/watch.py --dashboard --dry-run   # 只產生網頁，不推播、不記錄
python alerts/watch.py --dashboard             # 正式執行（推播）並同時更新網頁
```

輸出在 `alerts/dashboard/`（`index.html`＋`img/`），雙擊 `index.html` 就能看，手機版面也能用。從上到下：

1. **今晚總覽**：每個地點一格（晴朗／雲多／預報晴朗但即時資料不支持），點格子跳到詳細資料。
2. **全台衛星雲圖**：Himawari-9 紅外線重新投影成經緯度等距的台灣周邊圖（北緯 19–28.5°、東經 115–127°），
   疊上海岸線、經緯線和各地點（圓點顏色＝今晚判定）。可切換「紅外線」與「雲分類」，並列出全台中高雲覆蓋率，
   以及各地點周圍 25 公里的衛星雲量（雲頂比地點氣溫冷 6°C 以上的比例）。
   只有一個紅外線頻道，貼地低雲、霧、雲海分不出來，所以雲量是中高雲，以及和地點同高度或更高的雲。
   曾試過把偏暖的雲也分類，但夜間山區地表本來就冷，晴朗的鳶峰會被標成 66% 有雲，所以拿掉。
3. **未來一週夜間總覽**：5 個地點 × 8 個夜晚，每格有判定、夜間平均雲量、月相。7Timer 只有 3 天，第 4 天之後只剩 Open-Meteo（標 ¹），
   預報越遠越不準（約 3–5 天後明顯下降），只能看「大概哪幾天有機會」。一週表只供參考，推播仍用 `min_sources` 的標準。
4. **各地點卡片**：判定與原因、各預報來源雲量、逐時雲量圖、測站現況、衛星裁切、攝影機畫面（直接嵌入原始來源，每分鐘重新載入）。

- **時間標示**：攝影機畫面是即時的（每分鐘重新載入），但判定只在排程執行時算一次（約每 30 分鐘），兩者的時間本來就不同。
  所以每台相機都會標「判定所用畫面：HH:MM（N 分鐘前）」，超過 60 分鐘會變橘色並提醒「上方即時畫面可能已經不同」；
  畫面下方顯示「載入於 HH:MM:SS」，畫面本身的時間請看影像上的時間。頁首、今晚總覽、衛星圖也都標了資料時間。
- 海岸線：`coast_taiwan.json` 是 Natural Earth 10m 海岸線（公有領域）裁出的台灣周邊（約 57 KB）。
- 攝影機畫面是嵌入原始來源，不另外存檔重新散佈。
- VS Code 裡可用預覽伺服器 `dashboard`（`.claude/launch.json`）。

## 部署

**GitHub Actions（現在採用）**：`.github/workflows/clear-sky-taiwan.yml`，每 30 分鐘（每小時的 17、47 分）執行一次，也可手動觸發。
流程：執行 `watch.py --dashboard` → 把 `state.json` 存進 Actions 快取（跨次執行去重）→ 部署 `alerts/dashboard` 到 GitHub Pages。
- Settings → Secrets and variables → Actions：`NTFY_TOPIC`（必填）、`CWA_API_KEY`、`WINDY_API_KEY`（選填）。
- Settings → Pages → Source 選 GitHub Actions。免費帳號要放 Pages 需要公開 repo。
- **公開 repo 閒置 60 天，GitHub 會自動停掉排程**；到 Actions 頁面手動重新啟用即可。
- repo 是公開的：不要把 `.env`、ntfy 主題名稱或任何 key 放進去（`.gitignore` 已排除）。

**這台 Windows 電腦**（電腦要開著）：用工作排程器每 30 分鐘跑一次，動作填 `python "<專案路徑>\alerts\watch.py"`，並設定系統環境變數 `NTFY_TOPIC`。

## 第一次設定

1. 手機裝 **ntfy** App（iOS / Android），訂閱一個自取的主題名稱。**名稱等於密碼**，要夠長夠隨機：

   ```powershell
   python -c "import secrets; print('stars-' + secrets.token_urlsafe(12))"
   ```

2. 本機測試（`.env` 放在 `alerts/.env`，格式 `NTFY_TOPIC=名稱`，已被 `.gitignore` 排除）：

   ```powershell
   python alerts/watch.py --test-notify
   python alerts/watch.py --dry-run
   ```

## 常用參數與設定

- 指令：`--dry-run` 只評估不推播；`--force` 忽略已通知記錄；`--test-notify` 送測試通知；`--dashboard [目錄]` 產生網頁。
- `config.json`：`horizon_hours`（推播提前量）、`outlook_hours`（一週表長度，192）、`min_clear_hours`、`clear_cloud_pct`、
  `min_vote_ratio`、`min_sources`、`max_notifications_per_night`、`live.cold_margin`、`live.veto_within_hours`、`dashboard.hotlink_cams`。

## 待辦與已知限制

- **大雪山 50K 座標**：還沒取得。目前暫用遊樂區座標（24.2448°N、120.975°E，海拔 2100 m）。取得 50K 的座標與海拔後，只要改 `config.json` 裡大雪山的 `lat`、`lon`、`elev`；
  若海拔和雪山橋站（2006 m）差很多，測站會自動標成「代用」。
- **CWA 鄉鎮預報與 Windy**：程式碼沒用真的 key 測過。
- **星星門檻**：只用少數幾個夜晚校正，月亮很亮、霧很薄的情況還沒驗證；發現誤判就用 `python alerts/live.py` 看數字再調。
- **二子坪**：沒有 `ANTHROPIC_API_KEY`，Claude 看圖那一步只用模擬回應測過；也沒有簡單可靠的本機判斷法。
- **大雪山、昆陽**沒有相機。
- 氣象署網站的衛星雲圖會擋程式（403），所以改用 Himawari 原始圖塊。
- 衛星「冷雲頂」是經驗門檻，地面輻射冷卻可能讓晴朗夜晚輕微誤判；晴天被否決就調高 `cold_margin`。
- 預報是模型輸出，山區雲況本來就難預測；通知是「值得出門的機會」，不是保證。
