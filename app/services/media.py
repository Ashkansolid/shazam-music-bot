"""Media download, GFW API integration, yt-dlp/ffmpeg processing, and recognition."""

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
import subprocess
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
from app.config import *
from app.db import *
from app.utils import *
from app.services.gate import send_ad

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

async def recognize_and_send(bot: Bot, status: Message, chat_id: int, sample_path: Path, reply_to_id: int, extra_cache_key: str | None = None):
    shazam = Shazam()
    track = None
    for attempt in range(3):
        try:
            out = await shazam.recognize(str(sample_path))
            track = out.get("track") if isinstance(out, dict) else None
            if track:
                break
        except Exception:
            if attempt == 2:
                raise
        if attempt < 2:
            await asyncio.sleep(1.5)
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
        if extra_cache_key:
            await cache_set(extra_cache_key, cached["file_id"], title[:64], artist[:64] if artist else None)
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
                if extra_cache_key:
                    await cache_set(extra_cache_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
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
                if extra_cache_key:
                    await cache_set(extra_cache_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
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
                if extra_cache_key:
                    await cache_set(extra_cache_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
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
                if extra_cache_key:
                    await cache_set(extra_cache_key, sent.audio.file_id, title[:64], artist[:64] if artist else None)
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
