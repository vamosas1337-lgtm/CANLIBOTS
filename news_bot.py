import os
import re
import json
import time
import random
import asyncio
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
YT_CLIENT_ID = os.environ.get("YT_CLIENT_ID")
YT_CLIENT_SECRET = os.environ.get("YT_CLIENT_SECRET")

YT_REFRESH_TOKEN_EN = os.environ.get("YT_REFRESH_TOKEN_EN")
YT_REFRESH_TOKEN_TR = os.environ.get("YT_REFRESH_TOKEN_TR")

STATE_FILE = "radar_state.json"
COOLDOWN_SECONDS = 5400  # 1.5 saat

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3-pro-preview",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash"
]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9,tr;q=0.8"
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
# 2. CANLI HABER RADARI
# ==========================================
def clean_html(text):
    if not text:
        return ""
    return re.sub(r"<[^>]+>", "", text).strip()[:320]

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

    rss_feeds = [
        ("Google News US", "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en"),
        ("Google News Tech", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en"),
        ("IGN", "https://feeds.ign.com/ign/all"),
        ("TheVerge", "https://www.theverge.com/rss/index.xml"),
        ("BBC Tech", "https://feeds.bbci.co.uk/news/technology/rss.xml")
    ] if lang == "EN" else [
        ("Google News TR", "https://news.google.com/rss?hl=tr&gl=TR&ceid=TR:tr"),
        ("Google News Bilim/Teknoloji", "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=tr&gl=TR&ceid=TR:tr"),
        ("Webtekno", "https://www.webtekno.com/rss.xml"),
        ("DonanımHaber", "https://www.donanimhaber.com/rss/tum/"),
        ("IGN", "https://feeds.ign.com/ign/all")
    ]

    for src_name, feed_url in rss_feeds:
        try:
            r = requests.get(feed_url, headers=BROWSER_HEADERS, timeout=10)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                entries = root.findall(".//item")[:6] + root.findall(".//{http://www.w3.org/2005/Atom}entry")[:6]
                for entry in entries:
                    t = entry.find("title")
                    if t is None:
                        t = entry.find("{http://www.w3.org/2005/Atom}title")

                    link_el = entry.find("link")
                    link_url = ""
                    if link_el is not None:
                        link_url = link_el.text.strip() if link_el.text else link_el.attrib.get("href", "")

                    desc_el = entry.find("description")
                    if desc_el is None:
                        desc_el = entry.find("{http://www.w3.org/2005/Atom}summary")
                    summary = clean_html(desc_el.text if desc_el is not None else "")

                    if t is not None and t.text:
                        img = extract_image_from_entry(entry)
                        items.append({
                            "source": src_name,
                            "title": t.text.strip(),
                            "summary": summary,
                            "link": link_url,
                            "image": img
                        })
        except Exception:
            pass

    subs = ["Games", "technology", "science", "Futurology"] if lang == "EN" else ["technology", "bilim", "oyun"]
    for sub in subs:
        try:
            url = f"https://www.reddit.com/r/{sub}/hot.json?limit=5"
            r = requests.get(url, headers={"User-Agent": "BreakingNewsHunter/7.0"}, timeout=8)
            if r.status_code == 200:
                for p in r.json().get("data", {}).get("children", []):
                    d = p.get("data", {})
                    if not d.get("stickied") and d.get("score", 0) > 500:
                        img = ""
                        preview = d.get("preview", {}).get("images", [])
                        if preview:
                            img = preview[0].get("source", {}).get("url", "").replace("&amp;", "&")
                        items.append({
                            "source": f"Reddit r/{sub}",
                            "title": d.get("title", "").strip(),
                            "summary": clean_html(d.get("selftext", "")),
                            "link": d.get("url", ""),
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
# 3. GEMINI VİRAL HABER SEÇİCİ
# ==========================================
def evaluate_and_write_script(feed_items, history_list, lang="EN"):
    past = "\n".join(history_list[-25:]) if history_list else "None"
    feed_lines = "\n".join([
        f"ID:{it['id']} | [{it['source']}] {it['title']} — Details: {it.get('summary', '')}"
        for it in feed_items
    ])

    if lang == "EN":
        prompt = f"""
You are a viral YouTube Shorts producer. Your channel ONLY covers mind-blowing tech, AI breakthroughs, major gaming news, space/science discoveries, and massive internet/pop-culture events.

LIVE FEED:
{feed_lines}

ALREADY PUBLISHED (NEVER REPEAT):
{past}

STRICT RULES:
1. BORING TOPICS ARE STRICTLY BANNED: Never pick routine politics, diplomatic meetings, stock market fluctuations, local crime, or mundane corporate earnings.
2. Pick the SINGLE most fascinating, real, verified story from the feed. If ALL items are boring, set "publish": false.
3. NEVER fabricate or exaggerate facts. Stick 100% to the real facts in the item.
4. Write a punchy 22-27 second Shorts script (55-70 words). Start with a gripping hook, explain the cool part fast, end with a sharp question.
5. "image_queries": Provide 4 exact, specific search queries to find REAL news photos, product shots, or gameplay screenshots of this exact news story (e.g. ["NVIDIA RTX 5090 graphics card", "Jensen Huang NVIDIA keynote", "RTX 5090 benchmark", "NVIDIA GPU"]).
6. Output ONLY valid JSON:
{{
  "publish": true,
  "selected_id": 0,
  "topic_id": "short factual summary",
  "title": "Punchy accurate title under 55 chars without colons #shorts #tech #news",
  "description": "Engaging 2-sentence description with hashtags.",
  "youtube_tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6", "tag7", "tag8", "shorts", "news"],
  "script": "Spoken English narration only.",
  "image_queries": ["exact query 1", "exact query 2", "exact query 3", "exact query 4"]
}}
"""
    else:
        prompt = f"""
Sen viral bir YouTube Shorts yapımcısısın. Kanalın SADECE akıl almaz teknoloji/yapay zeka gelişmeleri, büyük oyun haberleri, uzay/bilim keşifleri ve herkesin ilgisini çekecek çarpıcı olayları paylaşır.

CANLI HABER AKIŞI:
{feed_lines}

DAHA ÖNCE YAYINLANANLAR (ASLA TEKRAR ETME):
{past}

KESİN KURALLAR:
1. SIKICI HABERLER KESİNLİKLE YASAK: Siyasetçi açıklamaları, bakan görüşmeleri, borsa/döviz yorumları, sıradan adliye haberleri veya şirket bilançolarını ASLA seçme.
2. Listeden izleyiciyi gerçekten şaşırtacak, merak uyandıracak GERÇEK ve DOĞRULANMIŞ tek bir haberi seç. Eğer listedekilerin hepsi sıkıcıysa "publish": false döndür.
3. ASLA yalan bilgi uydurma veya abartma. Sadece haberdeki gerçek bilgiyi anlat.
4. 22-27 saniyelik (55-68 kelimelik) çok akıcı, temposu yüksek bir Türkçe metin yaz. İlk cümle merak uyandırsın, son cümle yorum sordursun.
5. "image_queries": Bu haberle ilgili GERÇEK haber fotoğrafları, ürün görselleri veya oyun ekran görüntüleri bulmak için 4 adet net arama terimi yaz (örneğin ["OpenAI GPT-5", "Sam Altman OpenAI", "ChatGPT interface", "OpenAI logo"]).
6. SADECE geçerli JSON döndür:
{{
  "publish": true,
  "selected_id": 0,
  "topic_id": "haberin gercek kisa ozeti",
  "title": "İki nokta kullanmadan 55 karakter altı ilgi çekici doğru başlık #shorts #teknoloji #haber",
  "description": "Haberi özetleyen dikkat çekici 2 cümlelik Türkçe açıklama ve hashtagler.",
  "youtube_tags": ["etiket1", "etiket2", "etiket3", "etiket4", "etiket5", "etiket6", "teknoloji", "gündem", "haber", "shorts"],
  "script": "Sadece seslendirilecek Türkçe metin.",
  "image_queries": ["exact query 1", "exact query 2", "exact query 3", "exact query 4"]
}}
"""

    raw = generate_with_fallback(prompt).strip()
    raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    data = json.loads(raw)
    if data.get("title"):
        data["title"] = data["title"].replace(":", " -")[:95]
    return data

# ==========================================
# 4. NEURAL SES + KELİME KELİME PARLAYAN ALTYAZI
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
            await asyncio.sleep(2 + attempt * 2)

    if not success:
        raise RuntimeError(f"Ses uretilemedi: {last_err}")

    total_end = (word_timings[-1]["end"] + 0.5) if word_timings else 26.0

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
# 5. SIFIR PIXABAY — GERÇEK HABER FOTOĞRAFI MOTORU
# ==========================================
def scrape_article_images(article_url):
    """Haber sayfasının içindeki kapak ve haber fotoğraflarını kazır."""
    found = []
    if not article_url:
        return found
    try:
        r = requests.get(article_url, headers=BROWSER_HEADERS, timeout=10, allow_redirects=True)
        if r.status_code == 200:
            # 1. og:image
            for m in re.finditer(r'property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', r.text, re.IGNORECASE):
                u = m.group(1).replace("&amp;", "&")
                if u.startswith("http") and "google.com" not in u and "gstatic" not in u:
                    found.append(u)
            # 2. Sayfa içindeki büyük haber görselleri
            for m in re.finditer(r'<img[^>]+src=["\'](https?://[^"\']+\.(?:jpg|jpeg|png|webp)[^"\']*)["\']', r.text, re.IGNORECASE):
                u = m.group(1).replace("&amp;", "&")
                if not any(bad in u.lower() for bad in ["logo", "icon", "avatar", "sprite", "ads", "banner", "1x1", "pixel"]):
                    if u not in found:
                        found.append(u)
    except Exception:
        pass
    return found[:4]

def search_bing_news_images(queries, limit=6):
    """Bing Görsel Arama üzerinden haberle birebir ilgili gerçek fotoğrafları çeker."""
    urls = []
    for q in queries:
        if len(urls) >= limit:
            break
        try:
            search_url = f"https://www.bing.com/images/search?q={requests.utils.quote(q)}&qft=+filterui:imagesize-large&form=IRFLTR"
            r = requests.get(search_url, headers=BROWSER_HEADERS, timeout=10)
            if r.status_code == 200:
                matches = re.findall(r'murl&quot;:&quot;(https?://[^&]+?)&quot;', r.text)
                for m_url in matches[:4]:
                    if not any(bad in m_url.lower() for bad in ["tiktok", "instagram", "facebook", "svg", "gif"]):
                        if m_url not in urls:
                            urls.append(m_url)
                            if len(urls) >= limit:
                                break
        except Exception:
            pass
    return urls

def search_youtube_thumbnails(query, limit=3):
    """Konuyla ilgili YouTube videolarının HD kapak fotoğraflarını yedek olarak çeker."""
    urls = []
    try:
        r = requests.get(f"https://www.youtube.com/results?search_query={requests.utils.quote(query)}", headers=BROWSER_HEADERS, timeout=10)
        if r.status_code == 200:
            vids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', r.text)
            seen = set()
            for vid in vids:
                if vid not in seen:
                    seen.add(vid)
                    urls.append(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg")
                    if len(urls) >= limit:
                        break
    except Exception:
        pass
    return urls

def make_animated_photo_clip(img_url, out_clip, duration=3.8, zoom_in=True):
    """Gerçek haber fotoğrafını bulanık arka plan + çerçeveli HD ön plan + dinamik zoom ile videoya dönüştürür."""
    raw_img = out_clip + "_raw.jpg"
    try:
        r = requests.get(img_url, headers=BROWSER_HEADERS, timeout=10)
        if r.status_code != 200 or len(r.content) < 5000:
            return False
        with open(raw_img, "wb") as f:
            f.write(r.content)

        frames = int(duration * 30)
        zoom_expr = f"1+0.14*(on/{frames})" if zoom_in else f"1.14-0.14*(on/{frames})"

        cmd = [
            "ffmpeg", "-y", "-loop", "1", "-i", raw_img,
            "-t", f"{duration:.2f}",
            "-filter_complex",
            f"[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=28:6,eq=brightness=-0.22[bg];"
            f"[0:v]scale=1400:-2,zoompan=z='{zoom_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=980x660:fps=30,pad=iw+12:ih+12:6:6:white@0.9[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2-150",
            "-r", "30", "-an", "-c:v", "libx264", "-preset", "fast", out_clip
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return os.path.exists(out_clip) and os.path.getsize(out_clip) > 10000
    except Exception:
        return False

def build_visual_timeline(article_item, image_queries, total_dur, prefix="en"):
    candidate_urls = []

    # 1. RSS içindeki orijinal görsel
    if article_item.get("image"):
        candidate_urls.append(article_item["image"])

    # 2. Haberin kendi web sayfasındaki gerçek görseller
    for u in scrape_article_images(article_item.get("link", "")):
        if u not in candidate_urls:
            candidate_urls.append(u)

    # 3. Bing Görsel Arama ile konuya özel gerçek haber fotoğrafları
    for u in search_bing_news_images(image_queries, limit=6):
        if u not in candidate_urls:
            candidate_urls.append(u)

    # 4. Yedek: Konuyla ilgili YouTube HD kapak görselleri
    if len(candidate_urls) < 4 and image_queries:
        for u in search_youtube_thumbnails(image_queries[0], limit=3):
            if u not in candidate_urls:
                candidate_urls.append(u)

    print(f"[{prefix.upper()}] Toplam {len(candidate_urls)} gercek haber gorseli bulundu.")

    valid_clips = []
    seg_dur = 3.8
    for idx, url in enumerate(candidate_urls):
        if len(valid_clips) >= 6:
            break
        out_c = f"{prefix}_real_{idx}.mp4"
        if make_animated_photo_clip(url, out_c, duration=seg_dur, zoom_in=(idx % 2 == 0)):
            valid_clips.append(out_c)
            print(f"[{prefix.upper()}] Gercek gorsel klipi hazirlandi ({len(valid_clips)})")

    if not valid_clips:
        return []

    final_seq = []
    acc = 0.0
    i = 0
    while acc < total_dur + 1.0:
        final_seq.append(valid_clips[i % len(valid_clips)])
        acc += seg_dur
        i += 1
    return final_seq

def build_video(seq_clips, audio_path, ass_path, output_path, total_dur, prefix="en"):
    concat_file = f"{prefix}_concat.txt"
    with open(concat_file, "w") as f:
        for nc in seq_clips:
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
# 6. YOUTUBE YÜKLEME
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

    if not decision.get("publish"):
        print(f"[{lang}] Su an bomba gibi bir haber yok, sikici haber atilmadi.")
        return

    selected_id = decision.get("selected_id", 0)
    matched_item = next((it for it in feed_items if it["id"] == selected_id), feed_items[0] if feed_items else {})

    print(f"[{lang}] SECILEN HABER: {decision.get('title')}")
    prefix = lang.lower()
    audio_file = f"{prefix}_voice.mp3"
    ass_file = f"{prefix}_subs.ass"
    out_video = f"{prefix}_final_short.mp4"

    asyncio.run(generate_voice_and_ass(decision["script"], lang=lang, audio_path=audio_file, ass_path=ass_file))

    probe = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", audio_file
    ]).decode().strip()
    total_dur = float(probe) + 0.4

    image_queries = decision.get("image_queries", [decision.get("topic_id", "breaking news")])
    seq_clips = build_visual_timeline(matched_item, image_queries, total_dur, prefix=prefix)
    if not seq_clips:
        print(f"[{lang}] Gorsel bulunamadi, atlaniyor.")
        return

    build_video(seq_clips, audio_file, ass_file, out_video, total_dur, prefix=prefix)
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
