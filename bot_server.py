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

from llm import analyze_channel_posts
from scraper import fetch_channel_posts, is_public_channel_readable, normalize_username

DATABASE_URL = os.environ["DATABASE_URL"]
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()
TASHKENT_TZ = timezone(timedelta(hours=5))

app = FastAPI()


def get_conn():
    return psycopg2.connect(DATABASE_URL, connect_timeout=15)


async def send_reply(
    chat_id: int,
    text: str,
    html_mode: bool = False,
    reply_markup: dict | None = None,
) -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if html_mode:
        payload["parse_mode"] = "HTML"
    if reply_markup:
        payload["reply_markup"] = reply_markup
    async with httpx.AsyncClient(timeout=30.0) as client:
        await client.post(url, json=payload)


async def answer_callback(callback_query_id: str, text: str = "") -> None:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery"
    payload = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text
    async with httpx.AsyncClient(timeout=15.0) as client:
        await client.post(url, json=payload)


def build_time_keyboard() -> dict:
    keyboard = []
    for row_start in range(0, 24, 4):
        row = []
        for hour in range(row_start, row_start + 4):
            row.append({
                "text": f"{hour:02d}:00",
                "callback_data": f"set_time:{hour}",
            })
        keyboard.append(row)
    return {"inline_keyboard": keyboard}


def ensure_user(chat_id: int) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (chat_id) VALUES (%s) ON CONFLICT DO NOTHING;",
                (chat_id,),
            )
        conn.commit()


def set_awaiting_channel(chat_id: int, state: bool) -> None:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET awaiting_channel = %s WHERE chat_id = %s;",
                (state, chat_id),
            )
        conn.commit()


def is_awaiting_channel(chat_id: int) -> bool:
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT awaiting_channel FROM users WHERE chat_id = %s;",
                (chat_id,),
            )
            row = cur.fetchone()
            return bool(row and row[0])


