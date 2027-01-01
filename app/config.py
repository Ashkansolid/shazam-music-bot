"""Application configuration, constants, and shared concurrency primitives."""

from __future__ import annotations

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
import urllib.parse
import urllib.request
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
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonDefault,
    MenuButtonWebApp,
    Message,
    ReactionTypeCustomEmoji,
    ReactionTypeEmoji,
    URLInputFile,
    WebAppInfo,
)
from aiohttp import web
from dotenv import load_dotenv
from shazamio import Shazam

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("shazam-bot")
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
BASE = Path(__file__).resolve().parent.parent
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
