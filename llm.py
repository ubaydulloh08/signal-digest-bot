import json
import os
import re
import time
import httpx

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODELS = [
    m.strip()
    for m in os.getenv(
        "GEMINI_MODELS",
        "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite",
    ).split(",")
    if m.strip()
]

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODELS = [
    m.strip()
    for m in os.getenv(
        "GROQ_MODELS",
        "llama-3.3-70b-versatile,llama-3.1-8b-instant",
    ).split(",")
    if m.strip()
]

RETRY_DELAY_SECONDS = 3
MAX_RETRIES = 2

SYSTEM_PROMPT = """Sen professional "Signal-to-Noise" axborot filtrisan.
Vazifang: berilgan Telegram kanal postlari ichidan shovqinni (reklama, mem, takroriy xabar, salom-alik, emotsional gaplar) chiqarib tashlab, faqat real qiymatga ega bo'lgan eng muhim xabarlarni (signal) ajratib olish.

Qat'iy qoidalar:
1. Faqat faktga asoslangan, muhim yangiliklar, qarorlar, raqamlar, trendlar yoki foydali ma'lumotlarni tanla (eng ko'pi bilan 5 ta).
2. Agar kanalda faqat reklama yoki mayda gaplar bo'lsa, bo'sh ro'yxat [] qaytar.
3. Har bir bandni qisqa, aniq va neytral o'zbek tilida yoz.
4. Havolani (url) aynan berilgan post havolasidan o'zgartirmasdan ko'chir.
5. Javobni FAQAT toza JSON ro'yxat formatida qaytar (boshqa hech qanday matn, izoh yoki markdown qo'shma):
[
  {
    "title": "Qisqa, aniq sarlavha (3-6 so'z)",
    "point": "Asosiy mohiyat va muhim fakt/raqam (1-2 ixcham gap)",
    "url": "post havolasi"
  }
]"""


def _extract_json_array(text: str) -> list[dict]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if match:
        text = match.group(0)
    data = json.loads(text)
    if not isinstance(data, list):
        return []
    cleaned = []
    for item in data:
        if isinstance(item, dict) and item.get("title") and item.get("point"):
            cleaned.append({
                "title": str(item["title"]).strip(),
                "point": str(item["point"]).strip(),
                "url": str(item.get("url", "")).strip(),
            })
    return cleaned


def _build_user_prompt(username: str, posts: list[dict]) -> str:
    formatted_posts = []
    for i, p in enumerate(posts[:30], 1):
        p_text = (p.get("text") or "").strip()
        p_text = re.sub(r"\s+", " ", p_text)
        p_url = p.get("url") or f"https://t.me/{username}"
        if len(p_text) > 700:
            p_text = p_text[:700] + "..."
        if not p_text:
            continue
        formatted_posts.append(f"Post #{i}\nHavola: {p_url}\nMatn: {p_text}")

    joined = "\n\n---\n\n".join(formatted_posts)
    return f"Kanal: @{username}\n\nQuyidagi postlarni tahlil qilib, eng muhim signallarni JSON formatda qaytar:\n\n{joined}"


def _call_gemini(model: str, user_prompt: str) -> list[dict]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    headers = {"Content-Type": "application/json"}
    params = {"key": GEMINI_API_KEY}
    payload = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(url, headers=headers, params=params, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY_SECONDS)
                    continue
                resp.raise_for_status()
                data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            return _extract_json_array(raw_text)
        except Exception as e:
            last_error = e
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY_SECONDS)
    raise last_error


def _call_groq(model: str, user_prompt: str) -> list[dict]:
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
    }

    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < MAX_RETRIES - 1:
                    time.sleep(RETRY_DELAY_SECONDS)
                    continue
                resp.raise_for_status()
                data = resp.json()
            raw_text = data["choices"][0]["message"]["content"]
            return _extract_json_array(raw_text)
        except Exception as e:
            last_error = e
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY_SECONDS)
    raise last_error


def analyze_channel_posts(username: str, posts: list[dict]) -> list[dict]:
    if not posts:
        return []

    user_prompt = _build_user_prompt(username, posts)
    errors = []

    if GEMINI_API_KEY:
        for model in GEMINI_MODELS:
            try:
                return _call_gemini(model, user_prompt)
            except Exception as e:
                errors.append(f"Gemini ({model}) xato: {e}")

    if GROQ_API_KEY:
        for model in GROQ_MODELS:
            try:
                return _call_groq(model, user_prompt)
            except Exception as e:
                errors.append(f"Groq ({model}) xato: {e}")

    raise RuntimeError("Barcha AI provayderlari ishlamadi: " + "; ".join(errors))
