# -*- coding: utf-8 -*-
"""
日文(日本語)線上複習頁面產生器(給 GitHub Actions 用)
=====================================================
來源可以是 YouTube 影片 / 播放清單,也可以是 Threads 貼文。
不下載影片,直接把 YouTube 網址丟給 Gemini;Threads 貼文則讀取公開預覽(文字 + 圖片/影片),
讀不到時可以手動貼上貼文文字。產生一個可以「邊看來源邊對照題目」的網頁。

特色:
  - 詞彙卡 + JLPT 三級(N5-N4 / N3 / N2-N1)的選擇題與克漏字
  - 所有日文內容同時提供「日文原文(漢字假名)」與「全假名讀音」兩種寫法,
    網頁上可以切換:只看日文 / 只看假名 / 並列
  - 每個日文句子都有 🔊 按鈕(瀏覽器內建語音 ja-JP)可以聽發音
  - YouTube 來源有播放器(0.75x / 1x)與時間戳跳轉;Threads 來源顯示原貼文卡片

用法:
  YouTube 影片:python scripts/generate_from_url.py "https://www.youtube.com/watch?v=xxxxxxxxxxx"
  播放清單:    python scripts/generate_from_url.py "https://www.youtube.com/playlist?list=xxxx"
  Threads 貼文:python scripts/generate_from_url.py "https://www.threads.com/@user/post/xxxxxxx"
  Threads 讀不到:  MANUAL_TEXT="貼文文字" python scripts/generate_from_url.py "<Threads 網址>"
  純文字:      MANUAL_TEXT="日文文字" python scripts/generate_from_url.py text
  刪除:        python scripts/generate_from_url.py --delete <項目ID>
  只重建清單頁:python scripts/generate_from_url.py --rebuild-index

API key 一律從環境變數讀取:GEMINI_API_KEY(出題必要)、YOUTUBE_API_KEY(只有播放清單需要)。
刪除 / 重建清單頁不需要任何 key。
"""

import os
import re
import sys
import json
import glob
import time
import datetime
import html as html_lib
import urllib.request
import urllib.parse
import urllib.error
import hashlib
import mimetypes
import tempfile
from html.parser import HTMLParser

# ==========================================
# 基本設定
# ==========================================
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
MAX_PLAYLIST_VIDEOS = 30  # 單次 workflow 最多處理幾支影片,避免清單太長跑到超時
# 依序嘗試這些模型,遇到 404(模型改名/下架)就自動換下一個。
# 想指定模型可設環境變數 GEMINI_MODEL,它會排在最前面。
MODEL_CANDIDATES = [m for m in [
    os.environ.get("GEMINI_MODEL", "").strip(),
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
] if m]
MAX_RETRIES_ON_TRANSIENT = 3  # 429 限流 / 503 過載共用的重試次數上限

ONLINE_STUDY_DIR = os.path.normpath("./online_study")
os.makedirs(ONLINE_STUDY_DIR, exist_ok=True)

# 避免 GitHub Pages 用 Jekyll 處理這個資料夾(Liquid 會把 {{ }} 誤判成樣板語法)
NOJEKYLL_PATH = os.path.join(ONLINE_STUDY_DIR, ".nojekyll")
if not os.path.exists(NOJEKYLL_PATH):
    open(NOJEKYLL_PATH, "a", encoding="utf-8").close()

_client = None
_types = None


def get_client():
    """延後到真的要呼叫 Gemini 時才初始化,這樣 --delete / --rebuild-index 不需要 key。"""
    global _client, _types
    if _client is None:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            print("❌ 找不到環境變數 GEMINI_API_KEY,請確認 GitHub Secrets 有設定好。")
            sys.exit(1)
        from google import genai
        from google.genai import types
        _client = genai.Client(api_key=api_key)
        _types = types
    return _client, _types


# ==========================================
# 出題提示詞
# ==========================================
QUIZ_SYSTEM_PROMPT = r"""
你是一位專門教「說中文(繁體中文)的學習者」學日語(日本語)的語言教學設計師。
學習材料可能是一支 YouTube 影片(請仔細分析音訊),也可能是一則 Threads 貼文(文字,有時附圖片或影片)。
請只針對來源裡「實際出現過」的日文單字、片語、句型出題,不要憑空編造跟來源無關的內容。
若來源是用中文或英文在教日語,同樣只取其中教到的日文內容。
若是 Threads 貼文,請忽略 @帳號、網址、#標籤本身,但貼文裡的網路用語、縮寫、口語、顏文字用法可以挑出來教,
並在解析中說明語感(口語 / 書面 / 網路用語 / 關西腔等)。

【書寫規則——非常重要】
每一段日文內容都要同時給兩種寫法:
  - ja:日文原文(漢字假名混寫,照日本人平常的寫法;外來語用片假名)
  - kana:同一句的「全假名讀音」——漢字一律改成平假名讀音,外來語保留片假名,標點照留
kana 規則:
  - 只寫日文假名與標點,不要用羅馬字、不要附中文或英文
  - 助詞照書寫形:は、へ、を 就寫 は、へ、を(不要寫成 わ、え、お)
  - 長音照一般表記:おかあさん、ありがとう、とうきょう
  - ja 與 kana 必須「逐詞對應、詞序一致」,學習者要能一個詞一個詞對照
  - 沒有漢字的詞(例如 ありがとう、すごい),kana 與 ja 相同即可

【極重要】請「只」用下面的 JSON 格式輸出,不要有任何其他文字、不要用 ```json 或 ``` 包起來、
不要加任何說明或註解,你的回應必須能被 json.loads() 直接解析:

{
  "subject": "這個來源的主題,用繁體中文,例如:日常問候與自我介紹",
  "vocab": [
    {
      "ja": "挨拶",
      "kana": "あいさつ",
      "zh": "繁體中文意思",
      "en": "English meaning",
      "pos": "詞性/類別,例如 名詞 / 一段動詞 / 五段動詞 / い形容詞 / な形容詞 / 助詞 / 慣用語",
      "example_ja": "含這個詞的短例句(最好取自來源)日文原文",
      "example_kana": "同一句的全假名讀音",
      "example_zh": "例句的繁體中文翻譯",
      "timestamp": "02:15"
    }
  ],
  "levels": {
    "n5_n4": { "mc_questions": [ /* 結構見下 */ ], "cloze_items": [ /* 結構見下 */ ] },
    "n3":    { "mc_questions": [ /* 同上 */ ],      "cloze_items": [ /* 同上 */ ] },
    "n2_n1": { "mc_questions": [ /* 同上 */ ],      "cloze_items": [ /* 同上 */ ] }
  }
}

mc_questions 每一題的結構:
{
  "question_zh": "題目說明(繁體中文,永遠會顯示),例如「下列哪一個字的意思是『水』?」",
  "question_ja": "題幹中的日文部分(日文原文);若題幹沒有日文就給空字串 \"\"",
  "question_kana": "同上的全假名讀音;沒有就給空字串 \"\"",
  "options": [
    { "ja": "日文選項,若選項是中文意思就留空字串", "kana": "該選項的假名讀音,同上", "zh": "中文選項或中文提示" },
    { "ja": "", "kana": "", "zh": "" },
    { "ja": "", "kana": "", "zh": "" },
    { "ja": "", "kana": "", "zh": "" }
  ],
  "answer": "C",
  "explanation": "繁體中文解析:說明為什麼選這個、相關文法或用法(可夾日文,夾的日文請用「日文原文(かな)」格式)",
  "timestamp": "14:25"
}
  - 選項一定是 4 個,對應 A、B、C、D
  - 選項若是「日文詞/句」:填 ja 與 kana,zh 一律留空字串(放中文會洩漏答案)
  - 選項若是「中文意思」:只填 zh,ja 與 kana 留空字串
  - 答案選項的位置請隨機分散在 A~D

cloze_items 每一則的結構:
{
  "cloze_ja": "一句取自來源(或極接近來源)的日文句子(日文原文),把目標詞用 {{c1::詞}} 標記",
  "cloze_kana": "同一句的全假名讀音,挖空的是「同一個詞」,也用 {{c1::かな}} 標記",
  "zh_translation": "整句的繁體中文翻譯",
  "explanation": "簡短補充(1-2 句):為什麼是這個詞、文法重點、活用形、助詞、敬語層級等",
  "tags": "簡短分類,例如 動詞活用 / 助詞 / 敬語 / 擬聲擬態 / 慣用語 / 網路用語",
  "timestamp": "05:12"
}

分級規則(三個等級都要出;來源內容足夠時,每個等級 3 題 mc_questions、4 個 cloze_items,vocab 出 8~12 個):
- n5_n4(入門):高頻基礎詞彙、は/が/を/に/で/の/も 等基本助詞、です/ます 形、
  基本動詞活用(ます形、ない形、た形、て形)、い形容詞/な形容詞、數字與時間、家人、飲食、問候。
  題目與選項用字淺白。
- n3(中階):普通形與常體口語、て形的各種用法(ている、てしまう、ておく、てみる)、可能形、意志形、
  受身與使役、「ので/のに/ように/ために」等連接、常見擬聲擬態語、「〜そう/〜らしい/〜ようだ」。可加入一點上下文推論。
- n2_n1(進階):敬語(尊敬語、謙讓語、丁寧語)、書面語與口語的差異、慣用句與四字熟語、
  「〜ざるを得ない/〜かねない/〜わけにはいかない」等進階文法、助詞的細微差異(は/が、に/で)、
  語氣詞(よ、ね、さ、かな、じゃん)與縮約形(〜ちゃう、〜てる、〜ってば)的自然用法。
- 三個等級不要重複挑同一個詞當挖空重點,盡量分散取材自來源不同段落。
- 若來源內容不夠支撐某個等級(尤其是短短幾行的 Threads 貼文),可以取材來源中最接近的句子往上/往下調整難度,
  題數可酌減(每級至少 2 題選擇題與 2 個克漏字),但仍不可脫離來源內容。

共同規則:
- 挖空標記務必嚴格使用 {{c1::詞}} 這個格式,前後不要加空格、不要用全形符號,只能有一組 c1
- explanation 要簡潔,不要跟 zh_translation 重複
- timestamp 只有 YouTube 影片(或貼文附的影片)才填,格式用 MM:SS 或 HH:MM:SS 的純文字,不要加中括號或其他符號;
  純文字或圖片的 Threads 貼文,所有 timestamp 一律給空字串 ""
- 除了上述 JSON 物件之外,不要輸出任何文字
"""


