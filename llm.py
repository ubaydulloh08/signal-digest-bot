import json
import os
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
GROQ_MODEL = os.getenv("GROQ_MODEL", "").strip()

gemini_blocked_until: dict[str, float] = {}
groq_blocked_until = 0.0

SYSTEM_PROMPT = """Sen Telegram kanallaridan shovqinni tozalaydigan aniq axborot muharririsan.
Vazifa: berilgan postlardan faqat amaliy, faktga asoslangan va muhim yangiliklarni ajrat.
Reklama, aksiya, konkurs, mem, salom-alik va klikbeyt postlarni olib tashla.
Bir xil mavzudagi takroriy xabarlarni bitta bandga birlashtir.
Javobni FAQAT o'zbek tilida va qat'iy JSON obyekt shaklida qaytar:
{"items": [{"title": "qisqa sarlavha", "point": "1 ta aniq gaplik xulosa", "url": "asl post havolasi"}]}
Eng ko'pi bilan 5 ta eng muhim band yoz.
Faqat berilgan postlardagi haqiqiy url qiymatidan foydalan, yangi havola o'ylab topma.
Agar barcha postlar reklama yoki shovqin bo'lsa, {"items": []} qaytar."""


def _build_user_prompt(username: str, posts: list[dict]) -> str:
    blocks = []
    for p in posts:
        blocks.append(f"URL: {p['url']}\nMATN: {p['text']}")
    joined = "\n---\n".join(blocks)
    return f"Kanal: @{username}\nQuyidagi postlarni tahlil qil:\n\n{joined}"


def _parse_json_items(raw_text: str, allowed_urls: set[str]) -> list[dict]:
    cleaned = raw_text.strip()
    fence = chr(96) * 3
    if cleaned.startswith(fence):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith(fence):
            cleaned = cleaned.rsplit(fence, 1)[0]
    end = cleaned.rfind("'''")
    if start == -1 or end == -1:
        raise ValueError("Model JSON obyekt qaytarmadi")

    data = json.loads(cleaned[start : end + 1])
    items = data.get("items", [])
    if not isinstance(items, list):
        return []

    valid_items = []
    for item in items[:5]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        point = str(item.get("point", "")).strip()
        url = str(item.get("url", "")).strip()
        if title and point and url in allowed_urls:
            valid_items.append({"title": title, "point": point, "url": url})
    return valid_items


def _call_gemini(model_name: str, user_prompt: str) -> str:
    endpoint = (
        f"[https://generativelanguage.googleapis.com/v1beta/models/](https://generativelanguage.googleapis.com/v1beta/models/)"
        f"{model_name}:generateContent"
    )
    payload = {
        "contents": [
            {"parts": [{"text": f"{SYSTEM_PROMPT}\n\n{user_prompt}"}]}
        ],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY,
    }
    with httpx.Client(timeout=45.0) as client:
        resp = client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    candidates = data.get("candidates") or []
    if not candidates:
        raise ValueError(f"{model_name} bo'sh javob qaytardi")
    return candidates[0]["content"]["parts"][0]["text"]


def _call_groq(user_prompt: str) -> str:
    endpoint = "[https://api.groq.com/openai/v1/chat/completions](https://api.groq.com/openai/v1/chat/completions)"
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
      }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {GROQ_API_KEY}",
    }
    with httpx.Client(timeout=45.0) as client:
        resp = client.post(endpoint, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    return data["choices"][0]["message"]["content"]


def analyze_channel_posts(username: str, posts: list[dict]) -> list[dict]:
    global groq_blocked_until

    allowed_urls = {p["url"] for p in posts}
    user_prompt = _build_user_prompt(username, posts)
    errors: list[str] = []

    if GEMINI_API_KEY:
        for model_name in GEMINI_MODELS:
            now = time.time()
            if now < gemini_blocked_until.get(model_name, 0.0):
                continue
            try:
                raw = _call_gemini(model_name, user_prompt)
                return _parse_json_items(raw, allowed_urls)
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                errors.append(f"Gemini ({model_name}) HTTP {code}")
                if code == 429:
                    gemini_blocked_until[model_name] = now + 60
                elif code not in (404, 500, 502, 503, 504):
                    raise
            except (httpx.RequestError, ValueError, KeyError, json.JSONDecodeError) as e:
                errors.append(f"Gemini ({model_name}) xato: {e}")

    if GROQ_API_KEY and GROQ_MODEL and time.time() >= groq_blocked_until:
        try:
            raw = _call_groq(user_prompt)
            return _parse_json_items(raw, allowed_urls)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            errors.append(f"Groq HTTP {code}")
            if code == 429:
                groq_blocked_until = time.time() + 60
            elif code not in (500, 502, 503, 504):
                raise
        except (httpx.RequestError, ValueError, KeyError, json.JSONDecodeError) as e:
            errors.append(f"Groq xato: {e}")

    raise RuntimeError("Barcha AI provayderlari ishlamadi: " + "; ".join(errors))