async def handle_add_channel(chat_id: int, raw_arg: str) -> None:
    username = normalize_username(raw_arg)
    if not username:
        await send_reply(
            chat_id,
            "Kanal havolasi noto'g'ri. Masalan: @kunuzofficial yoki https://t.me/kunuzofficial",
        )
        return

    if not is_public_channel_readable(username):
        await send_reply(
            chat_id,
            f"@{username} kanalini o'qib bo'lmadi. Kanal ochiq ekani va veb-ko'rinishi yoqilganini tekshiring.",
        )
        return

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
            cur.execute(
                "UPDATE users SET awaiting_channel = FALSE WHERE chat_id = %s;",
                (chat_id,),
            )
        conn.commit()
    await send_reply(chat_id, f"Qo'shildi: @{username}")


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

    # Inline tugma (soat) bosilganini qayta ishlash
    callback_query = update.get("callback_query")
    if callback_query:
        cb_id = callback_query.get("id")
        cb_data = callback_query.get("data", "")
        cb_msg = callback_query.get("message") or {}
        cb_chat_id = (cb_msg.get("chat") or {}).get("id")

        if cb_chat_id and cb_data.startswith("set_time:"):
            hour = int(cb_data.split(":")[1])
            ensure_user(cb_chat_id)
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE users SET digest_hour = %s WHERE chat_id = %s;",
                        (hour, cb_chat_id),
                    )
                conn.commit()
            if cb_id:
                await answer_callback(cb_id, f"Vaqt saqlandi: {hour:02d}:00")
            await send_reply(
                cb_chat_id,
                f"Saqlandi! Kunlik tahlil har kuni soat {hour:02d}:00 da (Toshkent vaqti) yuboriladi.",
            )
        return {"ok": True}

    message = update.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()

    if not chat_id or not text:
        return {"ok": True}

    ensure_user(chat_id)

    # Agar foydalanuvchi /add dan keyin oddiy havola yuborgan bo'lsa
    if not text.startswith("/") and is_awaiting_channel(chat_id):
        await handle_add_channel(chat_id, text)
        return {"ok": True}

    parts = text.split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/start", "/help"):
        set_awaiting_channel(chat_id, False)
        await send_reply(
            chat_id,
            "Assalomu alaykum! Men Signal-to-Noise dayjest botiman.\n\n"
            "Buyruqlar:\n"
            "/add — kanal qo'shish\n"
            "/remove @kanal — kanalni olib tashlash\n"
            "/list — kuzatilayotgan kanallar ro'yxati\n"
            "/time — kunlik tahlil soatini tanlash\n"
            "/now — hoziroq tahlil qilish\n"
            "/today — bugungi tayyor dayjestni ko'rish",
        )

    elif cmd == "/add":
        if arg:
            await handle_add_channel(chat_id, arg)
        else:
            set_awaiting_channel(chat_id, True)
            await send_reply(chat_id, "Kanal havolasini kiriting :")

    elif cmd == "/time":
        set_awaiting_channel(chat_id, False)
        if not arg:
            await send_reply(
                chat_id,
                "O'zingizga qulay vaqtni tanlang :",
                reply_markup=build_time_keyboard(),
            )
            return {"ok": True}

        hour_str = arg.split(":")[0].strip()
        if not hour_str.isdigit() or not (0 <= int(hour_str) <= 23):
            await send_reply(
                chat_id,
                "Iltimos, 0 dan 23 gacha bo'lgan soatni kiriting yoki tugmalardan tanlang:",
                reply_markup=build_time_keyboard(),
            )
            return {"ok": True}

        new_hour = int(hour_str)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET digest_hour = %s WHERE chat_id = %s;",
                    (new_hour, chat_id),
                )
            conn.commit()
        await send_reply(
            chat_id,
            f"Saqlandi! Kunlik tahlil har kuni soat {new_hour:02d}:00 da (Toshkent vaqti) yuboriladi.",
        )
    elif cmd == "/now":
        set_awaiting_channel(chat_id, False)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT username FROM subscriptions WHERE chat_id = %s ORDER BY username;",
                    (chat_id,),
                )
                channels = [r[0] for r in cur.fetchall()]

        if not channels:
            await send_reply(chat_id, "Hozircha kanal qo'shilmagan. /add buyrug'i bilan boshlang.")
            return {"ok": True}

        await send_reply(chat_id, "Tahlil boshlandi, iltimos biroz kuting...")

        today = datetime.now(TASHKENT_TZ).date()
        blocks = []
        for username in channels:
            try:
                posts = fetch_channel_posts(username, hours=24)
                if not posts:
                    continue
                items = analyze_channel_posts(username, posts)
                if not items:
                    continue

                with get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO daily_digests (username, digest_date, summary_json)
                            VALUES (%s, %s, %s)
                            ON CONFLICT (username, digest_date)
                            DO UPDATE SET summary_json = EXCLUDED.summary_json;
                            """,
                            (username, today, json.dumps(items, ensure_ascii=False)),
                        )
                    conn.commit()

                lines = [f"<b>@{html.escape(username)}</b>"]
                for item in items:
                    title = html.escape(item["title"])
                    point = html.escape(item["point"])
                    link = html.escape(item["url"], quote=True)
                    lines.append(f"• <b>{title}</b> — {point} <a href=\"{link}\">[manba]</a>")
                blocks.append("\n".join(lines))
            except Exception as e:
                blocks.append(f"<b>@{html.escape(username)}</b>\n• Xatolik: {html.escape(str(e))}")

        if not blocks:
            await send_reply(chat_id, "Oxirgi 24 soat ichida kanallaringizda muhim post topilmadi.")
        else:
            output = f"<b>Tezkor tahlil ({today})</b>\n\n" + "\n\n".join(blocks)
            await send_reply(chat_id, output[:3900], html_mode=True)

    elif cmd == "/remove":
        set_awaiting_channel(chat_id, False)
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
        set_awaiting_channel(chat_id, False)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT username FROM subscriptions WHERE chat_id = %s ORDER BY username;",
                    (chat_id,),
                )
                rows = [r[0] for r in cur.fetchall()]
        if not rows:
            await send_reply(chat_id, "Hozircha kanal qo'shilmagan. /add buyrug'i bilan boshlang.")
            else:
                  body = "\n".join(f"• @{u}" for u in rows)
                  await send_reply(chat_id, f"Kanallaringiz ({len(rows)} ta):\n{body}")
        elif cmd == "/today":
            set_awaiting_channel(chat_id, False)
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
            await send_reply(chat_id, "Bugun uchun tayyor dayjest hali shakllanmagan. /now bilan hozir yaratishingiz mumkin.")
        else:
            output = f"<b>Bugungi dayjest ({today})</b>\n\n" + "\n\n".join(blocks)
            await send_reply(chat_id, output[:3900], html_mode=True)

    return {"ok": True}
