import re
from datetime import datetime, timedelta, timezone
import httpx
from bs4 import BeautifulSoup

USERNAME_RE = re.compile(r"^[a-z0-9_]{4,32}$")
HEADERS = {"User-Agent": "Mozilla/5.0"}


def normalize_username(raw: str) -> str | None:
    text = raw.strip().lower()
    prefixes = (
        "https://t.me/s/",
        "http://t.me/s/",
        "https://t.me/",
        "http://t.me/",
        "t.me/s/",
        "t.me/",
        "@",
    )
    for prefix in prefixes:
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.split("?")[0].strip("/").split("/")[0]
    if USERNAME_RE.match(text):
        return text
    return None


def is_public_channel_readable(username: str) -> bool:
    url = f"https://t.me/s/{username}"
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(url, headers=HEADERS)
            if resp.status_code != 200:
                return False
        soup = BeautifulSoup(resp.text, "html.parser")
        return bool(soup.select(".tgme_widget_message"))
    except httpx.RequestError:
        return False


def fetch_channel_posts(
    username: str,
    since_id: int = 0,
    hours_back: int = 24,
    max_posts: int = 18,
) -> list[dict]:
    url = f"https://t.me/s/{username}"
    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        resp = client.get(url, headers=HEADERS)
        resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours_back)
    posts: list[dict] = []

    for msg in soup.select(".tgme_widget_message"):
        data_post = msg.get("data-post")
        if not data_post or "/" not in data_post:
            continue

        try:
            post_id = int(data_post.split("/")[-1])
        except ValueError:
            continue

        if since_id > 0 and post_id <= since_id:
            continue

        if since_id == 0:
            time_el = msg.select_one(".tgme_widget_message_date time")
            dt_raw = time_el.get("datetime") if time_el else None
            if dt_raw:
                post_dt = datetime.fromisoformat(dt_raw.replace("Z", "+00:00"))
                if post_dt < cutoff:
                    continue

        text_el = msg.select_one(".tgme_widget_message_text")
        if not text_el:
            continue

        text = text_el.get_text(" ", strip=True)
        if len(text) < 40:
            continue

        posts.append(
            {
                "id": post_id,
                "text": text[:600],
                "url": f"https://t.me/{data_post}",
            }
        )

    return posts[-max_posts:]
