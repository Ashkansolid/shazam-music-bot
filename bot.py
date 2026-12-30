"""
Telegram Shazam music recognition & downloader bot + admin Mini App panel.
Run:  python bot.py
"""
import asyncio
import hashlib
import hmac
import html as html_lib
import json
import logging
import os
import random
import re
import shutil
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

import aiohttp
import aiosqlite
import jdatetime
import psutil
import yt_dlp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import CommandStart
from aiogram.types import (CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, MenuButtonDefault,
                           MenuButtonWebApp, Message, ReactionTypeEmoji,
                           URLInputFile, WebAppInfo)
from aiohttp import web
from dotenv import load_dotenv
from shazamio import Shazam

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shazam-bot")

# ───────────────────────── config ─────────────────────────
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ.get("OWNER_ID", "227032444"))
WEBAPP_URL = os.environ.get("WEBAPP_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", "8086"))
BOT_API_URL = os.environ.get("BOT_API_URL", "").rstrip("/")
GFW_API_BASE = os.environ.get("GFW_API_BASE", "").rstrip("/")
GFW_IG_KEY = os.environ.get("GFW_IG_KEY", "")
GFW_SC_KEY = os.environ.get("GFW_SC_KEY", "")
GFW_SP_KEY = os.environ.get("GFW_SP_KEY", "")
GFW_MUSIC_SEARCH_KEY = os.environ.get("GFW_MUSIC_SEARCH_KEY", "")
MAX_CONCURRENT = max(1, int(os.environ.get("MAX_CONCURRENT", "10")))
CACHE_ENABLED = os.environ.get("CACHE_ENABLED", "1").lower() not in ("0", "false", "no")
REACTION_EMOJI = os.environ.get("REACTION_EMOJI", "⚡")

BASE = Path(__file__).parent
DATA = Path(os.environ.get("DATA_DIR", BASE / "data"))
(DATA / "ads").mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "bot.db"

TZ = ZoneInfo("Asia/Tehran")
MAX_BYTES = (2000 if BOT_API_URL else 50) * 1024 * 1024
MAX_IN = (2000 if BOT_API_URL else 50) * 1024 * 1024
INSTAGRAM_RE = re.compile(r"https?://(?:www\.|m\.)?instagram\.com/\S+", re.I)
MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
          "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]

START_TIME = time.time()
PROC = psutil.Process()
psutil.cpu_percent(None)
SEM = asyncio.Semaphore(MAX_CONCURRENT)
BUSY: set[int] = set()
HTTP_CLIENT: aiohttp.ClientSession | None = None


def pe(emoji_id: str, fallback: str) -> str:
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


E_WAVE = pe("5219773947825889028", "👋")
E_SPARK = pe("5350444080084033572", "✨")
E_MUSIC = pe("4970133401857163956", "🎵")
E_HEAD = pe("4970075771985986281", "🎧")
E_LOAD = pe("5325543345760509967", "⏳")
E_WARN = pe("5215557810359639942", "⚠️")
E_ANN = pe("4967957395331351254", "📢")

WELCOME = (
    f"سلام {E_WAVE}\n"
    f"{E_HEAD} <b>ویس، فایل صوتی، ویدیو یا لینک اینستاگرام</b> را بفرستید تا آهنگش را شناسایی و با کاور و فایل MP3 ارسال کنم."
)

HELP_TEXT = (
    f"{E_SPARK} <b>راهنمای استفاده از ربات</b>\n\n"
    f"{E_MUSIC} <b>شناسایی با صدا:</b>\n"
    "یک ویس (حتی ۵ تا ۱۵ ثانیه)، فایل صوتی یا ویدیو ارسال یا فوروارد کنید.\n\n"
    f"{E_HEAD} <b>شناسایی از اینستاگرام:</b>\n"
    "لینک پست یا ریلز اینستاگرام را بفرستید تا موزیک آن شناسایی و در صورت وجود، نسخه <b>MP3</b> ارسال شود."
)


def welcome_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📖 راهنما", callback_data="help", style="primary"),
    ]])


def help_kb():
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔙 بازگشت", callback_data="back_home", style="primary"),
    ]])