# ==========================================
# YouTube 網址 / 播放清單
# ==========================================
def extract_video_id_from_url(url):
    """支援常見的 YouTube 網址格式,取出 11 碼影片 ID"""
    m = re.search(r'(?:v=|/videos/|embed/|youtu\.be/|/v/|/e/|/shorts/)([a-zA-Z0-9_-]{11})', url)
    return m.group(1) if m else None


def extract_playlist_id_from_url(url):
    m = re.search(r'[?&]list=([a-zA-Z0-9_-]+)', url)
    return m.group(1) if m else None


def fetch_playlist_video_ids(playlist_id):
    """用 YouTube Data API v3 的 playlistItems.list 讀取播放清單。回傳 (video_ids, truncated)"""
    if not YOUTUBE_API_KEY:
        raise RuntimeError(
            "找不到環境變數 YOUTUBE_API_KEY(處理播放清單網址需要這把金鑰),"
            "請確認 GitHub Secrets 有設定好。"
        )

    video_ids = []
    page_token = None
    base_url = "https://www.googleapis.com/youtube/v3/playlistItems"

    while len(video_ids) < MAX_PLAYLIST_VIDEOS:
        params = {
            "part": "contentDetails",
            "playlistId": playlist_id,
            "maxResults": "50",
            "key": YOUTUBE_API_KEY,
        }
        if page_token:
            params["pageToken"] = page_token

        req = urllib.request.Request(f"{base_url}?{urllib.parse.urlencode(params)}")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")
            if e.code == 403:
                raise RuntimeError(
                    "YouTube Data API 回傳 403(可能是金鑰限制設錯、API 未啟用,"
                    f"或當日額度用完):{body[:300]}"
                )
            raise RuntimeError(f"YouTube Data API 回傳 HTTP {e.code}:{body[:300]}")

        for item in data.get("items", []):
            vid = item.get("contentDetails", {}).get("videoId")
            if vid:
                video_ids.append(vid)

        page_token = data.get("nextPageToken")
        if not page_token:
            break

    truncated = bool(page_token) and len(video_ids) >= MAX_PLAYLIST_VIDEOS
    return video_ids[:MAX_PLAYLIST_VIDEOS], truncated


# ==========================================
# Threads 貼文
# ==========================================
# 網址格式:threads.net / threads.com 的 /@帳號/post/代碼,或短網址 /t/代碼
THREADS_RE = re.compile(
    r'https?://(?:www\.)?threads\.(?:net|com)/(?:@([A-Za-z0-9._]+)/post|t)/([A-Za-z0-9_-]+)', re.I)
# Threads 沒有公開的免登入 API,所以用「連結預覽」的方式讀取貼文:
# 對外分享連結時,頁面的 og:description 會放貼文文字、og:image / og:video 放附件。
# GitHub Actions 的 IP 有時會被擋,因此依序換幾種 User-Agent 試,最後還是失敗就請使用者手動貼文字。
PREVIEW_USER_AGENTS = [
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Mozilla/5.0 (compatible; Twitterbot/1.0)",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Safari/605.1.15",
]
MAX_THREADS_IMAGES = 4
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 60 * 1024 * 1024


def parse_threads_url(url):
    """回傳 (帳號, 貼文代碼);不是 Threads 網址回傳 None。"""
    m = THREADS_RE.search(url or "")
    if not m:
        return None
    return (m.group(1) or ""), m.group(2)


