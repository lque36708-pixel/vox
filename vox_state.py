"""
vox_state.py — Hằng số, đường dẫn, trạng thái toàn cục, JSON helpers,
               config/playlist/history/feed/library/download
"""
import os
import sys
import json
import threading
import time
import importlib.util as _iutil
import tempfile
from pathlib import Path

# ──────────────────────────────────────────────────────────────
#  Cài thư viện nếu thiếu
# ──────────────────────────────────────────────────────────────
def install_dependencies():
    import subprocess
    deps = ['colorama', 'yt-dlp', 'thefuzz']
    for lib in deps:
        try:
            __import__(lib.replace('-', '_'))
        except ImportError:
            print(f"  Installing {lib}...")
            try:
                subprocess.check_call(
                    [sys.executable, '-m', 'pip', 'install', lib, '-q',
                     '--break-system-packages'],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception:
                os.system(f'pip install {lib} -q')

install_dependencies()

from colorama import init, Fore, Style
from yt_dlp import YoutubeDL
try:
    from thefuzz import process as fuzz_process
    HAS_FUZZ = True
except ImportError:
    HAS_FUZZ = False

init(autoreset=True)

# ──────────────────────────────────────────────────────────────
#  Hằng số & đường dẫn
# ──────────────────────────────────────────────────────────────
VERSION           = "1.0.0"
BASE_DIR_PATH     = Path(__file__).resolve().parent
DATA_DIR_PATH     = BASE_DIR_PATH / "data"
MPV_DIR_PATH      = BASE_DIR_PATH / "mpv-engine"
DOWNLOAD_DIR      = BASE_DIR_PATH / "downloads"
DATA_DIR_PATH.mkdir(parents=True, exist_ok=True)
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

CONFIG_FILE       = str(DATA_DIR_PATH / "ytb_config.json")
PLAYLIST_FILE     = str(DATA_DIR_PATH / "playlists.json")
HISTORY_FILE      = str(DATA_DIR_PATH / "history.json")
SUGGESTION_FILE   = str(DATA_DIR_PATH / "suggestion.json")
LIBRARY_META_FILE = str(DATA_DIR_PATH / "library_meta.json")

FEED_PLAYLIST     = "__feed__"
LIBRARY_SOURCE    = "__library__"
CREATE_NO_WINDOW  = 0x08000000
REC_FILE          = str(DATA_DIR_PATH / "rec_cache.json")

def _default_mpv_socket_path() -> str:
    if os.name == 'nt':
        return r"\\.\pipe\mpv-pipe"
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR')
    base = Path(runtime_dir) if runtime_dir else Path(tempfile.gettempdir())
    return str(base / f"mpv-socket-{os.getpid()}")

MPV_SOCKET = _default_mpv_socket_path()

# ──────────────────────────────────────────────────────────────
#  Trạng thái toàn cục
# ──────────────────────────────────────────────────────────────
import collections

last_viewed_playlist_name    = ""
last_viewed_playlist_content = []
last_playlists_list          = []
music_queue                  = []
last_active_list             = []
last_active_source           = ""   # "playlist" | "search" | "queue" | "feed" | "library" | "rec"
last_active_page             = 0    # trang hiện tại (0-based)
last_active_page_total       = 1    # tổng số trang
_cmd_buffer                  = collections.deque()
_play_history                = []

current_track    = None
current_process  = None
is_paused        = False
loop_mode        = "none"   # none | one | all
shuffle_mode     = False
is_running       = True
prompt_needed    = True
video_enabled    = False
volume_level     = 100

# Windows Job Object (kill children khi cha tắt)
h_job = None
if os.name == 'nt':
    import ctypes
    try:
        kernel32 = ctypes.windll.kernel32
        h_job = kernel32.CreateJobObjectW(None, None)

        class _BLI(ctypes.Structure):
            _fields_ = [("LimitFlags", ctypes.c_uint32), ("Padding", ctypes.c_uint32 * 15)]

        class _ELI(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", _BLI), ("Padding", ctypes.c_uint32 * 20)]

        _info = _ELI()
        _info.BasicLimitInformation.LimitFlags = 0x2000
        kernel32.SetInformationJobObject(h_job, 9, ctypes.pointer(_info), ctypes.sizeof(_info))
    except Exception:
        h_job = None

# ──────────────────────────────────────────────────────────────
#  JSON helpers
# ──────────────────────────────────────────────────────────────
def load_json(filepath, default):
    if not os.path.exists(filepath):
        save_json(filepath, default)
        return default
    with open(filepath, 'r', encoding='utf-8') as f:
        try:
            data = json.load(f)
            if isinstance(default, dict) and isinstance(data, dict):
                for k, v in default.items():
                    if k not in data:
                        data[k] = v
            return data
        except Exception:
            return default

def save_json(filepath, data):
    try:
        Path(filepath).parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

# ──────────────────────────────────────────────────────────────
#  Config & Playlist
# ──────────────────────────────────────────────────────────────
def load_config():
    return load_json(CONFIG_FILE, {
        "player": "mpv", "quality": "720",
        "current_playlist": "Default", "volume": 100,
        "lockscreen_hide_cursor": True,   # False trên mobile/termux
    })

def save_config(config):
    save_json(CONFIG_FILE, config)

def load_playlists():
    return load_json(PLAYLIST_FILE, {"Default": []})

# ──────────────────────────────────────────────────────────────
#  Lịch sử phát
# ──────────────────────────────────────────────────────────────
def add_to_history(track):
    history = load_json(HISTORY_FILE, [])
    entry = {
        "id": track.get("id"),
        "title": track.get("title"),
        "played_at": time.strftime("%Y-%m-%d %H:%M"),
    }
    if not history or history[-1].get("id") != entry["id"]:
        history.append(entry)
    if len(history) > 200:
        history = history[-200:]
    save_json(HISTORY_FILE, history)

def load_history():
    return load_json(HISTORY_FILE, [])

# ──────────────────────────────────────────────────────────────
#  Feed
# ──────────────────────────────────────────────────────────────
def load_feed() -> list:
    data = load_json(SUGGESTION_FILE, {})
    tracks = data.get("tracks", [])
    return [{"id": t["id"], "title": t["title"]} for t in tracks if t.get("id")]

def feed_info() -> str:
    data = load_json(SUGGESTION_FILE, {})
    if not data:
        return "chưa có feed"
    gen = data.get("generated_at", "?")
    cnt = data.get("count", len(data.get("tracks", [])))
    return f"{cnt} bài  •  cập nhật {gen}"

# ──────────────────────────────────────────────────────────────
#  Rec cache (đề xuất theo playlist)
# ──────────────────────────────────────────────────────────────
def load_rec(pl_name: str) -> list:
    """Tải danh sách rec đã lưu cho 1 playlist. Trả [] nếu chưa có."""
    data = load_json(REC_FILE, {})
    entry = data.get(pl_name, {})
    return entry.get("tracks", [])

def save_rec(pl_name: str, tracks: list):
    """Lưu kết quả rec cho 1 playlist vào cache."""
    data = load_json(REC_FILE, {})
    data[pl_name] = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M"),
        "count":        len(tracks),
        "tracks":       tracks,
    }
    save_json(REC_FILE, data)

def rec_info(pl_name: str) -> str:
    """Trả về chuỗi mô tả cache rec của 1 playlist."""
    data  = load_json(REC_FILE, {})
    entry = data.get(pl_name, {})
    if not entry:
        return "chưa có cache"
    return f"{entry.get('count', 0)} bài  •  cập nhật {entry.get('generated_at', '?')}"

def all_rec_names() -> list:
    """Danh sách tên playlist đã có rec cache."""
    return list(load_json(REC_FILE, {}).keys())

# ──────────────────────────────────────────────────────────────
#  Download helpers
# ──────────────────────────────────────────────────────────────
def _dl_path(vid_id: str) -> "Path | None":
    for ext in ('webm', 'opus', 'm4a', 'mp4', 'mp3', 'ogg', 'flac', 'wav'):
        p = DOWNLOAD_DIR / f"{vid_id}.{ext}"
        if p.exists():
            return p
    return None

def is_downloaded(vid_id: str) -> bool:
    return _dl_path(vid_id) is not None

def get_play_url(track: dict) -> str:
    vid_id = track.get('id', '')
    local  = _dl_path(vid_id)
    return str(local) if local else f"https://www.youtube.com/watch?v={vid_id}"

# ──────────────────────────────────────────────────────────────
#  Library metadata
# ──────────────────────────────────────────────────────────────
def _save_library_meta(vid_id: str, title: str):
    meta = load_json(LIBRARY_META_FILE, {})
    meta[vid_id] = title
    save_json(LIBRARY_META_FILE, meta)

def load_library() -> list:
    meta   = load_json(LIBRARY_META_FILE, {})
    tracks = []
    for f in sorted(DOWNLOAD_DIR.iterdir(), key=lambda x: x.name.lower()):
        if not f.is_file():
            continue
        vid_id = f.stem
        if vid_id.startswith('.') or vid_id.startswith('_'):
            continue
        tracks.append({"id": vid_id, "title": meta.get(vid_id, vid_id)})
    return tracks

def library_info() -> str:
    n = sum(1 for f in DOWNLOAD_DIR.iterdir() if f.is_file() and not f.name.startswith('.'))
    return f"{n} bài"

def list_downloaded_ids():
    return {f.stem for f in DOWNLOAD_DIR.iterdir() if f.is_file()}

# ──────────────────────────────────────────────────────────────
#  Download queue (background thread)
# ──────────────────────────────────────────────────────────────
import queue as _queue_mod

_dl_queue   = _queue_mod.Queue()
_dl_pending = []
_dl_lock    = threading.Lock()


def _dl_worker():
    global prompt_needed
    while True:
        item = _dl_queue.get()
        if item is None:
            break

        from vox_ui import truncate, clear_line
        track  = item['track']
        idx    = item['idx']
        total  = item['total']
        vid_id = track.get('id', '')
        title  = truncate(track.get('title', '?'), 45)

        if is_downloaded(vid_id):
            with _dl_lock:
                if vid_id in _dl_pending:
                    _dl_pending.remove(vid_id)
            clear_line()
            print(f"  {Fore.GREEN}↓ Đã có sẵn: {Fore.WHITE}{title}  [{idx}/{total}]")
            prompt_needed = True
            _dl_queue.task_done()
            continue

        url      = f"https://www.youtube.com/watch?v={vid_id}"
        out_tmpl = str(DOWNLOAD_DIR / f"{vid_id}.%(ext)s")
        ydl_opts = {
            'quiet': True, 'no_warnings': True,
            'format': 'bestaudio[acodec=opus]/bestaudio[acodec=mp4a]/bestaudio',
            'outtmpl': out_tmpl,
        }
        ok = False
        try:
            with YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
            ok = is_downloaded(vid_id)
        except Exception:
            ok = False

        with _dl_lock:
            if vid_id in _dl_pending:
                _dl_pending.remove(vid_id)

        clear_line()
        if ok:
            _save_library_meta(vid_id, track.get("title", vid_id))
            print(f"  {Fore.GREEN}✔ Tải xong: {Fore.WHITE}{title}  [{idx}/{total}]")
        else:
            print(f"  {Fore.RED}✖ Thất bại: {Fore.WHITE}{title}  [{idx}/{total}]")
        prompt_needed = True
        _dl_queue.task_done()


def _backfill_library_meta():
    global prompt_needed
    meta    = load_json(LIBRARY_META_FILE, {})
    missing = [f.stem for f in DOWNLOAD_DIR.iterdir()
               if f.is_file() and not f.name.startswith('.') and f.stem not in meta]
    if not missing:
        return
    ydl_opts = {'quiet': True, 'no_warnings': True, 'extract_flat': True}
    for vid_id in missing:
        try:
            with YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid_id}", download=False)
                title = info.get('title') if info else None
            if title:
                _save_library_meta(vid_id, title)
        except Exception:
            pass
    if missing:
        prompt_needed = True


def enqueue_download(tracks, label=""):
    to_dl = []
    with _dl_lock:
        for t in tracks:
            vid_id = t.get('id', '')
            if vid_id and not is_downloaded(vid_id) and vid_id not in _dl_pending:
                _dl_pending.append(vid_id)
                to_dl.append(t)
    total = len(to_dl)
    for i, t in enumerate(to_dl, 1):
        _dl_queue.put({'track': t, 'idx': i, 'total': total})
    return total

def dl_queue_status():
    with _dl_lock:
        pending = len(_dl_pending)
    return pending, _dl_queue.qsize()

# Khởi động worker threads
_dl_worker_thread = threading.Thread(target=_dl_worker, daemon=True)
_dl_worker_thread.start()
threading.Thread(target=_backfill_library_meta, daemon=True).start()

# ──────────────────────────────────────────────────────────────
#  Dynamic loader cho suggest.py
# ──────────────────────────────────────────────────────────────
def _load_suggest():
    p = BASE_DIR_PATH / "suggest.py"
    if not p.exists():
        return None
    spec = _iutil.spec_from_file_location("suggest", str(p))
    mod  = _iutil.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod