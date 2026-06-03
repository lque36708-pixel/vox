"""
vox_parser.py — Phân tích và điều phối lệnh
─────────────────────────────────────────────
Nhận một chuỗi lệnh đã được chuẩn hóa (sau fuzzy_parse),
tách cmd / arg, rồi gọi hàm tương ứng trong core.py.

Hàm công khai duy nhất:
  dispatch(line: str, config: dict) -> str | None
    → "exit"  nếu ứng dụng cần thoát
    → None    tiếp tục bình thường
"""

import re
import vox_state as st
from vox_ui import warn
import core


def dispatch(line: str, config: dict) -> "str | None":
    """
    Phân tích `line` và gọi handler trong core.py.
    Trả về "exit" nếu cần thoát, None nếu tiếp tục.
    """
    if not line:
        return None

    parts = line.split(maxsplit=1)
    cmd   = parts[0].lower()
    arg   = parts[1].strip() if len(parts) > 1 else ""

    # ── Exit ────────────────────────────────────────────────
    if cmd in ('exit', 'quit'):
        return core.cmd_exit()

    # ── Màn hình / trợ giúp ─────────────────────────────────
    if cmd in ('cls', 'clear') and not arg:
        core.cmd_cls(config)
        return None

    if cmd in ('help', '?'):
        core.cmd_help()
        return None

    # ── Now playing / Lock screen ────────────────────────────
    if cmd in ('nowplaying', 'np'):
        core.cmd_nowplaying()
        return None

    if cmd in ('ls', 'lockscreen'):
        core.cmd_lockscreen(config)
        return None

    # ── Điều khiển phát nhạc ────────────────────────────────
    if cmd == 'stop':
        core.cmd_stop()
        return None

    if cmd == 'pause':
        core.cmd_pause()
        return None

    if cmd == 'resume':
        core.cmd_resume()
        return None

    if cmd == 'next':
        core.cmd_next(config)
        return None

    if cmd == 'prev':
        core.cmd_prev(config)
        return None

    if cmd == 'seek' and arg:
        core.cmd_seek(arg)
        return None

    # ── Tua nhanh/chậm (+N / -N) ────────────────────────────
    if re.match(r'^[+\-]\d+$', cmd):
        core.cmd_seek_relative(cmd)
        return None

    # ── Âm lượng / loop / shuffle ───────────────────────────
    if cmd == 'vol':
        core.cmd_vol(arg, config)
        return None

    if cmd == 'loop':
        core.cmd_loop(arg)
        return None

    if cmd in ('shuffle', 'sf'):
        core.cmd_shuffle(arg)
        return None

    # ── Tìm kiếm ────────────────────────────────────────────
    if cmd == 'search' and arg:
        core.cmd_search(arg)
        return None

    # ── Hàng chờ ────────────────────────────────────────────
    if cmd == 'queue' and not arg:
        core.cmd_queue_view()
        return None

    # ── Phân trang ───────────────────────────────────────────
    if cmd == 'page' and arg:
        core.cmd_page(arg)
        return None

    # ── Clear (queue / all data) ─────────────────────────────
    if cmd == 'clear' and arg:
        core.cmd_clear(arg)
        return None

    # ── Remove / rm — dispatcher duy nhất ───────────────────
    if cmd in ('remove', 'rm') and arg:
        core.cmd_remove(arg, line)
        return None

    # ── Playlist quản lý ─────────────────────────────────────
    if cmd in ('playlists', 'pls'):
        core.cmd_playlists()
        return None

    if cmd == 'view' and arg:
        core.cmd_view(arg)
        return None

    if cmd == 'mkpl' and arg:
        core.cmd_mkpl(arg)
        return None

    if cmd == 'rename' and arg:
        core.cmd_rename(arg)
        return None

    # ── Add to queue / playlist ─────────────────────────────
    if cmd == 'add' and arg:
        core.cmd_add(line, config)
        return None

    # ── Lịch sử ─────────────────────────────────────────────
    if cmd == 'history':
        core.cmd_history(arg)
        return None

    # ── Play ─────────────────────────────────────────────────
    if cmd == 'play':
        core.cmd_play(arg, config)
        return None

    # ── Swap ─────────────────────────────────────────────────
    if cmd in ('swap', 'sp') and arg:
        core.cmd_swap(arg)
        return None

    # ── Download ─────────────────────────────────────────────
    if cmd == 'dl':
        core.cmd_dl(arg)
        return None

    # ── Recommend ────────────────────────────────────────────
    if cmd in ('recommend', 'rec', 'rcm'):
        core.cmd_recommend(arg)
        return None

    # ── Feed ─────────────────────────────────────────────────
    if cmd == 'feed':
        core.cmd_feed(arg)
        return None

    # ── Set config ───────────────────────────────────────────────
    if cmd == 'set':
        core.cmd_set(arg, config)
        return None

    # ── Timer ─────────────────────────────────────────────────
    if cmd == 'timer':
        core.cmd_timer(arg)
        return None

    # ── Lệnh không nhận ra ──────────────────────────────────
    warn(f"Lệnh không tồn tại: '{cmd}'. Gõ '?' để xem danh sách lệnh.")
    return None