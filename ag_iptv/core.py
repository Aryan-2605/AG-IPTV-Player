import os
import sys
import threading
import json
import time
import hashlib
import base64
import binascii
import shutil
import subprocess
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests
from PySide6.QtCore import QTimer, QPoint, QAbstractListModel, QModelIndex, QRect, QSettings
from PySide6.QtWidgets import QToolTip

from ag_iptv.runtime import configure_native_paths, mpv_exe_path

configure_native_paths()

import mpv
from PySide6.QtCore import Qt, QSize, Signal, QObject, QEvent
from PySide6.QtGui import QColor, QPalette, QPainter, QFont, QPixmap
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QComboBox,
    QPushButton, QLabel, QFrame, QSizePolicy, QSplitter, QSlider, QListView,
    QStyledItemDelegate, QStyle, QListWidget, QListWidgetItem, QDialog,
    QCheckBox, QMessageBox
)

# -----------------------------------------
# LOGIN DETAILS
# -----------------------------------------
APP_ORG = "AG"
APP_NAME = "AG IPTV"
APP_DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "AGIPTV")
BASE_URL = ""
USERNAME = ""
PASSWORD = ""

# -----------------------------------------
# SAFETY LIMITS
# -----------------------------------------
MAX_VISIBLE_CARDS = 300
MAX_EPG_FETCH = 60
LOG_FILE = os.path.join(APP_DATA_DIR, "iptv_debug.log")
CACHE_MAX_AGE_SECONDS = 24 * 60 * 60
CACHE_DIR = os.path.join(APP_DATA_DIR, "cache")
IMAGE_CACHE_DIR = os.path.join(CACHE_DIR, "images")
THUMBNAIL_CACHE_DIR = os.path.join(CACHE_DIR, "thumbnails")
MPV_EXE = mpv_exe_path()
MAX_IMAGE_FETCH = 24
POSTER_PIXMAPS: Dict[str, QPixmap] = {}

# -----------------------------------------
# MPV TUNING
# -----------------------------------------
MPV_OPTS = {
    "vo": "gpu",
    "hwdec": "auto-safe",
    "profile": "gpu-hq",
    "cache": "yes",
    "cache-secs": 20,
    "demuxer-lavf-o": "reconnect=1,reconnect_streamed=1,reconnect_at_eof=1,reconnect_delay_max=5",
}


def log(msg):
    print(msg)
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def configure_account(base_url: str, username: str, password: str):
    global BASE_URL, USERNAME, PASSWORD, CACHE_DIR, IMAGE_CACHE_DIR, THUMBNAIL_CACHE_DIR, LOG_FILE

    BASE_URL = ensure_slash(base_url.strip()).rstrip("/")
    USERNAME = username.strip()
    PASSWORD = password

    account_key = hashlib.sha1(f"{BASE_URL}|{USERNAME}".encode("utf-8")).hexdigest()[:16]
    CACHE_DIR = os.path.join(APP_DATA_DIR, "cache", account_key)
    IMAGE_CACHE_DIR = os.path.join(CACHE_DIR, "images")
    THUMBNAIL_CACHE_DIR = os.path.join(CACHE_DIR, "thumbnails")
    LOG_FILE = os.path.join(APP_DATA_DIR, "iptv_debug.log")


# ---------- API HELPERS ----------

def ensure_slash(url: str) -> str:
    return url if url.endswith("/") else url + "/"


