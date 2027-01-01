"""Platform-specific media, link, callback, and channel handlers."""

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
from app.config import *
from app.db import *
from app.utils import *
from app.services.gate import *
from app.services.media import *

router = Router()

@router.message(F.chat.type == "private", (F.voice | F.audio | F.video | F.video_note | F.document.mime_type.startswith("audio/") | F.document.mime_type.startswith("video/")) & ~F.animation)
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

@router.channel_post((F.voice | F.audio | F.video | F.video_note | F.document.mime_type.startswith("audio/") | F.document.mime_type.startswith("video/")) & ~F.animation)
async def on_channel_media(m: Message, bot: Bot):
    obj = m.voice or m.audio or m.video or m.video_note or m.document
    if not obj:
        return
    if m.document and not ((m.document.mime_type or "").startswith(("audio/", "video/"))):
        return
    if obj.file_size and obj.file_size > MAX_IN:
        return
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
        log.exception("shazam channel media failed")
        try:
            await status.edit_text(f"{E_WARN} شناسایی انجام نشد.")
        except Exception:
            pass
    finally:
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
    ig_url = match.group(0).split("?")[0].rstrip("/")
    ig_key = hashlib.sha256(f"ig:{ig_url}".lower().encode("utf-8")).hexdigest()
    tmp = tempfile.mkdtemp(prefix="shz_ig_")
    try:
        cached_ig = await cache_get(ig_key)
        if cached_ig:
            await bot.send_audio(
                m.chat.id, cached_ig["file_id"],
                title=(cached_ig["title"] or "Track")[:64],
                performer=cached_ig["performer"][:64] if cached_ig["performer"] else None,
                reply_to_message_id=m.message_id,
            )
            try:
                await status.delete()
            except Exception:
                pass
            return
        src = Path(tmp) / "ig.mp4"
        sample = Path(tmp) / "sample.mp3"
        async with SEM:
            await fetch_instagram_video(match.group(0), src)
            await extract_audio_sample(src, sample)
            await recognize_and_send(bot, status, m.chat.id, sample, m.message_id, extra_cache_key=ig_key)
    except Exception:
        log.exception("shazam ig failed")
        try:
            await status.edit_text(f"{E_WARN} شناسایی آهنگ از این لینک انجام نشد.")
        except Exception:
            pass
    finally:
        BUSY.discard(m.from_user.id)
        shutil.rmtree(tmp, ignore_errors=True)