# ───────────────────────── database ─────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined_at INTEGER);
CREATE TABLE IF NOT EXISTS channels(chat_id INTEGER PRIMARY KEY, title TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS ads(id INTEGER PRIMARY KEY AUTOINCREMENT, photo TEXT, caption TEXT,
                               start_ts INTEGER, end_ts INTEGER, hours REAL);
CREATE TABLE IF NOT EXISTS stats(key TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS media_cache(
    cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, file_id TEXT NOT NULL,
    title TEXT, performer TEXT, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY, added_at INTEGER NOT NULL);
"""


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")
        await db.execute("PRAGMA busy_timeout=5000;")
        await db.executescript(SCHEMA)
        await db.commit()


async def db_exec(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout=5000;")
        cur = await db.execute(sql, args)
        await db.commit()
        return cur.lastrowid


async def db_all(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout=5000;")
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]


async def bump(key):
    await db_exec("INSERT INTO stats(key,value) VALUES(?,1) ON CONFLICT(key) DO UPDATE SET value=value+1", (key,))


async def get_stat(key):
    r = await db_all("SELECT value FROM stats WHERE key=?", (key,))
    return r[0]["value"] if r else 0


async def is_admin(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    return bool(await db_all("SELECT 1 FROM admins WHERE user_id=?", (user_id,)))


async def touch_user(u):
    if not u:
        return
    await db_exec(
        "INSERT OR IGNORE INTO users(id,name,username,joined_at) VALUES(?,?,?,?)",
        (u.id, u.full_name, u.username, int(time.time())),
    )


async def cache_get(key: str):
    if not CACHE_ENABLED:
        return None
    rows = await db_all("SELECT kind, file_id, title, performer FROM media_cache WHERE cache_key=?", (key,))
    return rows[0] if rows else None


async def cache_set(key: str, file_id: str, title: str, performer: str | None = None):
    if not CACHE_ENABLED or not file_id:
        return
    await db_exec(
        "INSERT OR REPLACE INTO media_cache(cache_key,kind,file_id,title,performer,created_at) VALUES(?,?,?,?,?,?)",
        (key, "audio", file_id, title, performer, int(time.time())),
    )


def to_jalali_str(ts: int) -> str:
    d = datetime.fromtimestamp(ts, TZ).replace(tzinfo=None)
    return jdatetime.datetime.fromgregorian(datetime=d).strftime("%Y/%m/%d  %H:%M")


def jalali_to_ts(y, m, d, hh, mm) -> int:
    g = jdatetime.datetime(y, m, d, hh, mm).togregorian()
    return int(g.replace(tzinfo=TZ).timestamp())


# ───────────────────────── forced join & ads ─────────────────────────
async def not_joined(bot: Bot, user_id: int):
    if await is_admin(user_id):
        return []
    missing = []
    for ch in await db_all("SELECT * FROM channels"):
        try:
            m = await bot.get_chat_member(ch["chat_id"], user_id)
            if m.status in ("left", "kicked") or (m.status == "restricted" and not m.is_member):
                missing.append(ch)
        except Exception as e:
            log.warning("join check failed for %s: %s", ch["chat_id"], e)
    return missing


def join_kb(missing):
    rows = [[InlineKeyboardButton(text=f"📢 {c['title']}", url=c["link"], style="primary")] for c in missing]
    rows.append([InlineKeyboardButton(text="✅ عضو شدم", callback_data="chk", style="success")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def gate(bot: Bot, user_id: int, message: Message) -> bool:
    missing = await not_joined(bot, user_id)
    if missing:
        await message.answer(
            f"{E_ANN} برای استفاده از ربات، ابتدا در کانال‌های زیر عضو شوید و سپس روی «عضو شدم» بزنید:",
            reply_markup=join_kb(missing),
        )
        return False
    return True


async def send_ad(bot: Bot, chat_id: int):
    now = int(time.time())
    ads = await db_all("SELECT * FROM ads WHERE start_ts<=? AND end_ts>?", (now, now))
    if not ads:
        return
    ad = random.choice(ads)
    try:
        await bot.send_photo(chat_id, FSInputFile(ad["photo"]), caption=ad["caption"], parse_mode=None)
    except Exception as e:
        log.warning("ad send failed: %s", e)


# ───────────────────────── HTTP, Shazam & audio ─────────────────────────
async def get_http_client() -> aiohttp.ClientSession:
    global HTTP_CLIENT
    if HTTP_CLIENT is None or HTTP_CLIENT.closed:
        conn = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300, keepalive_timeout=60)
        HTTP_CLIENT = aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=90, connect=15))
    return HTTP_CLIENT


async def extract_audio_sample(src: Path, out_mp3: Path, max_sec: int = 20):
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-i", str(src), "-t", str(max_sec),
        "-vn", "-ac", "1", "-ar", "44100", "-b:a", "128k", str(out_mp3),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    if not out_mp3.exists() or out_mp3.stat().st_size == 0:
        raise RuntimeError("ffmpeg sample extraction failed")


async def fetch_instagram_video(url: str, dest: Path) -> Path:
    if not (GFW_API_BASE and GFW_IG_KEY):
        raise RuntimeError("Instagram API not configured")
    client = await get_http_client()
    if "/share/" in url.lower():
        try:
            async with client.get(url, headers={"User-Agent": "Mozilla/5.0"}, allow_redirects=True) as r:
                url = str(r.url).split("?")[0]
        except Exception:
            pass
    async with client.get(f"{GFW_API_BASE}/instagram", params={"url": url, "api_key": GFW_IG_KEY}) as resp:
        resp.raise_for_status()
        res = await resp.json(content_type=None)
    d = res.get("data") or res
    videos = ((d.get("assets") or {}).get("videos") or []) if isinstance(d, dict) else []
    dl_url = videos[-1]["url"] if videos and isinstance(videos[-1], dict) else (d.get("download_url") or d.get("video_url") or d.get("url"))
    if not dl_url:
        raise RuntimeError("No video URL returned")
    async with client.get(dl_url, headers={"User-Agent": "Mozilla/5.0"}) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            async for chunk in r.content.iter_chunked(256 * 1024):
                f.write(chunk)
    return dest


async def fetch_track_gfw_music_search(query: str) -> dict | None:
    if not (GFW_API_BASE and GFW_MUSIC_SEARCH_KEY):
        return None
    try:
        client = await get_http_client()
        async with client.get(f"{GFW_API_BASE}/music/search", params={"q": query, "api_key": GFW_MUSIC_SEARCH_KEY}) as r:
            if r.status != 200:
                return None
            dr = await r.json(content_type=None)
        tr = dr.get("track") if isinstance(dr.get("track"), dict) else {}
        dl_url = tr.get("download_url")
        if not dl_url:
            return None
        return {
            "url": dl_url,
            "duration": int(tr["duration"]) if tr.get("duration") else None,
        }
    except Exception as e:
        log.warning("GFw music search failed: %s", e)
        return None


async def fetch_track_gfw_sp(spotify_url: str) -> dict | None:
    if not (GFW_API_BASE and GFW_SP_KEY and spotify_url):
        return None
    try:
        client = await get_http_client()
        async with client.get(f"{GFW_API_BASE}/v1/spotify/download", params={"url": spotify_url, "api_key": GFW_SP_KEY}) as r:
            if r.status != 200:
                return None
            dr = await r.json(content_type=None)
        d = dr.get("data") or {}
        dl_url = d.get("download_url") or d.get("stream_url")
        if not dl_url:
            return None
        return {"url": dl_url, "duration": int(d["duration"]) if d.get("duration") else None}
    except Exception as e:
        log.warning("GFw Spotify download failed: %s", e)
        return None


def extract_spotify_url(track: dict) -> str | None:
    for prov in (track.get("hub") or {}).get("providers") or []:
        if (prov.get("type") or "").upper() == "SPOTIFY":
            for act in prov.get("actions") or []:
                uri = act.get("uri") or ""
                if uri.startswith("spotify:track:"):
                    tid = uri.split("spotify:track:", 1)[1].split("?")[0]
                    return f"https://open.spotify.com/track/{tid}"
                if "open.spotify.com/track/" in uri:
                    return uri
    return None


async def fetch_track_gfw_sc(query: str) -> dict | None:
    if not (GFW_API_BASE and GFW_SC_KEY):
        return None
    try:
        client = await get_http_client()
        async with client.get(f"{GFW_API_BASE}/v1/soundcloud/search", params={"q": query, "limit": 1, "api_key": GFW_SC_KEY}) as r:
            if r.status != 200:
                return None
            sr = await r.json(content_type=None)
        items = sr.get("data") if isinstance(sr.get("data"), list) else (sr.get("data") or {}).get("results") or (sr.get("data") or {}).get("tracks") or []
        if not items or not isinstance(items[0], dict):
            return None
        track_url = items[0].get("soundcloud_url") or items[0].get("url")
        if not track_url:
            return None
        async with client.get(f"{GFW_API_BASE}/v1/soundcloud/download", params={"url": track_url, "api_key": GFW_SC_KEY}) as r2:
            if r2.status != 200:
                return None
            dr = await r2.json(content_type=None)
        d = dr.get("data") or {}
        dl_url = d.get("download_url") or d.get("stream_url")
        if not dl_url:
            return None
        return {"url": dl_url, "duration": int(d["duration"]) if d.get("duration") else None}
    except Exception as e:
        log.warning("GFw SC search/download failed: %s", e)
        return None


def download_track_sc(query: str, out_dir: str) -> Path | None:
    opts = {
        "outtmpl": f"{out_dir}/%(id)s.%(ext)s",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 25,
        "max_filesize": MAX_BYTES,
        "format": "bestaudio[ext=mp3]/bestaudio[ext=m4a]/bestaudio/best",
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(f"scsearch1:{query}", download=True)
        files = [p for p in Path(out_dir).iterdir() if p.is_file()]
        return max(files, key=lambda p: p.stat().st_size) if files else None
    except Exception as e:
        log.warning("SoundCloud track fetch failed: %s", e)
        return None


async def recognize_and_send(bot: Bot, status: Message, chat_id: int, sample_path: Path, reply_to_id: int):
    shazam = Shazam()
    out = await shazam.recognize(str(sample_path))
    track = out.get("track") if isinstance(out, dict) else None
    if not track:
        try:
            await status.edit_text(f"{E_WARN} آهنگی در این فایل شناسایی نشد.")
        except Exception:
            pass
        return

    title = (track.get("title") or "Unknown").strip()
    artist = (track.get("subtitle") or "").strip()
    cover = (track.get("images") or {}).get("coverarthq") or (track.get("images") or {}).get("coverart")
    shazam_url = track.get("url")
    album = None
    year = None
    for sec in track.get("sections") or []:
        if sec.get("type") == "SONG":
            for meta in sec.get("metadata") or []:
                if meta.get("title") == "Album":
                    album = meta.get("text")
                elif meta.get("title") == "Released":
                    year = meta.get("text")

    lines = [f"🎵 <b>{html_lib.escape(title)}</b>"]
    if artist:
        lines.append(f"🎤 <b>هنرمند:</b> {html_lib.escape(artist)}")
    if album:
        lines.append(f"💿 <b>آلبوم:</b> {html_lib.escape(album)}")
    if year:
        lines.append(f"📅 <b>سال:</b> {html_lib.escape(year)}")
    kb = None

    query = f"{artist} - {title}" if artist else title
    ms_task = asyncio.create_task(fetch_track_gfw_music_search(query))

    if cover:
        try:
            await bot.send_photo(
                chat_id, URLInputFile(cover, filename="cover.jpg"),
                caption="\n".join(lines), reply_markup=kb, reply_to_message_id=reply_to_id,
            )
        except Exception:
            await bot.send_message(chat_id, "\n".join(lines), reply_markup=kb, reply_to_message_id=reply_to_id)
    else:
        await bot.send_message(chat_id, "\n".join(lines), reply_markup=kb, reply_to_message_id=reply_to_id)

    track_key = hashlib.sha256(f"shazam:{artist}:{title}".lower().encode("utf-8")).hexdigest()
    cached = await cache_get(track_key)
    if cached:
        ms_task.cancel()
        try:
            await bot.send_audio(
                chat_id, cached["file_id"],
                title=title[:64], performer=artist[:64] if artist else None,
                reply_to_message_id=reply_to_id,
            )
            await status.delete()
            await bump("downloads")
            await send_ad(bot, chat_id)
            return
        except Exception:
            ms_task = asyncio.create_task(fetch_track_gfw_music_search(query))

    try:
        await status.delete()
    except Exception:
        pass
    status = await bot.send_message(chat_id, f"{E_LOAD} در حال دریافت فایل MP3...", reply_to_message_id=reply_to_id)

    sent_audio = False
    safe_name = re.sub(r'[\x00-\x1f\\/:*?"<>|\r\n]+', "_", title).strip(" ._")[:48] or "track"

    # 1) Prefer Music Search API (already running in parallel!)
    ms_meta = await ms_task
    if ms_meta:
        try:
            await status.edit_text("📤 در حال ارسال فایل MP3...")
        except Exception:
            pass
        try:
            sent = await bot.send_audio(
                chat_id,
                URLInputFile(ms_meta["url"], filename=f"{safe_name}.mp3"),
                title=title[:64],
                performer=artist[:64] if artist else None,
                duration=ms_meta["duration"],
                reply_to_message_id=reply_to_id,
            )
            if sent.audio:
                await cache_set(track_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
            sent_audio = True
        except Exception as e:
            log.warning("Shazam Music Search URLInputFile failed: %s", e)

    # 2) Spotify API if Shazam returned a Spotify track link
    sp_url = extract_spotify_url(track) if not sent_audio else None
    sp_meta = await fetch_track_gfw_sp(sp_url) if sp_url else None
    if sp_meta:
        try:
            await status.edit_text("📤 در حال ارسال فایل MP3...")
        except Exception:
            pass
        try:
            sent = await bot.send_audio(
                chat_id,
                URLInputFile(sp_meta["url"], filename=f"{safe_name}.mp3"),
                title=title[:64],
                performer=artist[:64] if artist else None,
                duration=sp_meta["duration"],
                reply_to_message_id=reply_to_id,
            )
            if sent.audio:
                await cache_set(track_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
            sent_audio = True
        except Exception as e:
            log.warning("Shazam Spotify URLInputFile failed: %s", e)

    # 2) Fallback to SoundCloud API
    if not sent_audio:
        sc_meta = await fetch_track_gfw_sc(query)
        if sc_meta:
            try:
                await status.edit_text("📤 در حال ارسال فایل MP3...")
            except Exception:
                pass
            try:
                sent = await bot.send_audio(
                    chat_id,
                    URLInputFile(sc_meta["url"], filename=f"{safe_name}.mp3"),
                    title=title[:64],
                    performer=artist[:64] if artist else None,
                    duration=sc_meta["duration"],
                    reply_to_message_id=reply_to_id,
                )
                if sent.audio:
                    await cache_set(track_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
                sent_audio = True
            except Exception as e:
                log.warning("Shazam SC URLInputFile failed: %s", e)

    if not sent_audio:
        tmp_sc = tempfile.mkdtemp(prefix="sc_")
        try:
            mp3_path = await asyncio.get_running_loop().run_in_executor(None, download_track_sc, query, tmp_sc)
            if mp3_path and mp3_path.stat().st_size <= MAX_BYTES:
                try:
                    await status.edit_text("📤 در حال ارسال فایل MP3...")
                except Exception:
                    pass
                sent = await bot.send_audio(
                    chat_id, FSInputFile(mp3_path, filename=f"{safe_name}.mp3"),
                    title=title[:64], performer=artist[:64] if artist else None,
                    reply_to_message_id=reply_to_id,
                )
                if sent.audio:
                    await cache_set(track_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
                sent_audio = True
        finally:
            shutil.rmtree(tmp_sc, ignore_errors=True)

    try:
        if sent_audio:
            await status.delete()
        else:
            await status.edit_text(f"{E_WARN} فایل MP3 این آهنگ پیدا نشد.")
    except Exception:
        pass
    await bump("downloads")
    await send_ad(bot, chat_id)


# ───────────────────────── bot handlers ─────────────────────────
router = Router()


async def set_owner_menu(bot: Bot, chat_id: int = OWNER_ID):
    if not WEBAPP_URL:
        return
    try:
        await bot.set_chat_menu_button(
            chat_id=chat_id,
            menu_button=MenuButtonWebApp(text="⚙️ پنل", web_app=WebAppInfo(url=WEBAPP_URL)),
        )
    except Exception as e:
        log.warning("set menu button failed: %s", e)


@router.message(CommandStart())
async def on_start(m: Message, bot: Bot):
    await touch_user(m.from_user)
    if await is_admin(m.from_user.id):
        await set_owner_menu(bot, m.from_user.id)
    if not await gate(bot, m.from_user.id, m):
        return
    await m.answer(WELCOME, reply_markup=welcome_kb())


@router.callback_query(F.data == "help")
async def on_help(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_text(HELP_TEXT, reply_markup=help_kb())


@router.callback_query(F.data == "back_home")
async def on_back_home(cb: CallbackQuery):
    await cb.answer()
    await cb.message.edit_text(WELCOME, reply_markup=welcome_kb())


@router.callback_query(F.data == "chk")
async def on_check(cb: CallbackQuery, bot: Bot):
    if await not_joined(bot, cb.from_user.id):
        await cb.answer("هنوز در همه کانال‌ها عضو نشده‌اید ❗", show_alert=True)
        return
    await cb.answer("✅ عضویت تایید شد")
    await cb.message.edit_text(WELCOME, reply_markup=welcome_kb())


@router.message(F.voice | F.audio | F.video | F.video_note | F.document)
async def on_media(m: Message, bot: Bot):
    obj = m.voice or m.audio or m.video or m.video_note or m.document
    if m.document and not ((m.document.mime_type or "").startswith(("audio/", "video/"))):
        return
    await touch_user(m.from_user)
    if not await gate(bot, m.from_user.id, m):
        return
    if obj.file_size and obj.file_size > MAX_IN:
        await m.reply(f"{E_WARN} حداکثر حجم فایل مجاز ۵۰ مگابایت است.")
        return
    if m.from_user.id in BUSY:
        await m.reply("یک درخواست در حال انجام دارید.")
        return
    try:
        await m.react([ReactionTypeEmoji(emoji=REACTION_EMOJI)])
    except Exception:
        pass
    BUSY.add(m.from_user.id)
    status = await m.reply(f"{E_LOAD} در حال شناسایی آهنگ...")
    tmp = tempfile.mkdtemp(prefix="shz_")
    try:
        src = Path(tmp) / "input.bin"
        sample = Path(tmp) / "sample.mp3"
        await bot.download(obj, destination=src)
        async with SEM:
            await extract_audio_sample(src, sample)
            await recognize_and_send(bot, status, m.chat.id, sample, m.message_id)
    except Exception:
        log.exception("shazam media failed")
        try:
            await status.edit_text(f"{E_WARN} شناسایی انجام نشد.")
        except Exception:
            pass
    finally:
        BUSY.discard(m.from_user.id)
        shutil.rmtree(tmp, ignore_errors=True)


@router.message(F.text & ~F.text.startswith("/"))
async def on_link(m: Message, bot: Bot):
    match = INSTAGRAM_RE.search(m.text)
    if not match:
        if m.chat.type == "private":
            await touch_user(m.from_user)
            await m.reply("ویس، فایل صوتی، ویدیو یا لینک اینستاگرام بفرستید.")
        return
    await touch_user(m.from_user)
    try:
        await m.react([ReactionTypeEmoji(emoji=REACTION_EMOJI)])
    except Exception:
        pass
    if not await gate(bot, m.from_user.id, m):
        return
    if m.from_user.id in BUSY:
        await m.reply("یک درخواست در حال انجام دارید.")
        return
    BUSY.add(m.from_user.id)
    status = await m.reply(f"{E_LOAD} در حال شناسایی آهنگ از لینک...")
    tmp = tempfile.mkdtemp(prefix="shz_ig_")
    try:
        src = Path(tmp) / "ig.mp4"
        sample = Path(tmp) / "sample.mp3"
        async with SEM:
            await fetch_instagram_video(match.group(0), src)
            await extract_audio_sample(src, sample)
            await recognize_and_send(bot, status, m.chat.id, sample, m.message_id)
    except Exception:
        log.exception("shazam ig failed")
        try:
            await status.edit_text(f"{E_WARN} شناسایی آهنگ از این لینک انجام نشد.")
        except Exception:
            pass
    finally:
        BUSY.discard(m.from_user.id)
        shutil.rmtree(tmp, ignore_errors=True)


# ───────────────────────── mini app API ─────────────────────────
def verify_init_data(init_data: str):
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got = pairs.pop("hash", None)
        if not got:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, got):
            return None
        if time.time() - int(pairs.get("auth_date", 0)) > 86400:
            return None
        return json.loads(pairs["user"])
    except Exception:
        return None


@web.middleware
async def auth_mw(request: web.Request, handler):
    if request.path.startswith("/api/"):
        user = verify_init_data(request.headers.get("X-Init-Data", ""))
        if not user or not await is_admin(user.get("id")):
            return web.json_response({"error": "forbidden"}, status=403)
        request["uid"] = user["id"]
    return await handler(request)


def jerr(msg, status=400):
    return web.json_response({"error": msg}, status=status)


async def index(request):
    return web.FileResponse(BASE / "webapp" / "index.html", headers={"Cache-Control": "no-store"})


async def api_now(request):
    j = jdatetime.datetime.fromgregorian(datetime=datetime.now(TZ).replace(tzinfo=None))
    return web.json_response({"y": j.year, "m": j.month, "d": j.day, "time": j.strftime("%H:%M"), "months": MONTHS})


async def api_overview(request):
    vm = psutil.virtual_memory()
    disk = shutil.disk_usage(str(DATA))
    users = (await db_all("SELECT COUNT(*) c FROM users"))[0]["c"]
    return web.json_response({
        "ram": {"total": vm.total, "used": vm.total - vm.available, "percent": round(vm.percent, 1)},
        "cpu": psutil.cpu_percent(None),
        "proc_rss": PROC.memory_info().rss,
        "disk": {"total": disk.total, "used": disk.used, "percent": round(disk.used / disk.total * 100, 1)},
        "users": users,
        "downloads": await get_stat("downloads"),
        "uptime": int(time.time() - START_TIME),
    })


async def api_users(request):
    total = (await db_all("SELECT COUNT(*) c FROM users"))[0]["c"]
    rows = await db_all("SELECT id, name, username, joined_at FROM users ORDER BY joined_at DESC LIMIT 100")
    return web.json_response({
        "total": total,
        "items": [{"id": r["id"], "name": r["name"] or "", "username": r["username"] or "", "joined": to_jalali_str(r["joined_at"])} for r in rows],
    })


async def api_ch_list(request):
    return web.json_response(await db_all("SELECT * FROM channels"))


async def api_ch_add(request):
    bot: Bot = request.app["bot"]
    b = await request.json()
    ident = (b.get("chat") or "").strip()
    custom_title = (b.get("title") or "").strip()
    link = (b.get("link") or "").strip()
    if not ident:
        return jerr("آیدی یا لینک کانال را وارد کنید.")
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})/?$", ident)
    if m:
        ident = "@" + m.group(1)
    elif re.fullmatch(r"-?\d+", ident):
        ident = int(ident)
    elif not ident.startswith("@"):
        ident = "@" + ident
    if link and not link.startswith("https://t.me/"):
        return jerr("لینک دعوت باید با https://t.me/ شروع شود.")
    try:
        chat = await bot.get_chat(ident)
    except Exception:
        return jerr("کانال پیدا نشد.")
    try:
        me = await bot.get_chat_member(chat.id, request.app["bot_id"])
    except Exception:
        return jerr("ربات به کانال دسترسی ندارد.")
    if me.status not in ("administrator", "creator"):
        return jerr("ربات باید ادمین کانال باشد.")
    if not link and chat.username:
        link = f"https://t.me/{chat.username}"
    if not link:
        return jerr("لینک دعوت کانال خصوصی را وارد کنید.")
    await db_exec("INSERT OR REPLACE INTO channels(chat_id,title,link) VALUES(?,?,?)", (chat.id, custom_title or chat.title or str(chat.id), link))
    return web.json_response({"ok": True})


async def api_ch_del(request):
    await db_exec("DELETE FROM channels WHERE chat_id=?", (int(request.match_info["cid"]),))
    return web.json_response({"ok": True})


async def api_ads_list(request):
    now = int(time.time())
    return web.json_response([{
        "id": r["id"], "caption": r["caption"], "hours": r["hours"],
        "start": to_jalali_str(r["start_ts"]), "end": to_jalali_str(r["end_ts"]),
        "status": "active" if r["start_ts"] <= now < r["end_ts"] else ("pending" if now < r["start_ts"] else "expired"),
    } for r in await db_all("SELECT * FROM ads ORDER BY start_ts DESC")])


async def api_ads_add(request):
    data = await request.post()
    photo, caption = data.get("photo"), (data.get("caption") or "").strip()
    if not hasattr(photo, "file") or not caption:
        return jerr("عکس و کپشن الزامی است.")
    try:
        y, mo, d = int(data["y"]), int(data["m"]), int(data["d"])
        hh, mm = map(int, str(data["time"]).split(":"))
        hours = float(data["hours"])
        start_ts = jalali_to_ts(y, mo, d, hh, mm)
    except Exception:
        return jerr("تاریخ یا ساعت نامعتبر است.")
    ext = Path(photo.filename or "").suffix.lower() or ".jpg"
    path = DATA / "ads" / f"{uuid.uuid4().hex}{ext}"
    path.write_bytes(photo.file.read())
    await db_exec("INSERT INTO ads(photo,caption,start_ts,end_ts,hours) VALUES(?,?,?,?,?)", (str(path), caption, start_ts, start_ts + int(hours * 3600), hours))
    return web.json_response({"ok": True})


async def api_ads_del(request):
    aid = int(request.match_info["aid"])
    rows = await db_all("SELECT photo FROM ads WHERE id=?", (aid,))
    if rows:
        Path(rows[0]["photo"]).unlink(missing_ok=True)
    await db_exec("DELETE FROM ads WHERE id=?", (aid,))
    return web.json_response({"ok": True})


async def api_ads_photo(request):
    rows = await db_all("SELECT photo FROM ads WHERE id=?", (int(request.match_info["aid"]),))
    if not rows or not Path(rows[0]["photo"]).exists():
        return jerr("not found", 404)
    return web.FileResponse(rows[0]["photo"])


async def api_admins_list(request):
    items = [{"user_id": OWNER_ID, "is_owner": True, "added": "مالک اصلی"}]
    for r in await db_all("SELECT user_id, added_at FROM admins ORDER BY added_at DESC"):
        if r["user_id"] != OWNER_ID:
            items.append({"user_id": r["user_id"], "is_owner": False, "added": to_jalali_str(r["added_at"])})
    return web.json_response(items)


async def api_admins_add(request):
    bot: Bot = request.app["bot"]
    raw = str((await request.json()).get("user_id") or "").strip()
    if not re.fullmatch(r"\d+", raw):
        return jerr("آیدی عددی معتبر وارد کنید.")
    uid = int(raw)
    if uid == OWNER_ID:
        return jerr("مالک اصلی از قبل ادمین است.")
    await db_exec("INSERT OR REPLACE INTO admins(user_id, added_at) VALUES(?,?)", (uid, int(time.time())))
    await set_owner_menu(bot, uid)
    try:
        await bot.send_message(uid, "🛡️ <b>شما به عنوان ادمین ربات اضافه شدید!</b>\nدکمه‌ی «⚙️ پنل» برای شما فعال شد.")
    except Exception:
        pass
    return web.json_response({"ok": True})


async def api_admins_del(request):
    bot: Bot = request.app["bot"]
    uid = int(request.match_info["uid"])
    if uid == OWNER_ID:
        return jerr("امکان حذف مالک اصلی وجود ندارد.")
    await db_exec("DELETE FROM admins WHERE user_id=?", (uid,))
    try:
        await bot.set_chat_menu_button(chat_id=uid, menu_button=MenuButtonDefault())
    except Exception:
        pass
    return web.json_response({"ok": True})


async def run_broadcast(bot: Bot, admin_id: int, text: str, media_path: Path | None, media_kind: str | None):
    rows = await db_all("SELECT id FROM users")
    total, sent, blocked, failed = len(rows), 0, 0, 0
    try:
        for r in rows:
            uid = r["id"]
            try:
                if media_path and media_kind == "photo":
                    await bot.send_photo(uid, FSInputFile(media_path), caption=text or None, parse_mode=None)
                elif media_path and media_kind == "video":
                    await bot.send_video(uid, FSInputFile(media_path), caption=text or None, parse_mode=None, supports_streaming=True)
                else:
                    await bot.send_message(uid, text, parse_mode=None)
                sent += 1
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 0.5)
                try:
                    if media_path and media_kind == "photo":
                        await bot.send_photo(uid, FSInputFile(media_path), caption=text or None, parse_mode=None)
                    elif media_path and media_kind == "video":
                        await bot.send_video(uid, FSInputFile(media_path), caption=text or None, parse_mode=None, supports_streaming=True)
                    else:
                        await bot.send_message(uid, text, parse_mode=None)
                    sent += 1
                except Exception:
                    failed += 1
            except TelegramForbiddenError:
                blocked += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.04)
    finally:
        if media_path:
            shutil.rmtree(media_path.parent, ignore_errors=True)
    try:
        await bot.send_message(
            admin_id,
            f"📣 <b>گزارش پایان پیام همگانی</b>\n\n👥 کل: <b>{total}</b>\n✅ موفق: <b>{sent}</b>\n🚫 بلاک: <b>{blocked}</b>\n⚠️ ناموفق: <b>{failed}</b>",
        )
    except Exception:
        pass


async def api_broadcast(request):
    bot: Bot = request.app["bot"]
    reader = await request.multipart()
    caption, media_path, media_kind, tmp_dir = "", None, None, None
    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "caption":
            caption = (await part.text()).strip()
        elif part.name == "media" and part.filename:
            ctype = (part.headers.get("Content-Type") or "").lower()
            ext = Path(part.filename).suffix.lower()
            media_kind = "video" if (ctype.startswith("video/") or ext in (".mp4", ".mov", ".mkv", ".webm", ".avi")) else "photo"
            tmp_dir = Path(tempfile.mkdtemp(prefix="bc_"))
            media_path = tmp_dir / f"media{ext or ('.mp4' if media_kind == 'video' else '.jpg')}"
            with open(media_path, "wb") as f:
                while chunk := await part.read_chunk(256 * 1024):
                    f.write(chunk)
    if not caption and not media_path:
        return jerr("متن یا فایل را وارد کنید.")
    total = (await db_all("SELECT COUNT(*) c FROM users"))[0]["c"]
    asyncio.create_task(run_broadcast(bot, request["uid"], caption, media_path, media_kind))
    return web.json_response({"ok": True, "total": total})


def build_app(bot) -> web.Application:
    app = web.Application(middlewares=[auth_mw], client_max_size=0)
    app["bot"] = bot
    app["bot_id"] = 0
    r = app.router
    r.add_get("/", index)
    r.add_get("/api/now", api_now)
    r.add_get("/api/overview", api_overview)
    r.add_get("/api/users", api_users)
    r.add_get("/api/admins", api_admins_list)
    r.add_post("/api/admins", api_admins_add)
    r.add_delete("/api/admins/{uid}", api_admins_del)
    r.add_post("/api/broadcast", api_broadcast)
    r.add_get("/api/channels", api_ch_list)
    r.add_post("/api/channels", api_ch_add)
    r.add_delete("/api/channels/{cid}", api_ch_del)
    r.add_get("/api/ads", api_ads_list)
    r.add_post("/api/ads", api_ads_add)
    r.add_delete("/api/ads/{aid}", api_ads_del)
    r.add_get("/api/ads/{aid}/photo", api_ads_photo)
    return app


async def main():
    await init_db()
    skw = {"api": TelegramAPIServer.from_base(BOT_API_URL, is_local=True)} if BOT_API_URL else {}
    session = AiohttpSession(**skw) if skw else None
    bot = Bot(BOT_TOKEN, session=session, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    app = build_app(bot)
    app["bot_id"] = (await bot.get_me()).id
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Shazam Mini App server on :%s", PORT)
    await set_owner_menu(bot)
    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await get_http_client()
        await dp.start_polling(bot)
    finally:
        if HTTP_CLIENT and not HTTP_CLIENT.closed:
            await HTTP_CLIENT.close()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
