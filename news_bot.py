import os
import re
import json
import time
import random
import asyncio
import urllib.request
import xml.etree.ElementTree as ET
import subprocess
import requests
import edge_tts
from google import genai
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

# ==========================================
# 1. API ANAHTARLARI VE AYARLAR
# ==========================================
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY")
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID")
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET")

YT_REFRESH_TOKEN_EN = os.environ.get("YT_REFRESH_TOKEN_EN")
YT_REFRESH_TOKEN_TR = os.environ.get("YT_REFRESH_TOKEN_TR")

STATE_FILE = "radar_state.json"
COOLDOWN_SECONDS = 5400  # Aynı kanala en az 1.5 saat arayla atar

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3-pro-preview",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.0-flash"
]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": "https://pixabay.com/"
}

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"history": [], "last_post_en": 0, "last_post_tr": 0}

def save_state(state):
    state["history"] = state.get("history", [])[-150:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

def generate_with_fallback(prompt):
    client = genai.Client(api_key=GEMINI_API_KEY)
    last_err = None
    for model_name in GEMINI_MODELS:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt
            )
            if response and response.text:
                print(f"Kullanilan Gemini modeli: {model_name}")
                return response.text
        except Exception as e:
            last_err = e
            print(f"Model atlandi ({model_name}): {e}")
    raise RuntimeError(f"Hicbir Gemini modeli yanit vermedi. Son hata: {last_err}")

# ==========================================
# 2. DEV HABER RADARI (GÖRSEL URL'LERİYLE BİRLİKTE)
# ==========================================
def extract_image_from_entry(entry):
    for elem in entry.iter():
        tag = elem.tag.lower()
        if tag.endswith("content") or tag.endswith("thumbnail") or tag.endswith("enclosure"):
            url = elem.attrib.get("url", "")
            if any(ext in url.lower() for ext in [".jpg", ".jpeg", ".png", ".webp"]) or "image" in elem.attrib.get("type", ""):
                return url
    return ""

