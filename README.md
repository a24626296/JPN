# JPN-quiz 🇯🇵

把 **YouTube 日文影片**或 **Threads 日文貼文**變成可以邊看邊練習的線上複習頁面。
由 GitHub Actions 呼叫 Gemini 出題,部署到 GitHub Pages,手機也能用。

## 特色

- **日文原文 + 全假名讀音同時呈現**:可切換「只看日文 / 只看假名 / 並列」,中文提示可開關
- **詞彙卡 + JLPT 三級題庫**:N5-N4 入門 / N3 中階 / N2-N1 進階,各有選擇題與克漏字
- 🔊 **發音按鈕**:使用瀏覽器內建 ja-JP 語音
- 🎬 **YouTube**:嵌入播放器、時間戳跳轉、0.75x 慢速;支援單支影片與播放清單
- 🧵 **Threads**:讀取貼文文字(含圖片/影片,盡力而為),頁面左側顯示原貼文卡片與連結
- 📝 **純文字**:Threads 讀不到時,直接貼上貼文文字也能出題
- 🃏 **單字刷卡**(`online_study/flashcards.html`):自動收集所有來源的詞彙卡,左右滑動複習,依記憶曲線(1→3→7→14→30 天)排程

## 第一次設定

1. 在 GitHub 建立新 repo(例如 `JPN-quiz`),把這個資料夾的內容推上去
2. **Settings → Secrets and variables → Actions → New repository secret**
   - `GEMINI_API_KEY`:必填
   - `YOUTUBE_API_KEY`:只有處理 YouTube「播放清單」網址才需要
3. **Settings → Pages → Build and deployment → Source 選 `GitHub Actions`**
4. **Actions → 產生日文複習頁面 → Run workflow**,貼上 YouTube 或 Threads 網址

網站網址:`https://<你的帳號>.github.io/<repo 名稱>/`
清單頁也有輸入框,設定好 GitHub 權杖後可以直接從網頁送出(權杖設定見清單頁說明)。

## Threads 怎麼處理

Threads 沒有公開的免登入 API,所以腳本用「連結預覽」的方式讀取:

1. 依序用幾種 User-Agent 抓貼文頁面,讀取 `og:description`(貼文文字)、`og:image` / `og:video`(附件)
2. 圖片與影片會盡力下載後一併交給 Gemini(影片走 Gemini Files API);下載失敗只會略過附件
3. **GitHub Actions 的 IP 有時會被 Threads 擋**(回傳登入頁)。這時腳本會報錯並提示:
   重新執行 workflow,在 `manual_text` 欄位貼上貼文文字即可(清單頁的「改貼貼文文字」欄位同理)
4. 只讀得到單一則貼文,不含底下的回覆串;想練習整串內容請自行貼到 `manual_text`
5. Threads 來源沒有時間戳,頁面不會有「🎬 跳轉」按鈕;單字刷卡裡會顯示「🧵 看原貼文」連結

項目 ID:YouTube 為 11 碼影片 ID,Threads 為 `th_<貼文代碼>`,純文字為 `tx_<雜湊>`。

## 刪除頁面

清單頁每一筆右邊的「🗑 刪除」會複製項目 ID 並開啟 `刪除線上複習頁面` workflow,貼上 ID 按 Run workflow 即可。

## 本機測試

```bash
pip install google-genai
export GEMINI_API_KEY=你的key
python scripts/generate_from_url.py "https://www.youtube.com/watch?v=xxxxxxxxxxx"
python scripts/generate_from_url.py "https://www.threads.com/@user/post/xxxxxxx"
MANUAL_TEXT="今日は友達とラーメンを食べに行ったよ。" python scripts/generate_from_url.py "https://www.threads.com/@user/post/xxxxxxx"
python scripts/generate_from_url.py --rebuild-index   # 只重建清單頁(不需要 key)
```

## 調整

- 出題提示詞在 `scripts/generate_from_url.py` 的 `QUIZ_SYSTEM_PROMPT`
- 換模型:設定環境變數 `GEMINI_MODEL`(會依序嘗試 gemini-3.7-flash → 3.6 → 3.5 → 2.5)
