# clear-sky-taiwan

多個來源（預報、衛星、氣象署測站、全天域相機）判斷台灣幾個拍攝地點今晚是否晴朗，
晴朗時用 ntfy 推播到手機，並產生儀表板網頁（GitHub Pages）。

說明、設定與限制見 [alerts/README.md](alerts/README.md)。

- 排程：`.github/workflows/clear-sky-taiwan.yml`（每 2 小時）
- 需要的 Secret：`NTFY_TOPIC`（必填）；`CWA_API_KEY`、`WINDY_API_KEY`（選填）
- 預報是模型輸出，不保證晴朗；與資料來源單位無關。