def fetch_all_sources(lang="EN"):
    items = []

    geos = ["US", "GB"] if lang == "EN" else ["TR"]
    for geo in geos:
        try:
            r = requests.get(f"https://trends.google.com/trending/rss?geo={geo}", headers=BROWSER_HEADERS, timeout=12)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                for item in root.findall(".//item")[:10]:
                    t = item.find("title")
                    img = ""
                    for child in item:
                        if child.tag.endswith("picture") and child.text:
                            img = child.text.strip()
                    if t is not None and t.text:
                        items.append({
                            "source": f"Google Trends {geo}",
                            "title": t.text.strip(),
                            "image": img
                        })
        except Exception:
            pass

    if lang == "EN":
        subs = ["gaming", "Games", "technology", "worldnews", "news", "science", "movies", "pcgaming", "PS5", "GTA6", "formula1"]
    else:
        subs = ["Turkey", "oyun", "technology", "worldnews", "bilim", "gaming"]

    for sub in subs:
        try:
            url = f"https://www.reddit.com/r/{sub}/hot.json?limit=6"
            r = requests.get(url, headers={"User-Agent": "BreakingNewsHunter/4.1"}, timeout=8)
            if r.status_code == 200:
                for p in r.json().get("data", {}).get("children", []):
                    d = p.get("data", {})
                    if not d.get("stickied") and d.get("score", 0) > 200:
                        img = ""
                        preview = d.get("preview", {}).get("images", [])
                        if preview:
                            img = preview[0].get("source", {}).get("url", "").replace("&amp;", "&")
                        items.append({
                            "source": f"Reddit r/{sub}",
                            "title": d.get("title", "").strip(),
                            "image": img
                        })
        except Exception:
            pass

    rss_feeds = [
        ("IGN", "https://feeds.ign.com/ign/all"),
        ("TheVerge", "https://www.theverge.com/rss/index.xml"),
        ("BBC World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
        ("HackerNews", "https://hnrss.org/frontpage?points=150")
    ] if lang == "EN" else [
        ("NTV Son Dakika", "https://www.ntv.com.tr/son-dakika.rss"),
        ("DonanımHaber", "https://www.donanimhaber.com/rss/tum/"),
        ("Webtekno", "https://www.webtekno.com/rss.xml"),
        ("IGN", "https://feeds.ign.com/ign/all")
    ]

    for src_name, feed_url in rss_feeds:
        try:
            r = requests.get(feed_url, headers=BROWSER_HEADERS, timeout=10)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                entries = root.findall(".//item")[:5] + root.findall(".//{http://www.w3.org/2005/Atom}entry")[:5]
                for entry in entries:
                    t = entry.find("title")
                    if t is None:
                        t = entry.find("{http://www.w3.org/2005/Atom}title")
                    if t is not None and t.text:
                        img = extract_image_from_entry(entry)
                        items.append({
                            "source": src_name,
                            "title": t.text.strip(),
                            "image": img
                        })
        except Exception:
            pass

    random.shuffle(items)
    selected = items[:28]
    for idx, it in enumerate(selected):
        it["id"] = idx
    return selected

# ==========================================
# 3. GEMINI EDİTÖR FİLTRESİ + TAM SEO PAKETİ
# ==========================================
def evaluate_and_write_script(feed_items, history_list, lang="EN"):
    past = "\n".join(history_list[-25:]) if history_list else "None"
    feed_lines = "\n".join([f"ID:{it['id']} | [{it['source']}] {it['title']}" for it in feed_items])

    if lang == "EN":
        prompt = f"""
You are a ruthless viral YouTube Shorts editor scanning breaking news across gaming, tech, world events, science, and pop culture.

LIVE FEED:
{feed_lines}

ALREADY PUBLISHED TOPICS (NEVER REPEAT):
{past}

TASK:
1. Scan the live feed for a genuinely shocking, viral-worthy breaking story (major game leak/announcement, crazy tech breakthrough, massive internet drama, bizarre world event, sports shock).
2. If ALL items are boring or already covered, set "publish": false.
3. If you find an 8/10 or higher banger story, set "publish": true, return its exact "selected_id", and write a fast-paced 25-30 second Shorts script (65-80 words) plus complete YouTube SEO metadata.

SCRIPT & SEO RULES:
- First sentence MUST be an explosive 1-sentence hook that stops scrolling immediately.
- Short, punchy, conversational sentences. End with a polarizing question to spark comments.
- No emojis, hashtags, or brackets in "script".
- "keywords" must be 4 simple English visual search queries for Pixabay stock videos.
- "youtube_tags" must be 12 relevant high-traffic YouTube SEO tags (strings without #).
- Output ONLY valid JSON:
{{
  "publish": true,
  "selected_id": 0,
  "topic_id": "short keyword summary",
  "title": "Viral title under 55 chars without colons #shorts #news #viral",
  "description": "Engaging 2-sentence YouTube description with relevant hashtags at the end.",
  "youtube_tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6", "tag7", "tag8", "tag9", "tag10", "shorts", "breaking news"],
  "script": "Spoken English narration only.",
  "keywords": ["stock video query 1", "stock video query 2", "stock video query 3", "stock video query 4"]
}}
"""
    else:
        prompt = f"""
Sen oyun, teknoloji, bilim, dünya ve Türkiye gündemini tarayan acımasız bir viral YouTube Shorts haber editörüsün.

CANLI HABER AKIŞI:
{feed_lines}

DAHA ÖNCE YAYINLANAN KONULAR (ASLA TEKRAR ETME):
{past}

GÖREVİN:
1. Akıştaki haberleri tara; gerçekten şok edici, büyük bir oyun sızıntısı/duyurusu, çılgın bir teknoloji gelişmesi, viral bir olay veya herkesin konuşacağı sıcak bir gelişme var mı bak.
2. Eğer listedeki her şey sıradan veya yukarıda zaten işlenmişse "publish": false döndür.
3. Eğer 10 üzerinden en az 8 puanlık bomba bir haber yakaladıysan "publish": true yap, seçtiğin haberin "selected_id" numarasını yaz ve 25-30 saniyelik (60-75 kelimelik) akıcı bir Türkçe Shorts metni ile eksiksiz YouTube SEO verisi oluştur.

METİN VE SEO KURALLARI:
- İlk cümle izleyicinin kaydırmasını anında durduracak sert bir kanca (hook) olsun.
- Kısa, vurucu, gerçek bir insan anlatıyormuş gibi doğal ve tempolu cümleler kur. Son cümlede yorum başlatacak net bir soru sor.
- "script" içinde emoji, hashtag veya parantez olmasın.
- "keywords" alanı Pixabay stok video araması için 4 basit İNGİLİZCE kelime olsun.
- "youtube_tags" alanı YouTube aramaları için 12 adet Türkçe/İngilizce yüksek hacimli SEO etiketi olsun (# işareti olmadan).
- SADECE geçerli JSON döndür:
{{
  "publish": true,
  "selected_id": 0,
  "topic_id": "haberin kisa ozeti",
  "title": "İki nokta kullanmadan 55 karakter altı vurucu Türkçe başlık #shorts #haber #gündem",
  "description": "Konuyu özetleyen dikkat çekici 2 cümlelik Türkçe YouTube açıklaması ve sonunda ilgili hashtagler.",
  "youtube_tags": ["etiket1", "etiket2", "etiket3", "etiket4", "etiket5", "etiket6", "etiket7", "etiket8", "son dakika", "gündem", "haber", "shorts"],
  "script": "Sadece seslendirilecek Türkçe metin.",
  "keywords": ["english query 1", "english query 2", "english query 3", "english query 4"]
}}
"""

    raw = generate_with_fallback(prompt).strip()
    raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    data = json.loads(raw)
    if data.get("title"):
        data["title"] = data["title"].replace(":", " -")[:95]
    return data

# ==========================================
# 4. NEURAL SES (RETRY + YEDEK SES) + PARLAYAN ALTYAZI
# ==========================================
def format_ass_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    cs = int(round((seconds - int(seconds)) * 100))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

def tr_upper(text):
    return text.replace("i", "İ").replace("ı", "I").upper()

async def generate_voice_and_ass(text, lang="EN", audio_path="voice.mp3", ass_path="subs.ass"):
    voices = ["en-US-AndrewNeural", "en-US-BrianNeural", "en-US-GuyNeural"] if lang == "EN" else ["tr-TR-AhmetNeural", "tr-TR-EmelNeural"]
    banner_text = "BREAKING NEWS" if lang == "EN" else "SON DAKİKA"

    word_timings = []
    success = False
    last_err = None

    for attempt in range(4):
        voice_name = voices[attempt % len(voices)]
        try:
            communicate = edge_tts.Communicate(text, voice_name, rate="+7%")
            temp_timings = []
            with open(audio_path, "wb") as f:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
                    elif chunk["type"] == "WordBoundary":
                        start_sec = chunk["offset"] / 10_000_000
                        dur_sec = chunk["duration"] / 10_000_000
                        temp_timings.append({
                            "word": chunk["text"],
                            "start": start_sec,
                            "end": start_sec + dur_sec
                        })
            if os.path.exists(audio_path) and os.path.getsize(audio_path) > 2000:
                word_timings = temp_timings
                success = True
                print(f"[{lang}] Ses uretildi ({voice_name})")
                break
        except Exception as e:
            last_err = e
            print(f"[{lang}] TTS deneme {attempt+1} ({voice_name}) hatasi: {e}")
            await asyncio.sleep(2 + attempt * 2)

    if not success:
        raise RuntimeError(f"Ses uretilemedi: {last_err}")

    total_end = (word_timings[-1]["end"] + 0.5) if word_timings else 30.0

    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,78,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,5,60,60,250,1
Style: Banner,DejaVu Sans,44,&H00FFFFFF,&H00FFFFFF,&H000000CC,&H000000CC,-1,0,0,0,100,100,2,0,3,14,0,8,40,40,180,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 1,0:00:00.00,{format_ass_time(total_end)},Banner,,0,0,0,,  {banner_text}  
"""
    lines = []
    chunk_size = 3
    for i in range(0, len(word_timings), chunk_size):
        group = word_timings[i:i + chunk_size]
        for idx, active_w in enumerate(group):
            w_start = active_w["start"]
            if idx + 1 < len(group):
                w_end = group[idx + 1]["start"]
            elif i + chunk_size < len(word_timings):
                w_end = word_timings[i + chunk_size]["start"]
            else:
                w_end = active_w["end"] + 0.35

            rendered_words = []
            for j, w_obj in enumerate(group):
                clean_w = tr_upper(w_obj["word"]) if lang == "TR" else w_obj["word"].upper()
                if j == idx:
                    rendered_words.append(r"{\c&H0000FFFF&\fscx115\fscy115}" + clean_w + r"{\c&H00FFFFFF&\fscx100\fscy100}")
                else:
                    rendered_words.append(clean_w)

            line_text = " ".join(rendered_words)
            lines.append(f"Dialogue: 0,{format_ass_time(w_start)},{format_ass_time(w_end)},Default,,0,0,0,,{line_text}")

    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass_header + "\n".join(lines))

# ==========================================
# 5. ORİJİNAL HABER MANŞET KARTI + KLİP İNDİRME (403 FIX)
# ==========================================
def create_headline_card_clip(image_url, prefix="en", duration=4.2):
    if not image_url:
        return None
    img_path = f"{prefix}_headline_raw.jpg"
    out_clip = f"{prefix}_headline_card.mp4"
    try:
        r = requests.get(image_url, headers=BROWSER_HEADERS, timeout=10)
        if r.status_code != 200 or len(r.content) < 3000:
            return None
        with open(img_path, "wb") as f:
            f.write(r.content)

        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", img_path,
            "-t", f"{duration:.2f}",
            "-filter_complex",
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5,eq=brightness=-0.18[bg];"
            "[0:v]scale=940:-2:force_original_aspect_ratio=decrease,pad=iw+16:ih+16:8:8:white[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2-140",
            "-r", "30", "-an", "-c:v", "libx264", "-preset", "fast", out_clip
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return out_clip
    except Exception:
        return None

def download_clips(keywords, prefix="en"):
    clip_files = []
    search_list = list(keywords[:4]) + ["technology digital", "world news breaking"]

    for i, kw in enumerate(search_list):
        if len(clip_files) >= 4:
            break
        try:
            url = f"https://pixabay.com/api/videos/?key={PIXABAY_API_KEY}&q={requests.utils.quote(kw)}&per_page=6"
            r = requests.get(url, headers=BROWSER_HEADERS, timeout=15).json()
            hits = r.get("hits", [])
            if hits:
                vid = random.choice(hits)
                vid_url = vid["videos"]["medium"]["url"]
                vid_resp = requests.get(vid_url, headers=BROWSER_HEADERS, timeout=25)
                if vid_resp.status_code == 200 and len(vid_resp.content) > 50000:
                    fname = f"{prefix}_clip_{len(clip_files)}.mp4"
                    with open(fname, "wb") as f:
                        f.write(vid_resp.content)
                    clip_files.append(fname)
                    print(f"[{prefix.upper()}] Klip indirildi ({kw})")
        except Exception as e:
            print(f"Klip indirme hatasi ({kw}):", e)
    return clip_files

def build_video(clip_files, audio_path, ass_path, output_path, headline_clip=None, prefix="en"):
    probe = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", audio_path
    ]).decode().strip()
    total_dur = float(probe) + 0.4

    norm_clips = []
    remaining_dur = total_dur
    if headline_clip and os.path.exists(headline_clip):
        norm_clips.append(headline_clip)
        remaining_dur = max(5.0, total_dur - 4.0)

    clip_dur = (remaining_dur / len(clip_files)) + 0.5
    for idx, c in enumerate(clip_files):
        out_c = f"{prefix}_norm_{idx}.mp4"
        cmd = [
            "ffmpeg", "-y", "-stream_loop", "-1", "-i", c,
            "-t", f"{clip_dur:.2f}",
            "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,eq=brightness=-0.08:contrast=1.14",
            "-r", "30", "-an", "-c:v", "libx264", "-preset", "fast", out_c
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        norm_clips.append(out_c)

    concat_file = f"{prefix}_concat.txt"
    with open(concat_file, "w") as f:
        for nc in norm_clips:
            f.write(f"file '{nc}'\n")

    final_cmd = [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", concat_file,
        "-i", audio_path,
        "-f", "lavfi", "-i", f"sine=frequency=55:duration={total_dur:.2f}",
        "-filter_complex",
        f"[0:v]ass={ass_path}[v];[2:a]volume=0.035[bg];[1:a][bg]amix=inputs=2:duration=first[a]",
        "-map", "[v]", "-map", "[a]",
        "-t", f"{total_dur:.2f}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "22",
        "-c:a", "aac", "-b:a", "192k",
        output_path
    ]
    subprocess.run(final_cmd, check=True)

# ==========================================
# 6. YOUTUBE YÜKLEME (TAM BAŞLIK + AÇIKLAMA + SEO ETİKETLERİ)
# ==========================================
def upload_to_youtube(video_path, decision, refresh_token, lang="EN"):
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=YT_CLIENT_ID,
        client_secret=YT_CLIENT_SECRET
    )
    youtube = build("youtube", "v3", credentials=creds)

    title = decision["title"]
    desc = decision.get("description", decision["script"])
    tags = decision.get("youtube_tags", [])
    if not tags:
        tags = ["shorts", "news", "trending", "viral", "gaming", "tech"] if lang == "EN" else ["shorts", "haber", "gündem", "son dakika", "oyun", "teknoloji"]

    # YouTube etiket sınırını (500 karakter) aşmamak için temizle
    clean_tags = []
    total_len = 0
    for t in tags:
        t_clean = str(t).replace("#", "").strip()
        if t_clean and total_len + len(t_clean) < 450:
            clean_tags.append(t_clean)
            total_len += len(t_clean)

    body = {
        "snippet": {
            "title": title,
            "description": f"{desc}\n\n{decision['script']}",
            "tags": clean_tags,
            "categoryId": "25"
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False
        }
    }
    media = MediaFileUpload(video_path, chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = request.execute()
    print(f"[{lang}] YUKLENDI! Video ID:", response.get("id"))

# ==========================================
# 7. ANA DEVRİYE AKIŞI
# ==========================================
def patrol_channel(lang, refresh_token, state, force_run=False):
    last_key = "last_post_en" if lang == "EN" else "last_post_tr"
    elapsed = time.time() - state.get(last_key, 0)

    if not force_run and elapsed < COOLDOWN_SECONDS:
        print(f"[{lang}] Soguma suresinde ({int((COOLDOWN_SECONDS - elapsed)/60)} dk kaldi), pas geciliyor.")
        return

    print(f"\n[{lang}] Tum kaynaklar taraniyor...")
    feed_items = fetch_all_sources(lang=lang)
    decision = evaluate_and_write_script(feed_items, state.get("history", []), lang=lang)

    if not decision.get("publish") and not force_run:
        print(f"[{lang}] Su an bomba gibi bir haber yok, zorlama video atilmadi.")
        return

    selected_id = decision.get("selected_id", 0)
    matched_item = next((it for it in feed_items if it["id"] == selected_id), feed_items[0] if feed_items else {})
    image_url = matched_item.get("image", "")

    print(f"[{lang}] BOMBA HABER YAKALANDI: {decision.get('title')}")
    prefix = lang.lower()
    audio_file = f"{prefix}_voice.mp3"
    ass_file = f"{prefix}_subs.ass"
    out_video = f"{prefix}_final_short.mp4"

    asyncio.run(generate_voice_and_ass(decision["script"], lang=lang, audio_path=audio_file, ass_path=ass_file))
    headline_clip = create_headline_card_clip(image_url, prefix=prefix)
    clips = download_clips(decision["keywords"], prefix=prefix)
    if not clips:
        print(f"[{lang}] Klip bulunamadi, atlaniyor.")
        return

    build_video(clips, audio_file, ass_file, out_video, headline_clip=headline_clip, prefix=prefix)
    upload_to_youtube(out_video, decision, refresh_token, lang=lang)

    state["history"].append(f"{decision.get('topic_id')} - {decision.get('title')}")
    state[last_key] = time.time()

if __name__ == "__main__":
    state = load_state()
    is_manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"

    if YT_REFRESH_TOKEN_EN:
        try:
            patrol_channel("EN", YT_REFRESH_TOKEN_EN, state, force_run=is_manual)
        except Exception as e:
            print("[EN] Hata:", e)

    if YT_REFRESH_TOKEN_TR:
        try:
            patrol_channel("TR", YT_REFRESH_TOKEN_TR, state, force_run=is_manual)
        except Exception as e:
            print("[TR] Hata:", e)

    save_state(state)