class _MetaParser(HTMLParser):
    """只收 <meta property/name=... content=...> 與 JSON-LD,其他都不管。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.ldjson = []
        self._in_ld = False
        self._buf = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            key = a.get("property") or a.get("name")
            if key and a.get("content") is not None:
                self.meta.setdefault(key, []).append(a["content"])
        elif tag == "script" and (a.get("type") or "").lower() == "application/ld+json":
            self._in_ld, self._buf = True, ""

    def handle_data(self, data):
        if self._in_ld:
            self._buf += data

    def handle_endtag(self, tag):
        if tag == "script" and self._in_ld:
            self.ldjson.append(self._buf)
            self._in_ld = False


def http_get_text(url, user_agent, timeout=20, max_bytes=3_000_000):
    req = urllib.request.Request(url, headers={
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ja,en;q=0.8,zh-TW;q=0.6",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read(max_bytes).decode(charset, errors="replace")


def download_bytes(url, max_bytes, user_agent=PREVIEW_USER_AGENTS[-1]):
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=40) as resp:
        mime = resp.headers.get_content_type()
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RuntimeError(f"檔案超過上限 {max_bytes // (1024 * 1024)} MB")
    return data, mime


def _looks_blocked(text, title=""):
    """被擋時 Threads 會回傳通用的『Join Threads…』或登入頁文字,而不是貼文內容。"""
    t = (text or "").strip().lower()
    if not t:
        return True
    return any(h in t for h in ("join threads to share ideas", "log in to threads", "threadsに参加", "登入 threads"))


def _text_from_jsonld(blobs):
    for raw in blobs:
        try:
            data = json.loads(raw)
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                for k in ("articleBody", "text", "description"):
                    v = node.get(k)
                    if isinstance(v, str) and v.strip():
                        return v.strip()
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
            elif isinstance(node, list):
                stack.extend(node)
    return ""


def fetch_threads_post(url):
    """讀取 Threads 貼文的公開預覽。成功回傳 dict(text, author, image_urls, video_url),失敗丟 RuntimeError。"""
    parsed = parse_threads_url(url)
    if not parsed:
        raise RuntimeError("不是有效的 Threads 貼文網址")
    user, code = parsed
    path = f"/@{user}/post/{code}" if user else f"/t/{code}"
    candidates = [f"https://www.threads.com{path}", f"https://www.threads.net{path}"]
    last_err = None
    for cand in candidates:
        for ua in PREVIEW_USER_AGENTS:
            try:
                page = http_get_text(cand, ua)
            except Exception as e:
                last_err = e
                continue
            mp = _MetaParser()
            try:
                mp.feed(page)
            except Exception as e:
                last_err = e
                continue
            desc = (mp.meta.get("og:description") or [""])[0]
            if _looks_blocked(desc):
                desc = _text_from_jsonld(mp.ldjson)
            if _looks_blocked(desc):
                last_err = RuntimeError("Threads 回傳了登入頁/通用預覽,沒有貼文內容")
                continue
            title = (mp.meta.get("og:title") or [""])[0]
            m = re.search(r'@([A-Za-z0-9._]+)', title)
            author = f"@{m.group(1)}" if m else (f"@{user}" if user else "")
            images = [u for u in mp.meta.get("og:image", []) if u.startswith("http")]
            video = next((u for u in (mp.meta.get("og:video:secure_url", []) + mp.meta.get("og:video", []))
                          if u.startswith("http")), "")
            return {"text": desc.strip(), "author": author, "image_urls": images, "video_url": video}
    raise RuntimeError(f"無法讀取這則 Threads 貼文({last_err})")


def collect_threads_media(post):
    """盡力下載貼文附帶的圖片 / 影片交給 Gemini;任何一個失敗都只略過,不影響文字出題。"""
    _, types = get_client()
    parts = []
    for img_url in post.get("image_urls", [])[:MAX_THREADS_IMAGES]:
        try:
            data, mime = download_bytes(img_url, MAX_IMAGE_BYTES)
            if mime.startswith("image/"):
                parts.append(types.Part.from_bytes(data=data, mime_type=mime))
        except Exception as e:
            print(f"⚠️ 圖片下載失敗,略過:{type(e).__name__}: {e}")
    video_url = post.get("video_url")
    if video_url:
        try:
            data, mime = download_bytes(video_url, MAX_VIDEO_BYTES)
            if mime.startswith("video/"):
                parts.append(upload_video_to_gemini(data, mime))
        except Exception as e:
            print(f"⚠️ 影片下載或上傳失敗,只用文字出題:{type(e).__name__}: {e}")
    return parts


def upload_video_to_gemini(data, mime):
    client, types = get_client()
    ext = mimetypes.guess_extension(mime) or ".mp4"
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(data)
        path = tmp.name
    try:
        f = client.files.upload(file=path, config=types.UploadFileConfig(mime_type=mime))
        for _ in range(60):
            state = str(getattr(f.state, "name", f.state))
            if state != "PROCESSING":
                break
            time.sleep(5)
            f = client.files.get(name=f.name)
        if str(getattr(f.state, "name", f.state)) != "ACTIVE":
            raise RuntimeError("Gemini 無法處理這支影片")
        return f
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def build_source(url, manual_text=""):
    """把輸入(YouTube / Threads / 純文字)統一整理成 source dict。

    欄位:kind(youtube|threads|text)、id、url、author、text、media(交給 Gemini 的附件)
    """
    manual_text = (manual_text or "").strip()
    threads = parse_threads_url(url)
    if threads:
        _, code = threads
        src = {"kind": "threads", "id": f"th_{code}", "url": url.strip(), "author": f"@{threads[0]}" if threads[0] else "",
               "text": "", "media": []}
        if manual_text:
            print("📝 使用手動貼上的貼文文字(略過網頁讀取)")
            src["text"] = manual_text
            return src
        post = fetch_threads_post(url)
        src["text"], src["author"] = post["text"], post["author"] or src["author"]
        src["media"] = collect_threads_media(post)
        print(f"🧵 已讀到貼文({len(src['text'])} 字、附件 {len(src['media'])} 個)")
        return src
    vid = extract_video_id_from_url(url or "")
    if vid:
        return {"kind": "youtube", "id": vid, "url": f"https://www.youtube.com/watch?v={vid}",
                "author": "", "text": "", "media": []}
    if manual_text:
        digest = hashlib.sha1(manual_text.encode("utf-8")).hexdigest()[:8]
        return {"kind": "text", "id": f"tx_{digest}", "url": (url or "").strip() if (url or "").startswith("http") else "",
                "author": "", "text": manual_text, "media": []}
    raise RuntimeError("無法判斷網址類型:請提供 YouTube、Threads 網址,或在『手動貼文字』欄位貼上日文內容。")


# ==========================================
# Gemini 出題
# ==========================================
def strip_json_fences(text):
    text = text.strip()
    text = re.sub(r'^```json\s*', '', text, flags=re.IGNORECASE)
    text = re.sub(r'^```\s*', '', text)
    text = re.sub(r'```\s*$', '', text)
    return text.strip()


def call_gemini(contents):
    """依序嘗試候選模型,附帶 404 換模型、429 / 503 重試。回傳解析後的 JSON dict。"""
    client, types = get_client()
    response = None
    last_err = None
    for model_name in MODEL_CANDIDATES:
        attempt = 0
        while True:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                print(f"🤖 使用模型:{model_name}")
                break
            except Exception as e:
                last_err = e
                err_str = str(e)
                if "404" in err_str or "NOT_FOUND" in err_str:
                    print(f"⚠️ 模型 {model_name} 不可用,改試下一個...")
                    break
                is_rate_limit = "429" in err_str or "RESOURCE_EXHAUSTED" in err_str
                is_overloaded = "503" in err_str or "UNAVAILABLE" in err_str
                if (is_rate_limit or is_overloaded) and attempt < MAX_RETRIES_ON_TRANSIENT:
                    wait_s = 20 * (attempt + 1)
                    reason = "429 限流" if is_rate_limit else "503 模型過載"
                    print(f"⚠️ 觸發 {reason},等待 {wait_s} 秒後重試(第 {attempt + 1} 次)...")
                    time.sleep(wait_s)
                    attempt += 1
                    continue
                raise
        if response is not None:
            break
    if response is None:
        raise RuntimeError(f"所有候選模型都不可用:{last_err}")

    if not response or not response.text:
        raise RuntimeError("無法取得 Gemini 回應。")
    return json.loads(strip_json_fences(response.text))


def clear_timestamps(node):
    """非 YouTube 來源沒有可跳轉的播放器,把所有 timestamp 清空(避免出現無效的跳轉按鈕)。"""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "timestamp":
                node[k] = ""
            else:
                clear_timestamps(v)
    elif isinstance(node, list):
        for v in node:
            clear_timestamps(v)


def generate_quiz(source):
    """依來源類型組出給 Gemini 的內容:YouTube 直接給網址;Threads / 文字則給貼文原文 + 附件。"""
    _, types = get_client()
    if source["kind"] == "youtube":
        prompt = (f"{QUIZ_SYSTEM_PROMPT}\n影片網址:{source['url']}。"
                  "請直接分析這支 YouTube 影片後出題。")
        contents = [types.Part(file_data=types.FileData(file_uri=source["url"])), prompt]
    else:
        label = "Threads 貼文" if source["kind"] == "threads" else "使用者貼上的文字"
        header = f"來源類型:{label}\n"
        if source.get("author"):
            header += f"作者:{source['author']}\n"
        if source.get("url"):
            header += f"網址:{source['url']}\n"
        note = "(若有附圖片或影片,請一併參考其中出現的日文。)" if source.get("media") else ""
        prompt = (f"{QUIZ_SYSTEM_PROMPT}\n{header}\n以下是來源的完整內容:\n\"\"\"\n{source['text']}\n\"\"\"\n"
                  f"{note}請依此內容出題。")
        contents = list(source.get("media") or []) + [prompt]
    data = call_gemini(contents)
    if source["kind"] != "youtube":
        clear_timestamps(data)
    return data


# ==========================================
# HTML 產生
# ==========================================
def timestamp_to_seconds(timestamp):
    if not timestamp:
        return None
    m = re.match(r'^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\s*$', str(timestamp))
    if not m:
        return None
    hh, mm, ss = m.groups()
    return int(hh or 0) * 3600 + int(mm) * 60 + int(ss)


def esc(text):
    return html_lib.escape(str(text or ""), quote=True)


def strip_cloze_markup(text):
    """去掉 {{c1::...}} 標記只留答案(拿來給語音朗讀)。"""
    return re.sub(r'\{\{c1::(.*?)\}\}', r'\1', text or "")


def kill_stray_braces(html_text):
    """安全網:確保輸出裡不殘留任何 {{ 或 }},避免 Jekyll 誤判樣板語法。"""
    return html_text.replace("{{", "{").replace("}}", "}")


def say_btn(dev_text):
    """🔊 發音按鈕;沒有日文就不顯示。"""
    dev_text = (dev_text or "").strip()
    if not dev_text:
        return ""
    return f'<button class="say-btn" type="button" data-say="{esc(dev_text)}" title="播放發音" aria-label="播放發音">🔊</button>'


def pair_html(ja, kana, extra_cls=""):
    """同一段日文的原文 + 假名讀音兩種寫法;由 body 的 mode-* class 控制顯示哪個。"""
    parts = []
    if ja:
        parts.append(f'<div class="s-ja jp-ja {extra_cls}" lang="ja">{esc(ja)}</div>')
    if kana:
        parts.append(f'<div class="s-kana jp-kana {extra_cls}">{esc(kana)}</div>')
    return "".join(parts)


def mask_cloze(text):
    """把 {{c1::字}} 換成可點擊的空格;點任何一個空格會同時揭曉該題所有空格(日文原文+假名)。"""
    safe = esc(text)
    masked = re.sub(
        r'\{\{c1::(.*?)\}\}',
        r'<span class="blank" onclick="revealBlanks(this)"><span class="blank-inner">\1</span></span>',
        safe,
    )
    return kill_stray_braces(masked)


def q_block(title, body_html, seconds, extra_class=""):
    ts_badge = (
        f'<button class="ts-btn" type="button" onclick="seekTo({seconds})">🎬 跳轉</button>'
        if seconds is not None else ""
    )
    return f"""
    <div class="qcard {extra_class}">
      <div class="qcard-head"><span class="qnum">{title}</span>{ts_badge}</div>
      <div class="qcard-body">{body_html}</div>
    </div>"""


def build_vocab_html(vocab):
    parts = []
    for i, v in enumerate(vocab or [], 1):
        seconds = timestamp_to_seconds(v.get("timestamp"))
        example = ""
        if v.get("example_ja") or v.get("example_kana"):
            example = f"""
            <div class="example">
              <div class="example-label">例句 {say_btn(v.get('example_ja'))}</div>
              {pair_html(v.get('example_ja'), v.get('example_kana'))}
              <div class="q-zh">{esc(v.get('example_zh', ''))}</div>
            </div>"""
        pos = f'<span class="tag">{esc(v.get("pos", ""))}</span>' if v.get("pos") else ""
        body = f"""
          <div class="vocab-word">
            <div class="vocab-scripts">{pair_html(v.get('ja'), v.get('kana'), 'big')}</div>
            {say_btn(v.get('ja'))}
          </div>
          <details><summary>看意思與例句</summary>
            <div class="meaning">{esc(v.get('zh', ''))}<span class="meaning-en"> · {esc(v.get('en', ''))}</span></div>
            {pos}
            {example}
          </details>
        """
        parts.append(q_block(f"詞彙 {i}", body, seconds, extra_class="vocab-card"))
    return f"""
      <h3>📇 影片詞彙卡</h3>
      {''.join(parts) if parts else '<p>(無)</p>'}
    """


def build_mc_html(mc_questions):
    parts = []
    letters = "ABCD"
    for i, q in enumerate(mc_questions or [], 1):
        seconds = timestamp_to_seconds(q.get("timestamp"))
        opts_html = ""
        for oi, opt in enumerate(q.get("options", [])[:4]):
            if isinstance(opt, str):  # 容錯:Gemini 偶爾直接給字串
                opt = {"ja": "", "kana": "", "zh": opt}
            has_hindi = bool(opt.get("ja") or opt.get("kana"))
            zh_cls = "zh-hint" if has_hindi else "zh-main"
            zh_html = f'<div class="{zh_cls}">{esc(opt.get("zh", ""))}</div>' if opt.get("zh") else ""
            opts_html += f"""
              <div class="opt">
                <span class="opt-letter">({letters[oi]})</span>
                <div class="opt-body">{pair_html(opt.get('ja'), opt.get('kana'))}{zh_html}</div>
              </div>"""
        q_pair = pair_html(q.get("question_ja"), q.get("question_kana"))
        body = f"""
          <div class="q-text">{esc(q.get('question_zh', ''))}</div>
          <div class="q-hindi"><div class="q-hindi-text">{q_pair}</div>{say_btn(q.get('question_ja'))}</div>
          <div class="q-options">{opts_html}</div>
          <details><summary>看答案與解析</summary>
            <div class="answer">正解:({esc(q.get('answer', ''))})</div>
            <div class="explain">{esc(q.get('explanation', ''))}</div>
          </details>
        """
        parts.append(q_block(f"選擇題 {i}", body, seconds))
    return f"""
      <h3>📝 選擇題</h3>
      {''.join(parts) if parts else '<p>(無)</p>'}
    """


def build_cloze_html(cloze_items):
    parts = []
    for i, c in enumerate(cloze_items or [], 1):
        seconds = timestamp_to_seconds(c.get("timestamp"))
        dev_masked = mask_cloze(c.get("cloze_ja", ""))
        hing_masked = mask_cloze(c.get("cloze_kana", ""))
        dev_full = strip_cloze_markup(c.get("cloze_ja", ""))
        body = f"""
          <div class="cloze-body">
            <div class="s-ja jp-ja q-sentence" lang="ja">{dev_masked}</div>
            <div class="s-kana jp-kana q-sentence">{hing_masked}</div>
          </div>
          <details><summary>看中文對照與解析</summary>
            <div class="q-zh">{esc(c.get('zh_translation', ''))} {say_btn(dev_full)}</div>
            <div class="explain">{esc(c.get('explanation', ''))}</div>
          </details>
          <div class="tag">{esc(c.get('tags', ''))}</div>
        """
        parts.append(q_block(f"克漏字 {i}", body, seconds, extra_class="cloze-card"))
    return f"""
      <h3>🧠 克漏字(點空格看答案)</h3>
      {''.join(parts) if parts else '<p>(無)</p>'}
    """


PAGE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__SUBJECT__ - 日文複習</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@400;600&display=swap" rel="stylesheet">
<style>
  * { box-sizing:border-box; }
  body { background:#0f172a; color:#e2e8f0; font-family:"Microsoft JhengHei","PingFang TC",Arial,sans-serif; margin:0; overflow-x:hidden; }
  .layout { display:flex; gap:20px; padding:20px; align-items:flex-start; flex-wrap:wrap; }

  /* 影片播放器:16:9 響應式滿版,手機上吸頂,可縮成小視窗 */
  .player-col { position:sticky; top:20px; flex:0 0 480px; max-width:480px; z-index:50; }
  .player-wrap { position:relative; width:100%; aspect-ratio:16/9; background:#000; border-radius:8px; overflow:hidden; }
  .player-wrap iframe { position:absolute; top:0; left:0; width:100%; height:100%; border:0; }
  .player-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
  .subject { font-size:18px; font-weight:bold; margin:12px 0; color:#72ef95; }
  .mini-toggle-btn { display:none; background:#2196F3; color:#fff; border:none; padding:5px 10px; border-radius:6px; font-size:12px; cursor:pointer; white-space:nowrap; }
  .speed-bar { display:flex; gap:6px; margin-top:8px; align-items:center; font-size:12px; color:#94a3b8; }
  .speed-btn { background:#1e293b; color:#cbd5e1; border:1px solid #334155; padding:3px 10px; border-radius:6px; cursor:pointer; font-size:12px; }
  .speed-btn.active { background:#2196F3; color:#fff; border-color:#2196F3; }

  .list-col { flex:1; min-width:320px; }
  .qcard { background:#1e293b; border-radius:8px; padding:14px 16px; margin-bottom:14px; }
  .cloze-card { border-left:4px solid #ff6b6b; }
  .vocab-card { border-left:4px solid #72ef95; }
  .qcard-head { display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; }
  .qnum { color:#64B5F6; font-weight:bold; }
  .ts-btn { background:#2196F3; color:#fff; border:none; padding:4px 10px; border-radius:4px; cursor:pointer; font-size:12px; }
  .ts-btn:hover { background:#1769aa; }
  .q-text { font-size:16px; line-height:1.6; margin-bottom:6px; }
  .q-hindi-text { min-width:0; }
  .q-hindi { display:flex; align-items:flex-start; gap:8px; margin-bottom:6px; }
  .q-options { color:#cbd5e1; font-size:15px; line-height:1.6; margin-bottom:6px; }
  .q-zh { color:#94a3b8; font-size:13px; margin:6px 0; }
  .explain { color:#cbd5e1; font-size:13px; margin-top:6px; line-height:1.6; }
  .tag { display:inline-block; margin-top:8px; background:rgba(250,82,82,0.15); color:#ff6b6b; padding:2px 8px; border-radius:4px; font-size:12px; }
  details { margin-top:8px; }
  summary { cursor:pointer; color:#64B5F6; font-size:13px; }
  .answer { margin-top:8px; color:#72ef95; font-weight:bold; }
  .blank { background:rgba(255,236,153,0.3); border-radius:3px; padding:1px 4px; cursor:pointer; }
  .blank .blank-inner { visibility:hidden; }
  .blank.revealed { background:rgba(255,236,153,0.7); }
  .blank.revealed .blank-inner { visibility:visible; color:#d9480f; font-weight:bold; }
  .blank:not(.revealed) .blank-inner::before { content:"﹍﹍﹍"; visibility:visible; color:#facc15; }
  h2 { margin:16px 20px 0; }
  h3 { margin:4px 0 12px; font-size:16px; }

  /* ===== 日文雙寫法顯示(原文 / 假名) ===== */
  .jp-ja { font-family:"Noto Sans JP","Hiragino Sans","Yu Gothic","Meiryo",sans-serif; font-size:18px; line-height:1.7; color:#f1f5f9; }
  .jp-kana { font-size:15px; line-height:1.6; color:#a5b4fc; }
  .jp-ja.big { font-size:26px; font-weight:600; }
  .jp-kana.big { font-size:17px; }
  body.mode-ja  .s-kana { display:none; }
  body.mode-kana .s-ja  { display:none; }
  body:not(.show-zh) .zh-hint { display:none; }
  .zh-hint { color:#94a3b8; font-size:12px; }
  .zh-main { color:#e2e8f0; }
  .opt { display:flex; gap:8px; margin-bottom:8px; }
  .opt-letter { color:#64B5F6; flex-shrink:0; }
  .opt-body { min-width:0; }
  .vocab-word { display:flex; align-items:center; justify-content:space-between; gap:12px; }
  .meaning { margin-top:6px; font-size:16px; }
  .meaning-en { color:#94a3b8; font-size:13px; }
  .example { margin-top:10px; padding-top:8px; border-top:1px dashed #334155; }
  .example-label { font-size:12px; color:#94a3b8; margin-bottom:4px; }
  .say-btn { background:#334155; color:#e2e8f0; border:none; border-radius:50%; width:30px; height:30px; cursor:pointer; flex-shrink:0; font-size:14px; }
  .say-btn:hover { background:#475569; }
  .q-sentence { margin-bottom:2px; }

  .controls { display:flex; align-items:center; gap:8px; margin:0 20px 10px; font-size:13px; color:#94a3b8; flex-wrap:wrap; }
  .ctl-btn { background:#1e293b; color:#cbd5e1; border:1px solid #334155; padding:5px 12px; border-radius:6px; cursor:pointer; font-size:13px; }
  .ctl-btn.active { background:#2196F3; color:#fff; border-color:#2196F3; }

  .tab-bar { display:flex; gap:8px; margin:0 20px 16px; overflow-x:auto; -webkit-overflow-scrolling:touch; padding-bottom:4px; }
  .tab-btn { flex:0 0 auto; background:#1e293b; color:#cbd5e1; border:1px solid #334155; padding:7px 14px; border-radius:20px; cursor:pointer; font-size:13px; white-space:nowrap; }
  .tab-btn.active { background:#72ef95; color:#0f172a; border-color:#72ef95; font-weight:bold; }
  a.back { display:inline-block; margin:16px 20px 10px; color:#64B5F6; font-size:13px; text-decoration:none; }

  /* Threads / 文字來源:原貼文卡片(取代影片播放器) */
  .source-col { position:sticky; top:20px; flex:0 0 440px; max-width:440px; background:#1e293b; border-radius:10px; padding:14px 16px; border-left:4px solid #a78bfa; }
  .source-head { display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:13px; color:#a78bfa; font-weight:bold; }
  .source-col .subject { margin:8px 0; }
  .source-text { white-space:pre-wrap; word-break:break-word; font-family:"Noto Sans JP","Hiragino Sans","Yu Gothic","Meiryo",sans-serif; font-size:16px; line-height:1.8; color:#f1f5f9; max-height:60vh; overflow-y:auto; }
  .source-link { display:inline-block; margin-top:10px; color:#64B5F6; font-size:13px; text-decoration:none; }

  @media (max-width: 820px) {
    .source-col { position:static; flex-basis:auto; width:100%; max-width:100%; }
    .layout { flex-direction:column; padding:12px; gap:12px; }
    a.back, .controls, .tab-bar, h2 { margin-left:12px; margin-right:12px; }
    .player-col { position:sticky; top:0; z-index:200; flex-basis:auto; width:100%; max-width:100%;
      background:#0f172a; margin:0 -12px; padding:8px 12px 10px; box-shadow:0 6px 14px rgba(0,0,0,.55); }
    .subject { font-size:15px; margin:8px 0 0; }
    .mini-toggle-btn { display:inline-block; }
    .player-col.mini .player-wrap { width:130px; margin-left:auto; }
    .player-col.mini .subject, .player-col.mini .speed-bar { display:none; }
    .list-col { min-width:0; width:100%; }
  }
</style>
</head>
<body class="mode-both show-zh">
<a class="back" href="./index.html">← 回複習清單</a>
<div class="controls">
  顯示文字:
  <button class="ctl-btn" data-mode="ja" onclick="setMode('ja')">日本語 原文</button>
  <button class="ctl-btn" data-mode="kana" onclick="setMode('kana')">ひらがな 讀音</button>
  <button class="ctl-btn active" data-mode="both" onclick="setMode('both')">並列</button>
  <span style="margin-left:8px;">中文提示:</span>
  <button class="ctl-btn active" id="zh-btn" onclick="toggleZh()">顯示</button>
</div>
<div class="tab-bar">__TAB_BUTTONS__</div>
<div class="layout">
  __MEDIA_COL__
  <div class="list-col">
    __TAB_SECTIONS__
  </div>
</div>

__YT_API_TAG__
<script>
  var player;
  var embedBlocked = false;
  var VIDEO_ID = '__VIDEO_ID__';

  function onYouTubeIframeAPIReady() {
    player = new YT.Player('player', {
      height: '360', width: '640', videoId: VIDEO_ID,
      playerVars: { 'playsinline': 1, 'origin': window.location.origin },
      events: { 'onError': onPlayerError }
    });
  }
  function onPlayerError(event) {
    // 101 / 150 = 禁止嵌入,100 = 影片不存在或私人,5 = HTML5 播放器錯誤
    if ([101, 150, 100, 5].indexOf(event.data) !== -1) { embedBlocked = true; }
  }
  function seekTo(seconds) {
    if (embedBlocked || !player || !player.seekTo) {
      window.open('https://www.youtube.com/watch?v=' + VIDEO_ID + '&t=' + seconds + 's', '_blank');
      return;
    }
    player.seekTo(seconds, true);
    player.playVideo();
    var col = document.getElementById('player-col');
    if (col.classList.contains('mini')) { toggleMini(); }
  }
  function setRate(r) {
    if (player && player.setPlaybackRate) { player.setPlaybackRate(r); }
    document.querySelectorAll('.speed-btn').forEach(function(b) {
      b.classList.toggle('active', parseFloat(b.dataset.rate) === r);
    });
  }
  function toggleMini() {
    var col = document.getElementById('player-col');
    var btn = document.getElementById('mini-toggle-btn');
    if (!col || !btn) { return; }
    var isMini = col.classList.toggle('mini');
    btn.textContent = isMini ? '🔼 展開影片' : '🔽 縮小影片';
  }
  function switchTab(tab) {
    document.querySelectorAll('.quiz-set').forEach(function(el) {
      el.style.display = (el.dataset.tab === tab) ? 'block' : 'none';
    });
    document.querySelectorAll('.tab-btn').forEach(function(btn) {
      btn.classList.toggle('active', btn.dataset.tab === tab);
    });
  }

  /* ---- 顯示設定(日文原文 / 假名 / 並列、中文提示),記在瀏覽器裡 ---- */
  function store(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function load(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }

  function setMode(mode) {
    document.body.classList.remove('mode-ja', 'mode-kana', 'mode-both');
    document.body.classList.add('mode-' + mode);
    document.querySelectorAll('.ctl-btn[data-mode]').forEach(function(b) {
      b.classList.toggle('active', b.dataset.mode === mode);
    });
    store('jpn_mode', mode);
  }
  function toggleZh() {
    var on = document.body.classList.toggle('show-zh');
    var btn = document.getElementById('zh-btn');
    btn.textContent = on ? '顯示' : '隱藏';
    btn.classList.toggle('active', on);
    store('jpn_zh', on ? '1' : '0');
  }
  function revealBlanks(el) {
    var scope = el.closest('.cloze-body') || el.parentNode;
    scope.querySelectorAll('.blank').forEach(function(b) { b.classList.add('revealed'); });
  }

  /* ---- 發音:瀏覽器內建語音合成(ja-JP) ---- */
  var warnedNoVoice = false;
  function speak(text) {
    if (!('speechSynthesis' in window)) { alert('這個瀏覽器不支援語音播放。'); return; }
    window.speechSynthesis.cancel();
    var u = new SpeechSynthesisUtterance(text);
    u.lang = 'ja-JP';
    u.rate = 0.9;
    var voices = window.speechSynthesis.getVoices();
    var hi = voices.filter(function(v) { return (v.lang || '').toLowerCase().indexOf('ja') === 0; })[0];
    if (hi) { u.voice = hi; }
    else if (voices.length && !warnedNoVoice) {
      warnedNoVoice = true;
      alert('這台裝置似乎沒有安裝日語(ja-JP)語音,發音可能不準或沒有聲音。\n可以到系統設定新增日語語音。');
    }
    window.speechSynthesis.speak(u);
  }
  document.addEventListener('click', function(e) {
    var b = e.target.closest ? e.target.closest('.say-btn') : null;
    if (b) { speak(b.dataset.say || ''); }
  });

  document.addEventListener('DOMContentLoaded', function() {
    var m = load('jpn_mode');
    if (m === 'ja' || m === 'kana' || m === 'both') { setMode(m); }
    if (load('jpn_zh') === '0') { toggleZh(); }
    if ('speechSynthesis' in window) { window.speechSynthesis.getVoices(); }
  });
</script>
</body>
</html>"""


