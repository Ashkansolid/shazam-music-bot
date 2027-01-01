"""Shared utilities: Jalali dates, HTTP client lifecycle, alerts, and video probing."""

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
from app.config import *

HTTP_CLIENT: aiohttp.ClientSession | None = None

def to_jalali_str(ts: int) -> str:
    d = datetime.fromtimestamp(ts, TZ).replace(tzinfo=None)
    return jdatetime.datetime.fromgregorian(datetime=d).strftime("%Y/%m/%d  %H:%M")

def jalali_to_ts(y, m, d, hh, mm) -> int:
    g = jdatetime.datetime(y, m, d, hh, mm).togregorian()
    return int(g.replace(tzinfo=TZ).timestamp())

async def get_http_client() -> aiohttp.ClientSession:
    global HTTP_CLIENT
    if HTTP_CLIENT is None or HTTP_CLIENT.closed:
        conn = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300, keepalive_timeout=60)
        HTTP_CLIENT = aiohttp.ClientSession(connector=conn, timeout=aiohttp.ClientTimeout(total=90, connect=15))
    return HTTP_CLIENT

async def close_http_client() -> None:
    global HTTP_CLIENT
    if HTTP_CLIENT and not HTTP_CLIENT.closed:
        await HTTP_CLIENT.close()
        HTTP_CLIENT = None
