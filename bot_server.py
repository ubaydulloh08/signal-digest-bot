import hmac
import html
import json
import os
from datetime import datetime, timedelta, timezone
import httpx
import psycopg2
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request

load_dotenv()

from scraper import is_public_channel_readable, normalize_username

DATABASE_URL = os.environ["DATABASE_URL"]
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
TASHKENT_TZ = timezone(timedelta(hours=5))

app = FastAPI()


def get_conn():
    return psycopg2.connect(DATABASE_URL, connect_timeout=15)


async def send_reply(chat_id: int, text: str, html_mode: bool = False) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if html_mode:
        payload["parse_mode"] = "HTML"
    async with httpx.AsyncClient(timeout=20.0) as client:
        await client.post(url, json=payload)


def ensure_user(chat_id: int) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (chat_id) VALUES (%s) ON CONFLICT DO NOTHING;",
                (chat_id,),
            )
        conn.commit()


@app.get("/")
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict:
    if WEBHOOK_SECRET:
        received = x_telegram_bot_api_secret_token or ""
        if not hmac.compare_digest(received, WEBHOOK_SECRET):
            raise HTTPException(status_code=403, detail="Ruxsat etilmagan so'rov")

    update = await request.json()
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()

    if not chat_id or not text:
        return {"ok": True}

    parts = text.split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/start", "/help"):
        ensure_user(chat_id)
        await send_reply(
            chat_id,
            "Assalomu alaykum! Men Signal-to-Noise dayjest botiman.\n\n"
            "Buyruqlar:\n"
            "/add @kanal — ochiq kanal qo'shish\n"
            "/remove @kanal — kanalni olib tashlash\n"
            "/list — kuzatilayotgan kanallar ro'yxati\n"
            "/today — bugungi tayyor dayjestni ko'rish\n\n"
            "Kunlik tahlil har kuni soat ~20:00 da (Toshkent vaqti) yuboriladi.",
        )

    elif cmd == "/add":
        username = normalize_username(arg)
        if not username:
            await send_reply(chat_id, "Foydalanish: /add @ochiq_kanal_nomi")
            return {"ok": True}

        if not is_public_channel_readable(username):
            await send_reply(
                chat_id,
                f"@{username} kanalini o'qib bo'lmadi. Kanal ochiq ekani va veb-ko'rinishi yoqilganini tekshiring.",
            )
            return {"ok": True}

        ensure_user(chat_id)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO channels (username) VALUES (%s) ON CONFLICT DO NOTHING;",
                    (username,),
                )
                cur.execute(
                    "INSERT INTO subscriptions (chat_id, username) VALUES (%s, %s) ON CONFLICT DO NOTHING;",
                    (chat_id, username),
                )
            conn.commit()
        await send_reply(chat_id, f"Qo'shildi: @{username}")

    elif cmd == "/remove":
        username = normalize_username(arg)
        if not username:
            await send_reply(chat_id, "Foydalanish: /remove @kanal_nomi")
            return {"ok": True}
          with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM subscriptions WHERE chat_id = %s AND username = %s;",
                    (chat_id, username),
                )
                deleted = cur.rowcount
            conn.commit()

        if deleted:
            await send_reply(chat_id, f"Olib tashlandi: @{username}")
        else:
            await send_reply(chat_id, f"Siz @{username} kanaliga obuna bo'lmagansiz.")

    elif cmd == "/list":
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT username FROM subscriptions WHERE chat_id = %s ORDER BY username;",
                    (chat_id,),
                )
                rows = [r[0] for r in cur.fetchall()]
        if not rows:
            await send_reply(chat_id, "Hozircha kanal qo'shilmagan. /add @kanal bilan boshlang.")
        else:
            body = "\n".join(f"• @{u}" for u in rows)
            await send_reply(chat_id, f"Kanallaringiz ({len(rows)} ta):\n{body}")

    elif cmd == "/today":
        today = datetime.now(TASHKENT_TZ).date()
        with get_conn() as conn:
            with conn.cursor() as cur:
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
            if not items:
                continue
            lines = [f"<b>@{html.escape(username)}</b>"]
            for item in items:
                title = html.escape(item["title"])
                point = html.escape(item["point"])
                link = html.escape(item["url"], quote=True)
                lines.append(f"• <b>{title}</b> — {point} <a href=\"{link}\">[manba]</a>")
            blocks.append("\n".join(lines))

        if not blocks:
            await send_reply(chat_id, "Bugun uchun tayyor dayjest hali shakllanmagan.")
        else:
            output = f"<b>Bugungi dayjest ({today})</b>\n\n" + "\n\n".join(blocks)
            await send_reply(chat_id, output[:3900], html_mode=True)

    return {"ok": True}