def api_get(params, timeout=30):
    api_url = urljoin(ensure_slash(BASE_URL), "player_api.php")
    log(f"[API] GET {api_url} params={params}")
    r = requests.get(api_url, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json()


def safe_list_call(action):
    try:
        data = api_get({
            "username": USERNAME,
            "password": PASSWORD,
            "action": action
        })
        if isinstance(data, list):
            log(f"[API] {action}: {len(data)} items")
            return data
        log(f"[API] {action}: unexpected type {type(data)}")
        return []
    except Exception as e:
        log(f"[API ERROR] {action}: {repr(e)}")
        return []


def get_live_streams():
    return safe_list_call("get_live_streams")


def get_live_categories():
    return safe_list_call("get_live_categories")


def get_vod_streams():
    return safe_list_call("get_vod_streams")


def get_vod_categories():
    return safe_list_call("get_vod_categories")


def get_vod_info(vod_id: int):
    return api_get({
        "username": USERNAME,
        "password": PASSWORD,
        "action": "get_vod_info",
        "vod_id": vod_id
    })


def get_series():
    return safe_list_call("get_series")


def get_series_categories():
    return safe_list_call("get_series_categories")


def get_series_info(series_id: int):
    return api_get({
        "username": USERNAME,
        "password": PASSWORD,
        "action": "get_series_info",
        "series_id": series_id
    })


def get_epg_for_stream(stream_id: int, limit: int = 2):
    try:
        data = api_get({
            "username": USERNAME,
            "password": PASSWORD,
            "action": "get_short_epg",
            "stream_id": stream_id,
            "limit": limit
        })
        return data.get("epg_listings") or []
    except Exception as e:
        log(f"[EPG ERROR] stream_id={stream_id}: {repr(e)}")
        return []


def get_account_info():
    try:
        data = api_get({
            "username": USERNAME,
            "password": PASSWORD,
        }, timeout=12)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        log(f"[ACCOUNT ERROR] {repr(e)}")
        return {}


def decode_epg_text(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""

    padded = text + "=" * (-len(text) % 4)
    try:
        decoded = base64.b64decode(padded, validate=True).decode("utf-8", errors="ignore").strip()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return text

    if not decoded:
        return text

    printable = sum(1 for ch in decoded if ch.isprintable() or ch.isspace())
    if printable / max(len(decoded), 1) < 0.85:
        return text

    return decoded


def category_sort_key(entry):
    cid, name = entry
    label = (name or "").lower()

    adult_words = ("xxx", "adult", "18+", "porn", "sex", "onlyfans", "babes")
    uk_priority = (
        "sky sports", "tnt", "bt sport", "premier sports", "viaplay",
        "uk sports", "uk sport", "uk entertainment", "uk movies",
        "uk documentary", "uk kids", "uk news", "uk",
    )

    if any(word in label for word in adult_words):
        return (99, label)

    for idx, word in enumerate(uk_priority):
        if word in label:
            return (idx, label)

    if label.startswith(("uk ", "uk-", "uk:", "gb ", "gb-", "gb:")):
        return (20, label)

    return (50, label)


# ---------- DATA MODEL ----------

@dataclass
class MediaItem:
    uid: str
    name: str
    stream_id: int
    category_id: str
    category_name: str = ""
    media_type: str = "live"  # live, movie, series
    stream_icon: str = ""
    container_extension: str = ""
    now_title: str = ""
    next_title: str = ""
    name_lower: str = ""
    image_path: str = ""
    parent_uid: str = ""
    season_label: str = ""
    episode_label: str = ""

    def __post_init__(self):
        if not self.name_lower:
            self.name_lower = self.name.lower()


@dataclass
class SubtitleTrack:
    name: str
    url: str
    language: str = ""


def cache_path(section: str) -> str:
    return os.path.join(CACHE_DIR, f"{section}.json")


def state_path(name: str) -> str:
    return os.path.join(CACHE_DIR, f"{name}.json")


def load_json_state(name: str, default):
    path = state_path(name)
    if not os.path.exists(path):
        return default

    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log(f"[STATE ERROR] load {name}: {repr(e)}")
        return default


def save_json_state(name: str, payload):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp_path = state_path(name) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp_path, state_path(name))
    except Exception as e:
        log(f"[STATE ERROR] save {name}: {repr(e)}")


def load_items_cache(section: str) -> Optional[List[MediaItem]]:
    path = cache_path(section)
    if not os.path.exists(path):
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)

        saved_at = float(payload.get("saved_at") or 0)
        if time.time() - saved_at > CACHE_MAX_AGE_SECONDS:
            log(f"[CACHE] {section}: stale cache ignored")
            return None

        raw_items = payload.get("items") or []
        items = [MediaItem(**raw) for raw in raw_items]
        log(f"[CACHE] {section}: loaded {len(items)} cached items")
        return items
    except Exception as e:
        log(f"[CACHE ERROR] {section}: {repr(e)}")
        return None