YT_PLAYER_COL = """<div class="player-col" id="player-col">
    <div class="player-head">
      <div class="subject">__SUBJECT__</div>
      <button class="mini-toggle-btn" id="mini-toggle-btn" onclick="toggleMini()">🔽 縮小影片</button>
    </div>
    <div class="player-wrap"><div id="player"></div></div>
    <div class="speed-bar">速度:
      <button class="speed-btn" data-rate="0.75" onclick="setRate(0.75)">0.75x</button>
      <button class="speed-btn active" data-rate="1" onclick="setRate(1)">1x</button>
    </div>
  </div>"""


def build_media_col(source, subject):
    """YouTube 來源 → 播放器;Threads / 文字來源 → 原貼文卡片。"""
    if source["kind"] == "youtube":
        return YT_PLAYER_COL.replace("__SUBJECT__", esc(subject))
    icon, label = ("🧵", "Threads 貼文") if source["kind"] == "threads" else ("📝", "貼上的文字")
    author = f' {esc(source.get("author"))}' if source.get("author") else ""
    link = (f'<a class="source-link" href="{esc(source["url"])}" target="_blank" rel="noopener">↗ 開啟原貼文</a>'
            if source.get("url") else "")
    return (f'<div class="source-col" id="player-col">'
            f'<div class="source-head"><span>{icon} {label}{author}</span>{say_btn(source.get("text"))}</div>'
            f'<div class="subject">{esc(subject)}</div>'
            f'<div class="source-text" lang="ja">{esc(source.get("text"))}</div>{link}</div>')


