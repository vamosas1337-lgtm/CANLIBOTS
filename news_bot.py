import os
import re
import io
import json
import time
import random
import asyncio
import xml.etree.ElementTree as ET
import subprocess
import requests
import edge_tts
from PIL import Image
from ddgs import DDGS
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
COOLDOWN_SECONDS = 32400  # 9 saat (Günde maks 2-3 video, spam kilidini önler)

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-3-pro-preview",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash"
]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("history", [])
                data.setdefault("used_images", [])
                data.setdefault("last_post_en", 0)
                data.setdefault("last_post_tr", 0)
                return data
        except Exception:
            pass
    return {"history": [], "used_images": [], "last_post_en": 0, "last_post_tr": 0}

def save_state(state):
    state["history"] = state.get("history", [])[-200:]
    state["used_images"] = state.get("used_images", [])[-600:]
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
# 2. SEÇİLMİŞ TEKNOLOJİ, OYUN & BİLİM RADARI
# ==========================================
def clean_html(text):
    if not text:
        return ""
    return re.sub(r"<[^>]+>", "", text).strip()[:400]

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
        ("The Verge", "https://www.theverge.com/rss/index.xml"),
        ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index"),
        ("IGN", "https://feeds.ign.com/ign/all"),
        ("Tom's Hardware", "https://www.tomshardware.com/feeds/all"),
        ("TechCrunch", "https://techcrunch.com/feed/"),
        ("PC Gamer", "https://www.pcgamer.com/rss/")
    ] if lang == "EN" else [
        ("Webtekno", "https://www.webtekno.com/rss.xml"),
        ("DonanımHaber", "https://www.donanimhaber.com/rss/tum/"),
        ("ShiftDelete", "https://shiftdelete.net/feed"),
        ("Technopat", "https://www.technopat.net/feed/"),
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

    subs = ["hardware", "pcgaming", "Games", "artificial", "space"] if lang == "EN" else ["technology", "pcgaming", "artificial"]
    for sub in subs:
        try:
            url = f"https://www.reddit.com/r/{sub}/hot.json?limit=5"
            r = requests.get(url, headers={"User-Agent": "TechViralHunter/10.0"}, timeout=8)
            if r.status_code == 200:
                for p in r.json().get("data", {}).get("children", []):
                    d = p.get("data", {})
                    if not d.get("stickied") and d.get("score", 0) > 1000:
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
    selected = items[:25]
    for idx, it in enumerate(selected):
        it["id"] = idx
    return selected

# ==========================================
# 3. GEMINI SIKI KALİTE & GÖRSEL PLANLAYICI
# ==========================================
def evaluate_and_write_script(feed_items, history_list, lang="EN"):
    past = "\n".join(history_list[-35:]) if history_list else "None"
    feed_lines = "\n".join([
        f"ID:{it['id']} | [{it['source']}] {it['title']} — Details: {it.get('summary', '')}"
        for it in feed_items
    ])

    if lang == "EN":
        prompt = f"""
You are an elite, ultra-selective YouTube Shorts producer. Your channel ONLY posts mind-blowing tech, AI breakthroughs, major GPU/hardware leaks, huge AAA gaming news, or massive space/science discoveries.

LIVE FEED:
{feed_lines}

ALREADY PUBLISHED (NEVER REPEAT):
{past}

STRICT QUALITY & ANTI-TRASH RULES:
1. INSTANT REJECT (BANNED): Shopping deals, discounts, minor app/OS patches, routine corporate earnings, politics, opinion pieces, boring gadget reviews, or clickbait fluff.
2. Score the single best real story from 1 to 10 on genuine viral shock value ("viral_score"). If even the best item in the feed is below 8, you MUST return "publish": false!
3. Stick 100% to verified facts in the item. Never exaggerate or invent claims.
4. Write a high-retention 32-36 second Shorts script (82-95 words). Hook the viewer in the first 3 seconds with the biggest fact, explain why it matters fast, end with a debate-sparking question.
5. "image_queries": Provide 4 DISTINCT, real-world English search queries (2-4 words each) naming the exact product, game, company, or hardware in the story so DuckDuckGo finds real press photos/screenshots (e.g. ["NVIDIA RTX 5090", "Jensen Huang NVIDIA", "RTX 5090 PCB", "Blackwell GPU chip"]). NEVER use generic stock phrases like "green screen code", "binary stream", or "abstract neural network".
6. Output ONLY valid JSON:
{{
  "publish": true,
  "viral_score": 9,
  "selected_id": 0,
  "topic_id": "short factual summary",
  "title": "Punchy accurate title under 55 chars without colons #shorts #tech #gaming",
  "description": "Engaging 2-sentence description with relevant hashtags.",
  "youtube_tags": ["tag1", "tag2", "tag3", "tag4", "tag5", "tag6", "tech", "gaming", "news", "shorts"],
  "script": "Spoken English narration only.",
  "image_queries": ["exact query 1", "exact query 2", "exact query 3", "exact query 4"]
}}
"""
    else:
        prompt = f"""
Sen çok seçici bir YouTube Shorts yapımcısısın. Kanalın SADECE dev yapay zeka gelişmeleri, yeni ekran kartı/telefon sızıntıları, büyük oyun duyuruları/yasakları veya akıl almaz bilim/uzay keşiflerini paylaşır.

CANLI HABER AKIŞI:
{feed_lines}

DAHA ÖNCE YAYINLANANLAR (ASLA TEKRAR ETME):
{past}

KESİN KALİTE KURALLARI:
1. ANINDA ELE (YASAKLI): İndirim/kampanya haberleri, ufak uygulama güncellemeleri, siyaset, borsa/döviz, sıradan magazin veya sıkıcı şirket açıklamaları.
2. Listedeki en iyi habere viral etki gücüne göre 1'den 10'a kadar puan ver ("viral_score"). En iyi haber bile 8 puanın altındaysa KESİNLİKLE "publish": false döndür!
3. Haberdeki gerçek bilgilere %100 sadık kal, asla bilgi uydurma.
4. 32-36 saniyelik (80-92 kelimelik) akıcı, temposu yüksek Türkçe metin yaz. İlk 3 saniyede doğrudan şaşırtıcı gerçeği söyle, sonunda yorum sordur.
5. "image_queries": DuckDuckGo Görsel Arama'da haberdeki gerçek ürün, oyun, donanım veya şirketin basın fotoğraflarını bulmak için 4 adet net (2-4 kelimelik) İNGİLİZCE arama terimi yaz. Asla "binary code", "green screen" gibi stok kelimeler kullanma.
6. SADECE geçerli JSON döndür:
{{
  "publish": true,
  "viral_score": 9,
  "selected_id": 0,
  "topic_id": "haberin gercek kisa ozeti",
  "title": "İki nokta kullanmadan 55 karakter altı çarpıcı başlık #shorts #teknoloji #oyun",
  "description": "Haberi özetleyen dikkat çekici 2 cümlelik Türkçe açıklama ve hashtagler.",
  "youtube_tags": ["etiket1", "etiket2", "etiket3", "etiket4", "etiket5", "teknoloji", "oyun", "haber", "shorts"],
  "script": "Sadece seslendirilecek Türkçe metin.",
  "image_queries": ["exact english query 1", "exact english query 2", "exact english query 3", "exact english query 4"]
}}
"""

    raw = generate_with_fallback(prompt).strip()
    raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
    data = json.loads(raw)
    if data.get("title"):
        data["title"] = data["title"].replace(":", " -")[:95]
    return data

# ==========================================
# 4. NEURAL SES + KELİME KELİME ALTYAZI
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
    voices = ["en-US-AndrewNeural", "en-US-BrianNeural"] if lang == "EN" else ["tr-TR-AhmetNeural", "tr-TR-EmelNeural"]
    banner_text = "BREAKING TECH & GAMING" if lang == "EN" else "SON DAKİKA"

    word_timings = []
    success = False
    last_err = None

    for attempt in range(4):
        voice_name = voices[attempt % len(voices)]
        try:
            communicate = edge_tts.Communicate(text, voice_name, rate="+6%")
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
                break
        except Exception as e:
            last_err = e
            await asyncio.sleep(2 + attempt * 2)

    if not success:
        raise RuntimeError(f"Ses uretilemedi: {last_err}")

    total_end = (word_timings[-1]["end"] + 0.5) if word_timings else 34.0

    ass_header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,76,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,5,60,60,250,1
Style: Banner,DejaVu Sans,42,&H00FFFFFF,&H00FFFFFF,&H000000CC,&H000000CC,-1,0,0,0,100,100,2,0,3,14,0,8,40,40,180,1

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
# 5. DUCKDUCKGO TEKRARSIZ HD GÖRSEL MOTORU
# ==========================================
def search_ddgs_images(queries, used_images_set, max_needed=10):
    found_urls = []
    seen_domains = set()

    for q in queries:
        if len(found_urls) >= max_needed:
            break
        try:
            with DDGS() as ddgs:
                results = ddgs.images(q, region="us-en", safesearch="moderate", size="Large", max_results=8)
                per_query_count = 0
                for res in results:
                    img_u = res.get("image", "")
                    try:
                        w = int(res.get("width") or 0)
                        h = int(res.get("height") or 0)
                    except (ValueError, TypeError):
                        w, h = 0, 0

                    if not img_u or img_u in used_images_set or img_u in found_urls:
                        continue
                    if any(bad in img_u.lower() for bad in ["logo", "icon", "svg", "gif", "avatar", "placeholder", "gstatic", "ytimg", "shutterstock", "gettyimages", "istockphoto"]):
                        continue
                    if w >= 640 and h >= 360:
                        domain = img_u.split("/")[2] if len(img_u.split("/")) > 2 else img_u
                        if domain in seen_domains and len(found_urls) < max_needed - 2:
                            continue
                        seen_domains.add(domain)
                        found_urls.append(img_u)
                        per_query_count += 1
                        if per_query_count >= 3 or len(found_urls) >= max_needed:
                            break
            time.sleep(1.2)
        except Exception as e:
            print(f"DDGS gorsel arama uyarisi ({q}): {e}")
    return found_urls

def download_and_validate_image(img_url, save_path):
    """Görseli indirir, boyutunu ve sağlamlığını doğrular, temiz JPG kaydeder."""
    try:
        r = requests.get(img_url, headers=BROWSER_HEADERS, timeout=10)
        if r.status_code != 200 or len(r.content) < 15000:
            return False
        im = Image.open(io.BytesIO(r.content))
        im.verify()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        w, h = im.size
        if w < 600 or h < 340:
            return False
        im.save(save_path, format="JPEG", quality=92)
        return True
    except Exception:
        return False

def make_animated_photo_clip(img_url, out_clip, duration=4.2, zoom_in=True):
    raw_img = out_clip + "_clean.jpg"
    if not download_and_validate_image(img_url, raw_img):
        return False
    try:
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
        return os.path.exists(out_clip) and os.path.getsize(out_clip) > 15000
    except Exception:
        return False

def build_visual_timeline(article_item, image_queries, total_dur, state, prefix="en"):
    used_set = set(state.get("used_images", []))
    candidate_urls = []

    art_img = article_item.get("image", "")
    if art_img and art_img not in used_set and "ytimg" not in art_img:
        candidate_urls.append(art_img)

    ddg_urls = search_ddgs_images(image_queries, used_set, max_needed=10)
    for u in ddg_urls:
        if u not in candidate_urls:
            candidate_urls.append(u)

    print(f"[{prefix.upper()}] {len(candidate_urls)} adet tekrarsiz HD gorsel adayi bulundu.")

    valid_clips = []
    seg_dur = 4.2
    needed_clips = max(6, int(total_dur / seg_dur) + 1)

    for idx, url in enumerate(candidate_urls):
        if len(valid_clips) >= needed_clips:
            break
        out_c = f"{prefix}_hd_{idx}.mp4"
        if make_animated_photo_clip(url, out_c, duration=seg_dur, zoom_in=(idx % 2 == 0)):
            valid_clips.append(out_c)
            state["used_images"].append(url)
            print(f"[{prefix.upper()}] Benzersiz HD klip hazirlandi ({len(valid_clips)}/{needed_clips})")

    if len(valid_clips) < 5:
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
            "categoryId": "28"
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

    print(f"\n[{lang}] Secilmis teknoloji ve oyun kaynaklari taraniyor...")
    feed_items = fetch_all_sources(lang=lang)
    decision = evaluate_and_write_script(feed_items, state.get("history", []), lang=lang)

    score = decision.get("viral_score", 0)
    if not decision.get("publish") or score < 8:
        print(f"[{lang}] Kalite filtresini gecen haber yok (Max puan: {score}/10). Dandik haber atilmadi.")
        return

    selected_id = decision.get("selected_id", 0)
    matched_item = next((it for it in feed_items if it["id"] == selected_id), feed_items[0] if feed_items else {})

    print(f"[{lang}] SECILEN HABER ({score}/10): {decision.get('title')}")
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

    image_queries = decision.get("image_queries", [decision.get("topic_id", "technology breakthrough")])
    seq_clips = build_visual_timeline(matched_item, image_queries, total_dur, state, prefix=prefix)
    if not seq_clips:
        print(f"[{lang}] Yeterli tekrarsiz HD gorsel bulunamadi, video iptal edildi.")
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