def save_items_cache(section: str, items: List[MediaItem]):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        payload = {
            "saved_at": time.time(),
            "items": [asdict(item) for item in items],
        }
        tmp_path = cache_path(section) + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp_path, cache_path(section))
        log(f"[CACHE] {section}: saved {len(items)} items")
    except Exception as e:
        log(f"[CACHE ERROR] save {section}: {repr(e)}")


def image_cache_path(url: str) -> str:
    parsed = urlparse(url)
    _, ext = os.path.splitext(parsed.path)
    ext = ext.lower() if ext and len(ext) <= 5 else ".jpg"
    name = hashlib.sha1(url.encode("utf-8")).hexdigest() + ext
    return os.path.join(IMAGE_CACHE_DIR, name)


def cached_image_for_url(url: str) -> str:
    if not url:
        return ""
    path = image_cache_path(url)
    return path if os.path.exists(path) else ""


def thumbnail_bucket(seconds: float) -> int:
    return max(0, int(seconds // 5) * 5)


def thumbnail_cache_path(url: str, seconds: float) -> str:
    bucket = thumbnail_bucket(seconds)
    key = hashlib.sha1(f"{url}|{bucket}".encode("utf-8")).hexdigest()
    return os.path.join(THUMBNAIL_CACHE_DIR, f"{key}.jpg")


def generate_video_thumbnail(url: str, seconds: float, out_path: str) -> bool:
    if not os.path.exists(MPV_EXE):
        log(f"[THUMB] mpv.exe not found at {MPV_EXE}")
        return False

    bucket = thumbnail_bucket(seconds)
    tmp_dir = os.path.join(THUMBNAIL_CACHE_DIR, f"tmp_{hashlib.sha1(out_path.encode('utf-8')).hexdigest()[:12]}")

    try:
        os.makedirs(tmp_dir, exist_ok=True)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        cmd = [
            MPV_EXE,
            "--no-config",
            "--really-quiet",
            "--no-audio",
            "--vo=image",
            "--vo-image-format=jpg",
            "--vo-image-jpeg-quality=75",
            f"--vo-image-outdir={tmp_dir}",
            f"--start={bucket}",
            "--frames=1",
            url,
        ]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25, check=False)

        frames = [
            os.path.join(tmp_dir, name)
            for name in os.listdir(tmp_dir)
            if name.lower().endswith((".jpg", ".jpeg", ".png"))
        ]
        if not frames:
            log(f"[THUMB] No frame generated at {bucket}s")
            return False

        shutil.move(frames[0], out_path)
        log(f"[THUMB] Saved {out_path} at {bucket}s")
        return True
    except Exception as e:
        log(f"[THUMB ERROR] {repr(e)}")
        return False
    finally:
        try:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def validate_account(base_url: str, username: str, password: str) -> tuple[bool, str]:
    try:
        api_url = urljoin(ensure_slash(base_url.strip()), "player_api.php")
        r = requests.get(api_url, params={"username": username.strip(), "password": password}, timeout=12)
        r.raise_for_status()
        data = r.json()
        user_info = data.get("user_info") if isinstance(data, dict) else None
        if isinstance(user_info, dict):
            auth = str(user_info.get("auth", "1"))
            if auth == "0":
                return False, "The server rejected these login details."
            return True, "Login OK."
        return False, "The server response did not look like a valid IPTV login."
    except Exception as e:
        return False, f"Login check failed: {e}"


def normalise_subtitle_url(url: str) -> str:
    url = str(url or "").strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    return urljoin(ensure_slash(BASE_URL), url.lstrip("/"))


def subtitle_label(raw, fallback: str) -> str:
    for key in ("name", "title", "label", "language", "lang"):
        value = raw.get(key) if isinstance(raw, dict) else ""
        if value:
            return str(value)
    return fallback


def extract_subtitle_tracks(payload) -> List[SubtitleTrack]:
    tracks: List[SubtitleTrack] = []
    seen = set()

    def add_track(raw, fallback="Subtitle"):
        url = ""
        lang = ""
        name = fallback

        if isinstance(raw, str):
            url = raw
        elif isinstance(raw, dict):
            for key in ("url", "file", "src", "subtitle", "sub_url", "path"):
                if raw.get(key):
                    url = raw.get(key)
                    break
            lang = str(raw.get("language") or raw.get("lang") or "")
            name = subtitle_label(raw, fallback)

        url = normalise_subtitle_url(url)
        if not url or url in seen:
            return

        lower_url = url.lower()
        if not lower_url.endswith((".srt", ".vtt", ".ass", ".ssa", ".sub")) and "subtitle" not in lower_url:
            return

        seen.add(url)
        tracks.append(SubtitleTrack(name=name, language=lang, url=url))

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                key_lower = str(key).lower()
                if key_lower in ("subtitles", "subtitle", "subs", "subtitles_list"):
                    if isinstance(value, list):
                        for idx, raw in enumerate(value, 1):
                            add_track(raw, f"Subtitle {idx}")
                    else:
                        add_track(value)
                elif key_lower in ("sub_url", "subtitle_url", "subtitle_path"):
                    add_track(value)
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return tracks


def choose_working_stream(item: MediaItem, timeout=5) -> Tuple[Optional[str], List[SubtitleTrack]]:
    base = ensure_slash(BASE_URL)
    subtitles: List[SubtitleTrack] = []

    if item.media_type == "movie":
        try:
            info = get_vod_info(item.stream_id)
            subtitles = extract_subtitle_tracks(info)
        except Exception as e:
            log(f"[VOD INFO ERROR] {item.name}: {repr(e)}")

        exts = []
        if item.container_extension:
            exts.append(item.container_extension.strip().lstrip("."))
        exts += ["mp4", "mkv", "avi", "mov", "ts"]

        candidates = [
            urljoin(base, f"movie/{USERNAME}/{PASSWORD}/{item.stream_id}.{ext}")
            for ext in dict.fromkeys(exts)
        ]

    elif item.media_type == "episode":
        ext = (item.container_extension or "mp4").strip().lstrip(".")
        candidates = [
            urljoin(base, f"series/{USERNAME}/{PASSWORD}/{item.stream_id}.{ext}")
        ]

    elif item.media_type == "series":
        try:
            info = get_series_info(item.stream_id)
            episodes = info.get("episodes", {})

            first_episode = None

            if isinstance(episodes, dict):
                for _, eps in episodes.items():
                    if isinstance(eps, list) and eps:
                        first_episode = eps[0]
                        break
            elif isinstance(episodes, list) and episodes:
                first_episode = episodes[0]

            if not first_episode:
                log(f"[SERIES] No episode found for {item.name}")
                return None, []

            episode_id = first_episode.get("id")
            ext = first_episode.get("container_extension") or "mp4"

            if not episode_id:
                log(f"[SERIES] Episode has no id for {item.name}")
                return None, []

            subtitles = extract_subtitle_tracks(first_episode) or extract_subtitle_tracks(info)

            candidates = [
                urljoin(base, f"series/{USERNAME}/{PASSWORD}/{episode_id}.{ext}")
            ]

        except Exception as e:
            log(f"[SERIES ERROR] {item.name}: {repr(e)}")
            return None, []

    else:
        candidates = [
            urljoin(base, f"live/{USERNAME}/{PASSWORD}/{item.stream_id}.ts"),
            urljoin(base, f"live/{USERNAME}/{PASSWORD}/{item.stream_id}.m3u8"),
        ]

    for url in candidates:
        log(f"[STREAM TEST] {url}")
        try:
            with requests.get(url, stream=True, timeout=timeout) as r:
                log(f"[STREAM TEST] status={r.status_code}")
                if r.status_code in (200, 206):
                    return url, subtitles
        except Exception as e:
            log(f"[STREAM TEST ERROR] {repr(e)}")

    return None, subtitles


def choose_working_stream_url(item: MediaItem, timeout=5) -> Optional[str]:
    url, _ = choose_working_stream(item, timeout=timeout)
    return url


def choose_episode_stream(episode: MediaItem, raw_episode=None, timeout=5) -> Tuple[Optional[str], List[SubtitleTrack]]:
    subtitles = extract_subtitle_tracks(raw_episode or {})
    url, detected_subtitles = choose_working_stream(episode, timeout=timeout)
    return url, subtitles or detected_subtitles



# ---------- SIGNALS ----------

class LoaderSignals(QObject):
    data_loaded = Signal(str, list, bool)
    epg_loaded = Signal(str, str, str)
    image_loaded = Signal(str, str)
    thumbnail_loaded = Signal(str, str)
    status = Signal(str)


signals = LoaderSignals()