def build_online_study_html(source, quiz_data):
    """單頁 HTML:YouTube 播放器(或原貼文卡片)+ 分頁切換「詞彙卡 / N5-N4 / N3 / N2-N1」。"""
    video_id = source["id"]
    subject = quiz_data.get("subject", "") or video_id
    levels = quiz_data.get("levels", {}) or {}

    def lvl(key):
        return levels.get(key, {}) or {}

    tabs = [
        ("vocab", "📇 詞彙卡", lambda: build_vocab_html(quiz_data.get("vocab", []))),
        ("a1", "🌱 N5-N4 入門",
         lambda: build_mc_html(lvl("n5_n4").get("mc_questions")) + build_cloze_html(lvl("n5_n4").get("cloze_items"))),
        ("b1", "🌿 N3 中階",
         lambda: build_mc_html(lvl("n3").get("mc_questions")) + build_cloze_html(lvl("n3").get("cloze_items"))),
        ("b2", "🌳 N2-N1 進階",
         lambda: build_mc_html(lvl("n2_n1").get("mc_questions")) + build_cloze_html(lvl("n2_n1").get("cloze_items"))),
    ]

    buttons, sections = "", ""
    for i, (tab_id, label, builder) in enumerate(tabs):
        active = "active" if i == 0 else ""
        display = "block" if i == 0 else "none"
        buttons += (f'<button class="tab-btn {active}" data-tab="{tab_id}" '
                    f'onclick="switchTab(\'{tab_id}\')">{label}</button>')
        sections += f'<div class="quiz-set" data-tab="{tab_id}" style="display:{display}">{builder()}</div>'

    is_yt = source["kind"] == "youtube"
    yt_tag = '<script src="https://www.youtube.com/iframe_api"></script>' if is_yt else ""
    page = (PAGE_TEMPLATE
            .replace("__MEDIA_COL__", build_media_col(source, subject))
            .replace("__YT_API_TAG__", yt_tag)
            .replace("__SUBJECT__", esc(subject))
            .replace("__VIDEO_ID__", esc(video_id if is_yt else ""))
            .replace("__TAB_BUTTONS__", buttons)
            .replace("__TAB_SECTIONS__", sections))
    return kill_stray_braces_outside_script(page)


