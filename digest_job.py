import html
import json
import os
import time
from datetime import datetime, timedelta, timezone
import httpx
import psycopg2
from dotenv import load_dotenv

load_dotenv()

from llm import analyze_channel_posts
from scraper import fetch_channel_posts

DATABASE_URL = os.environ["DATABASE_URL"]
SELECT chat_id FROM users WHERE digest_hour = %s
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TASHKENT_TZ = timezone(timedelta(hours=5))
MAX_MSG_LEN = 3800


def get_conn():
    return psycopg2.connect(DATABASE_URL, connect_timeout=15)


def send_telegram_html(chat_id: int, text: str) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(url, json=payload)
        if resp.status_code == 403:
            print(f"Foydalanuvchi {chat_id} botni bloklagan.")
            return
        resp.raise_for_status()


def format_channel_block(username: str, items: list[dict]) -> str:
    if not items:
        return ""
    safe_channel = html.escape(username)
    lines = [f"<b>@{safe_channel}</b>"]
    for item in items:
        title = html.escape(item["title"])
        point = html.escape(item["point"])
        link = html.escape(item["url"], quote=True)
        lines.append(f"• <b>{title}</b> — {point} <a href=\"{link}\">[manba]</a>")
    return "\n".join(lines)


def split_messages(header: str, blocks: list[str]) -> list[str]:
    messages = []
    current = header
    for block in blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) <= MAX_MSG_LEN:
            current = candidate
        else:
            messages.append(current)
            current = block
    if current:
        messages.append(current)
    return messages


def main() -> None:
    today = datetime.now(TASHKENT_TZ).date()
    print(f"Dayjest ishga tushdi: {today}")

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT c.username, c.last_post_id
                FROM channels c
                JOIN subscriptions s ON s.username = c.username
                ORDER BY c.username;
                """
            )
            active_channels = cur.fetchall()

    print(f"Faol kanallar soni: {len(active_channels)}")

    for username, last_post_id in active_channels:
        try:
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT 1 FROM daily_digests WHERE digest_date = %s AND username = %s;",
                        (today, username),
                    )
                    if cur.fetchone():
                        print(f"@{username}: keshdan olinadi.")
                        continue

            posts = fetch_channel_posts(username, since_id=last_post_id)
            if not posts:
                print(f"@{username}: yangi post topilmadi.")
                continue

            print(f"@{username}: {len(posts)} ta post tahlil qilinmoqda...")
            items = analyze_channel_posts(username, posts)
            newest_id = max(p["id"] for p in posts)

            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO daily_digests (digest_date, username, summary_json)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (digest_date, username)
                        DO UPDATE SET summary_json = EXCLUDED.summary_json;
                        """,
                        (today, username, json.dumps(items, ensure_ascii=False)),
                    )
                    cur.execute(
                      """
                        UPDATE channels
                        SET last_post_id = %s, updated_at = NOW()
                        WHERE username = %s;
                        """,
                        (newest_id, username),
                    )
                conn.commit()

            # Bepul RPM limitidan oshmaslik uchun pauza
            time.sleep(8)
        except Exception as exc:
            print(f"@{username} xato berdi: {exc}")

    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT chat_id FROM subscriptions;")
            users = [row[0] for row in cur.fetchall()]

            for chat_id in users:
                cur.execute(
                    """
                    SELECT s.username, d.summary_json
                    FROM subscriptions s
                    JOIN daily_digests d
                      ON d.username = s.username AND d.digest_date = %s
                    WHERE s.chat_id = %s
                    ORDER BY s.username;
                    """,
                    (today, chat_id),
                )
                rows = cur.fetchall()
                blocks = []
                for username, raw_json in rows:
                    items = json.loads(raw_json)
                    block = format_channel_block(username, items)
                    if block:
                        blocks.append(block)

                if not blocks:
                    continue

                header = f"<b>Kunlik Signal-to-Noise Dayjest ({today})</b>"
                for msg_text in split_messages(header, blocks):
                    try:
                        send_telegram_html(chat_id, msg_text)
                        time.sleep(0.3)
                    except Exception as exc:
                        print(f"Foydalanuvchi {chat_id} ga yuborishda xato: {exc}")

    print("Dayjest yakunlandi.")


if __name__ == "__main__":
    main()