def kill_stray_braces_outside_script(page):
    """JS 本身有大量 { },所以只清理 <script> 以外的區塊(內容區)。"""
    chunks = re.split(r'(<script\b.*?</script>|<style\b.*?</style>)', page, flags=re.DOTALL | re.IGNORECASE)
    out = []
    for c in chunks:
        if c.lower().startswith("<script") or c.lower().startswith("<style"):
            out.append(c)
        else:
            out.append(kill_stray_braces(c))
    return "".join(out)


# ==========================================
# manifest / 清單頁
# ==========================================
MANIFEST_PATH = os.path.join(ONLINE_STUDY_DIR, "manifest.json")


def load_manifest():
    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
    return {}


def save_manifest(manifest):
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def record_manifest(item_id, subject, url, source="youtube"):
    manifest = load_manifest()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    manifest[item_id] = {
        "subject": subject or item_id,
        "url": url if url or source != "youtube" else f"https://www.youtube.com/watch?v={item_id}",
        "source": source,
        "created": now.isoformat(timespec="seconds"),
    }
    save_manifest(manifest)


INDEX_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>日文複習清單</title>
<style>
  * { box-sizing:border-box; }
  body { background:#0f172a; color:#e2e8f0; font-family:"Microsoft JhengHei","PingFang TC",Arial,sans-serif; margin:0; padding:20px; }
  h1 { font-size:20px; margin-bottom:16px; }
  .item { display:flex; justify-content:space-between; align-items:center; gap:12px; background:#1e293b;
          border-radius:8px; padding:10px; margin-bottom:10px; }
  .item-link { display:flex; gap:12px; align-items:center; text-decoration:none; color:#e2e8f0; flex:1; min-width:0; }
  .item-link img { width:120px; border-radius:6px; flex-shrink:0; }
  .meta { min-width:0; }
  .meta .subject { font-size:15px; font-weight:bold; color:#e2e8f0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .meta .date { font-size:13px; color:#94a3b8; margin-top:2px; }
  .meta .vid { font-size:12px; color:#72ef95; margin-top:4px; }
  .item-actions { display:flex; flex-direction:column; gap:6px; flex-shrink:0; }
  a { color:#64B5F6; }
  .yt-link { font-size:12px; text-decoration:none; white-space:nowrap; }
  .yt-link:hover { text-decoration:underline; }
  .del-btn { background:#3f1d1d; color:#ff6b6b; border:1px solid #ff6b6b; border-radius:6px; padding:4px 10px; font-size:12px; cursor:pointer; }
  .del-btn:hover { background:#ff6b6b; color:#fff; }
  .empty, .hint { color:#94a3b8; }
  .hint { font-size:13px; margin:-8px 0 16px; }
  .add { margin-bottom:20px; }
  .row { display:flex; gap:8px; flex-wrap:wrap; }
  .row textarea { flex:1; min-width:200px; background:#1e293b; color:#e2e8f0; border:1px solid #334155; border-radius:6px; padding:10px; font-size:16px; font-family:inherit; }
  .row input { flex:1; min-width:200px; background:#1e293b; color:#e2e8f0; border:1px solid #334155; border-radius:6px; padding:10px; font-size:16px; }
  .row button { background:#2196F3; color:#fff; border:0; border-radius:6px; padding:10px 16px; font-size:14px; cursor:pointer; }
  .row button:disabled { opacity:.5; cursor:wait; }
  .row button.plain { background:#334155; }
  #status { font-size:14px; line-height:1.6; margin:8px 0; min-height:1.6em; }
  details { font-size:13px; color:#94a3b8; line-height:1.8; }
  details .row { margin-top:8px; }
  summary { cursor:pointer; color:#64B5F6; }
  .thumb-ph { width:120px; height:68px; border-radius:6px; flex-shrink:0; background:#312e81; display:flex; align-items:center; justify-content:center; font-size:28px; }
  .fc-link { display:block; text-align:center; background:linear-gradient(135deg,#2196F3,#7c3aed); color:#fff; text-decoration:none;
             font-weight:bold; font-size:17px; padding:14px; border-radius:12px; margin-bottom:18px; }
  .fc-link small { display:block; font-weight:normal; font-size:12px; opacity:.85; margin-top:2px; }
</style>
</head>
<body>
<h1>🇯🇵 日文複習清單(__COUNT__)</h1>
<div class="hint">日本語原文 ＋ ひらがな 讀音並列學習 · 來源支援 YouTube 與 Threads</div>

<a class="fc-link" href="./flashcards.html">🃏 單字刷卡<small>把所有來源的單字集中起來,每天幾分鐘快速複習</small></a>

<section class="add">
  <form class="row" id="add-form">
    <input id="yt-url" type="url" required placeholder="貼上 YouTube 影片 / 播放清單 / Threads 貼文網址" aria-label="來源網址">
    <button id="go">產生複習頁面</button>
  </form>
  <details id="manual-box">
    <summary>Threads 讀不到內容?改貼貼文文字(選填)</summary>
    <div class="row">
      <textarea id="manual-text" rows="4" placeholder="直接貼上貼文的日文文字。填了就不會去抓網頁,網址仍會留作原貼文連結" aria-label="手動貼上的文字"></textarea>
    </div>
  </details>
  <div id="status" role="status"></div>
  <details id="setup">
    <summary>GitHub 權杖設定(每個瀏覽器只需一次)</summary>
    <ol>
      <li>開啟 <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">建立 fine-grained token</a></li>
      <li>Repository access 選 <b>Only select repositories</b>,只勾這個 repo</li>
      <li>Permissions 加入 <b>Actions</b>,設為 <b>Read and write</b></li>
      <li>設定到期日,產生後貼到下面。權杖只存在這個瀏覽器,請勿在公用電腦儲存</li>
    </ol>
    <div class="row">
      <input id="token" type="password" autocomplete="off" placeholder="github_pat_..." aria-label="GitHub 權杖">
      <button type="button" id="save">儲存權杖</button>
      <button type="button" id="clear" class="plain">清除</button>
    </div>
  </details>
</section>

__ITEMS__

<script>
var WORKFLOW_NAME = '產生日文複習頁面';
var TOKEN_KEY = 'jpn_gh_token';
var memoryToken = '';

function repoInfo() {
  var host = window.location.hostname;
  var first = window.location.pathname.split('/').filter(Boolean)[0] || '';
  var repo = (!first || /\.html$/.test(first)) ? host : first;
  return { owner: host.split('.')[0], repo: repo };
}
function getToken() {
  try { return localStorage.getItem(TOKEN_KEY) || memoryToken; } catch (e) { return memoryToken; }
}
function say(text, link) {
  var box = document.getElementById('status');
  box.textContent = text + ' ';
  if (link) {
    var a = document.createElement('a');
    a.href = link.href; a.textContent = link.label;
    box.appendChild(a);
  }
}
async function gh(path, options) {
  var r = repoInfo();
  var opts = options || {};
  opts.cache = 'no-store';
  opts.headers = { 'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + getToken() };
  var res = await fetch('https://api.github.com/repos/' + r.owner + '/' + r.repo + path, opts);
  if (!res.ok) {
    var hints = { 401: '權杖無效或已過期', 403: '權限不足,或 API 次數超過限制',
                  404: '找不到 repo,請確認權杖有勾選它', 422: 'GitHub 拒絕這次觸發,請檢查 workflow 設定' };
    throw new Error((hints[res.status] || 'GitHub API 錯誤') + '(' + res.status + ')');
  }
  if (res.status === 204) return null;
  return res.json();
}
function sleep(ms) { return new Promise(function (ok) { setTimeout(ok, ms); }); }

async function generate(url, manualText) {
  say('送出中…');
  var list = await gh('/actions/workflows?per_page=100');
  var wf = list.workflows.filter(function (w) { return w.name === WORKFLOW_NAME; })[0];
  if (!wf) throw new Error('找不到名為「' + WORKFLOW_NAME + '」的 workflow');
  var info = await gh('');
  var runsPath = '/actions/workflows/' + wf.id + '/runs?event=workflow_dispatch&per_page=10';
  var before = (await gh(runsPath)).workflow_runs;
  var lastId = before.reduce(function (m, x) { return Math.max(m, x.id); }, 0);
  await gh('/actions/workflows/' + wf.id + '/dispatches', {
    method: 'POST',
    body: JSON.stringify({ ref: info.default_branch, inputs: { source_url: url, manual_text: manualText || '' } })
  });
  say('已送出,等待 GitHub 開始執行…');

  var run = null, errors = 0;
  for (var i = 0; i < 180; i++) {          // 最多追蹤約 30 分鐘
    await sleep(10000);
    try {
      if (!run) {
        var fresh = (await gh(runsPath)).workflow_runs.filter(function (x) { return x.id > lastId; });
        run = fresh[fresh.length - 1] || null;
      } else {
        run = await gh('/actions/runs/' + run.id);
      }
      errors = 0;
    } catch (e) {
      if (++errors >= 5) throw new Error('已送出,但無法查詢進度:' + e.message);
      continue;
    }
    if (!run) continue;
    var log = { href: run.html_url, label: '查看執行紀錄' };
    if (run.status !== 'completed') {
      say(run.status === 'in_progress' ? '產生中,通常需要幾分鐘…' : '排隊中…', log);
    } else if (run.conclusion === 'success') {
      say('完成了。如果清單還沒更新,稍等一分鐘再重整。',
          { href: '?t=' + Date.now(), label: '重新整理清單' });
      return;
    } else {
      say(run.conclusion === 'cancelled' ? '這次執行被取消了。' : '產生失敗。', log);
      return;
    }
  }
  say('等待超過 30 分鐘,請到 GitHub Actions 頁面確認。');
}

document.getElementById('add-form').addEventListener('submit', async function (e) {
  e.preventDefault();
  var url = document.getElementById('yt-url').value.trim();
  var manual = document.getElementById('manual-text').value.trim();
  if (!/^https:\/\/((www\.|m\.)?youtube\.com|youtu\.be|(www\.)?threads\.(net|com))\//.test(url)) {
    say('請貼 https:// 開頭的 YouTube 或 Threads 網址。'); return;
  }
  if (window.location.hostname.indexOf('.github.io') === -1) {
    say('請從 GitHub Pages 網址開啟這個頁面。'); return;
  }
  if (!getToken()) {
    document.getElementById('setup').open = true;
    say('請先在下方儲存 GitHub 權杖。'); return;
  }
  var go = document.getElementById('go');
  go.disabled = true;
  try { await generate(url, manual); }
  catch (err) { say(err.message); }
  go.disabled = false;
});
document.getElementById('save').addEventListener('click', function () {
  var input = document.getElementById('token');
  if (!input.value.trim()) return;
  memoryToken = input.value.trim();
  try { localStorage.setItem(TOKEN_KEY, memoryToken); say('權杖已儲存。'); }
  catch (e) { say('瀏覽器不允許儲存,權杖只在本次開啟期間有效。'); }
  input.value = '';
});
document.getElementById('clear').addEventListener('click', function () {
  memoryToken = '';
  try { localStorage.removeItem(TOKEN_KEY); } catch (e) {}
  say('權杖已清除。');
});

function deleteVideo(id) {
  var r = repoInfo();
  var actionsUrl = 'https://github.com/' + r.owner + '/' + r.repo + '/actions/workflows/delete_video.yml';

  var doOpen = function() {
    alert('已複製項目 ID:' + id + '\n\n即將開啟「刪除線上複習頁面」的 Action 頁面,\n貼上這個 ID 到 item_id 欄位,按 Run workflow 即可刪除。');
    window.open(actionsUrl, '_blank');
  };

  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(id).then(doOpen).catch(doOpen);
  } else {
    doOpen();
  }
}
</script>
</body>
</html>"""


def build_index_html():
    """重建複習清單首頁。刪除按鈕會複製影片 ID 並開啟「刪除」workflow 頁面(靜態網站沒有後端)。"""
    manifest = load_manifest()
    files = [
        f for f in glob.glob(os.path.join(ONLINE_STUDY_DIR, "*.html"))
        if os.path.basename(f) not in ("index.html", "flashcards.html")
    ]

    entries = []
    for f in files:
        vid = os.path.splitext(os.path.basename(f))[0]
        meta = manifest.get(vid, {})
        if isinstance(meta, str):
            meta = {"subject": vid, "url": f"https://www.youtube.com/watch?v={vid}", "created": meta}
        kind = meta.get("source") or ("threads" if vid.startswith("th_") else "text" if vid.startswith("tx_") else "youtube")
        entries.append({
            "video_id": vid,
            "kind": kind,
            "subject": meta.get("subject") or vid,
            "url": meta.get("url") or (f"https://www.youtube.com/watch?v={vid}" if kind == "youtube" else ""),
            "created": meta.get("created") or "",
        })
    entries.sort(key=lambda e: e["created"], reverse=True)

    items_html = ""
    for e in entries:
        display_time = e["created"].replace("T", " ")[:16] if e["created"] else "(時間未知)"
        vid = html_lib.escape(e["video_id"])
        if e["kind"] == "youtube":
            thumb = f'<img src="https://i.ytimg.com/vi/{vid}/mqdefault.jpg" loading="lazy" alt="">'
            ext_label = "▶ 原始影片"
        else:
            thumb = f'<div class="thumb-ph">{"🧵" if e["kind"] == "threads" else "📝"}</div>'
            ext_label = "🧵 原貼文"
        ext_link = (f'<a class="yt-link" href="{html_lib.escape(e["url"])}" target="_blank" rel="noopener">{ext_label}</a>'
                    if e["url"] else "")
        items_html += f"""
        <div class="item">
          <a class="item-link" href="./{vid}.html">
            {thumb}
            <div class="meta">
              <div class="subject">{html_lib.escape(e['subject'])}</div>
              <div class="date">{html_lib.escape(display_time)}</div>
              <div class="vid">ID: {vid}</div>
            </div>
          </a>
          <div class="item-actions">
            {ext_link}
            <button class="del-btn" onclick="deleteVideo('{vid}')">🗑 刪除</button>
          </div>
        </div>"""

    index_html = (INDEX_TEMPLATE
                  .replace("__COUNT__", str(len(entries)))
                  .replace("__ITEMS__", items_html if items_html
                           else '<p class="empty">目前還沒有產生任何複習頁面。</p>'))
    with open(os.path.join(ONLINE_STUDY_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)


def delete_video(video_id):
    """刪除指定項目(YouTube 影片 ID、th_xxx、tx_xxx)的複習頁面(html + manifest 紀錄),並重建 index.html。"""
    manifest = load_manifest()
    existed_in_manifest = video_id in manifest
    manifest.pop(video_id, None)
    save_manifest(manifest)

    html_path = os.path.join(ONLINE_STUDY_DIR, f"{video_id}.html")
    existed_file = os.path.exists(html_path)
    if existed_file:
        os.remove(html_path)

    if not existed_in_manifest and not existed_file:
        print(f"⚠️ 找不到項目「{video_id}」的複習頁面或 manifest 紀錄,可能已經被刪除過了。")
    else:
        print(f"🗑️ 已刪除:{video_id}(html: {'有' if existed_file else '無'}, manifest: {'有' if existed_in_manifest else '無'})")

    build_index_html()
    print("✅ 已更新 index.html 清單頁")


def process_source(source):
    """處理單一來源:分析出題、寫入 html、記錄 manifest。回傳是否成功。"""
    print(f"🌐 分析中({source['kind']}):{source['url'] or source['id']}")
    try:
        quiz_data = generate_quiz(source)
    except Exception as e:
        print(f"❌ 這個來源處理失敗,略過繼續:{type(e).__name__}: {e}")
        return False

    html_out = build_online_study_html(source, quiz_data)
    out_path = os.path.join(ONLINE_STUDY_DIR, f"{source['id']}.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_out)
    print(f"✅ 已產生:{out_path}")

    record_manifest(source["id"], quiz_data.get("subject", ""), source["url"], source["kind"])
    return True


USAGE = ("❌ 沒有收到參數。用法:\n"
         "  YouTube 影片:python generate_from_url.py \"https://www.youtube.com/watch?v=xxxxxxxxxxx\"\n"
         "  播放清單:    python generate_from_url.py \"https://www.youtube.com/playlist?list=xxxxxxxxxxx\"\n"
         "  Threads 貼文:python generate_from_url.py \"https://www.threads.com/@user/post/xxxxxxx\"\n"
         "  手動貼文字:  MANUAL_TEXT=\"日文內容\" python generate_from_url.py \"<網址或 text>\"\n"
         "  刪除頁面:    python generate_from_url.py --delete <項目ID>\n"
         "  重建清單頁:  python generate_from_url.py --rebuild-index")


def main():
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print(USAGE)
        sys.exit(1)

    if sys.argv[1] == "--rebuild-index":
        build_index_html()
        print("✅ 已重建 index.html 清單頁")
        return

    if sys.argv[1] == "--delete":
        if len(sys.argv) < 3 or not sys.argv[2].strip():
            print("❌ 沒有收到要刪除的項目 ID 參數。")
            sys.exit(1)
        delete_video(sys.argv[2].strip())
        return

    url = sys.argv[1].strip()
    manual_text = os.environ.get("MANUAL_TEXT", "").strip()

    # 播放清單模式(Threads 網址優先判斷,避免被 YouTube 規則誤判)
    playlist_id = None if parse_threads_url(url) else extract_playlist_id_from_url(url)
    if playlist_id and not extract_video_id_from_url(url):
        print("📋 偵測到播放清單網址,正在讀取清單內容(YouTube Data API v3)...")
        try:
            video_ids, truncated = fetch_playlist_video_ids(playlist_id)
        except Exception as e:
            print(f"❌ 無法讀取播放清單內容:{type(e).__name__}: {e}")
            sys.exit(1)

        if not video_ids:
            print("⚠️ 讀不到任何影片,可能是清單為空、設為私人,或播放清單 ID 不正確。")
            sys.exit(1)

        print(f"📋 共讀到 {len(video_ids)} 支影片。")
        if truncated:
            print(f"   ⚠️ 清單影片數量超過單次上限({MAX_PLAYLIST_VIDEOS} 支),只處理前 {MAX_PLAYLIST_VIDEOS} 支。")

        success_count = 0
        for idx, vid in enumerate(video_ids, 1):
            print(f"---- [{idx}/{len(video_ids)}] ----")
            src = {"kind": "youtube", "id": vid, "url": f"https://www.youtube.com/watch?v={vid}",
                   "author": "", "text": "", "media": []}
            if process_source(src):
                success_count += 1
            time.sleep(5)  # 稍微錯開,避免瞬間對 Gemini API 打太多請求

        build_index_html()
        print(f"✅ 播放清單處理完成:{success_count}/{len(video_ids)} 支成功,已更新 index.html 清單頁")
        if success_count == 0:
            sys.exit(1)
        return

    # 單一來源:YouTube 影片 / Threads 貼文 / 手動貼的文字
    try:
        source = build_source(url, manual_text)
    except Exception as e:
        print(f"❌ {e}")
        if parse_threads_url(url):
            print("💡 Threads 沒有公開 API,GitHub Actions 的 IP 有時會被擋。"
                  "請重新執行並在「manual_text」欄位貼上貼文文字(清單頁也有『改貼貼文文字』欄位)。")
        sys.exit(1)

    ok = process_source(source)
    build_index_html()
    print("✅ 已更新 index.html 清單頁")
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
