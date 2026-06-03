"""
core.py — Trung tâm thực thi lệnh của VOX
──────────────────────────────────────────
Mỗi hàm cmd_* là một handler độc lập, có thể gọi từ bất kỳ đâu:
  - vox_parser.py  (CLI dispatcher)
  - API / script   (tích hợp ngoài)
  - Test           (unit test)

Quy ước trả về:
  "exit"     → yêu cầu thoát ứng dụng
  None/other → tiếp tục bình thường
"""

import os
import re
import threading
import random

import vox_state as st
from vox_state import (
    Fore, Style,
    HISTORY_FILE, PLAYLIST_FILE, SUGGESTION_FILE,
    LIBRARY_META_FILE, FEED_PLAYLIST, LIBRARY_SOURCE,
    load_json, save_json,
    load_config, save_config, load_playlists,
    load_history,
    load_feed, feed_info,
    load_rec, save_rec, rec_info,
    load_library, library_info,
    is_downloaded, _dl_path,
    enqueue_download,
    _load_suggest,
)
from vox_ui import (
    info, warn, error, section, _out,
    truncate, format_time,
    ask_confirm, print_track_list,
    show_header, print_help,
    show_nowplaying, live_nowplaying,
    fuzzy_find_in_playlist, fuzzy_find_playlist_name,
    _fuzzy_score,
)
from vox_player import (
    send_mpv_command, get_mpv_property, set_mpv_volume,
    search_yt, play_engine, stop_music,
    next_track, prev_track, resolve_track,
)


# ══════════════════════════════════════════════════════════════
#  ỨNG DỤNG
# ══════════════════════════════════════════════════════════════

def cmd_exit():
    """Thoát ứng dụng."""
    st.is_running = False
    stop_music()
    info("Tạm biệt! ♫")
    return "exit"


def cmd_cls(config):
    """Làm mới màn hình."""
    show_header(config)


def cmd_help():
    """Hiển thị trợ giúp."""
    print_help()


# ══════════════════════════════════════════════════════════════
#  ĐIỀU KHIỂN PHÁT NHẠC
# ══════════════════════════════════════════════════════════════

def cmd_stop():
    """Dừng phát và xóa hàng chờ."""
    stop_music()
    st.music_queue = []
    info("Đã dừng phát.")


# Timer state
_timer_thread   = None
_timer_cancel   = threading.Event()
_timer_end_time = 0.0   # unix timestamp khi timer kết thúc, 0 = không chạy

def timer_status() -> "str | None":
    """
    Trả về chuỗi mô tả trạng thái timer, hoặc None nếu không chạy.
    Dùng chung cho cmd_timer() và lockscreen.
    """
    import time as _t
    if not (_timer_thread and _timer_thread.is_alive()):
        return None
    left = _timer_end_time - _t.time()
    if left <= 0:
        return None
    mins  = int(left) // 60
    secs  = int(left) % 60
    at    = _t.strftime("%H:%M", _t.localtime(_timer_end_time))
    if mins > 0:
        left_str = f"{mins} phút {secs:02d}s"
    else:
        left_str = f"{secs}s"
    return f"⏱ Timer: còn {left_str}  (tắt lúc {at})"


def cmd_timer(arg):
    """
    Hẹn giờ tắt nhạc.
      timer          → xem trạng thái timer
      timer <phút>   → đặt timer tắt sau N phút (hỗ trợ số thập phân)
      timer off      → hủy timer đang chạy
    """
    global _timer_thread, _timer_cancel, _timer_end_time
    import time as _t

    raw = arg.strip().lower()

    # ── Xem trạng thái ───────────────────────────────────────
    if not raw:
        status = timer_status()
        if status:
            info(status)
        else:
            info("⏱ Không có timer nào đang chạy.")
        return

    # ── Hủy timer ────────────────────────────────────────────
    if raw in ('off', 'cancel', '0'):
        if _timer_thread and _timer_thread.is_alive():
            _timer_cancel.set()
            _timer_end_time = 0.0
            info("⏱ Đã hủy timer.")
        else:
            warn("Không có timer nào đang chạy.")
        return

    # ── Đặt timer mới ────────────────────────────────────────
    try:
        minutes = float(raw)
        if minutes <= 0:
            raise ValueError
    except ValueError:
        warn("Dùng: timer  |  timer <phút>  |  timer off")
        return

    # Hủy timer cũ nếu có
    if _timer_thread and _timer_thread.is_alive():
        _timer_cancel.set()

    _timer_cancel   = threading.Event()
    seconds         = int(minutes * 60)
    _timer_end_time = _t.time() + seconds

    def _run():
        global _timer_end_time
        import time as __t
        end = _timer_end_time
        while not _timer_cancel.is_set():
            left = end - __t.time()
            if left <= 0:
                break
            _timer_cancel.wait(timeout=min(left, 5))

        if not _timer_cancel.is_set():
            _timer_end_time = 0.0
            stop_music()
            st.music_queue = []
            info("⏱ Hết giờ — đã tắt nhạc.")
            st.prompt_needed = True

    _timer_thread = threading.Thread(target=_run, daemon=True)
    _timer_thread.start()

    end_str  = _t.strftime("%H:%M", _t.localtime(_timer_end_time))
    mins_str = f"{int(minutes)} phút" if minutes == int(minutes) else f"{minutes} phút"
    info(f"⏱ Timer: tắt sau {mins_str}  (lúc {end_str})")


def cmd_pause():
    """Tạm dừng phát nhạc."""
    st.is_paused = True
    send_mpv_command({"command": ["set_property", "pause", True]})
    info("⏸ Tạm dừng")


def cmd_resume():
    """Tiếp tục phát nhạc."""
    st.is_paused = False
    send_mpv_command({"command": ["set_property", "pause", False]})
    info("▶ Tiếp tục")


def cmd_next(config):
    """Bài tiếp theo."""
    next_track(config)


def cmd_prev(config):
    """Bài trước đó."""
    prev_track(config)


def cmd_seek(arg):
    """Nhảy đến vị trí cụ thể. arg: 'mm:ss' hoặc giây."""
    if not arg:
        warn("Dùng: seek <mm:ss> hoặc seek <giây>")
        return
    if ':' in arg:
        mm, ss = arg.split(':', 1)
        target_s = int(mm) * 60 + int(ss)
    else:
        target_s = int(arg)
    send_mpv_command({"command": ["seek", target_s, "absolute"]})
    info(f"Đã nhảy đến {format_time(target_s)}")


def cmd_seek_relative(offset_str):
    """Tua nhanh/chậm. offset_str: '+30' hoặc '-10'."""
    send_mpv_command({"command": ["seek", int(offset_str), "relative"]})


def cmd_vol(arg, config):
    """Chỉnh âm lượng (0-130)."""
    if arg.isdigit():
        st.volume_level = max(0, min(130, int(arg)))
        set_mpv_volume(st.volume_level)
        config['volume'] = st.volume_level
        save_config(config)
        info(f"Âm lượng: {st.volume_level}%")
    else:
        warn("Dùng: vol <0-130>")


def cmd_set(arg, config):
    """
    Xem/chỉnh cấu hình.
      set                        → xem toàn bộ config
      set <key> <value>          → đặt giá trị
      set lockscreen_hide_cursor on/off
      set quality 480/720/1080
    """
    VALID = {
        'lockscreen_hide_cursor': ('Ẩn con trỏ trong lockscreen',
                                   lambda v: v.lower() in ('on', '1', 'true', 'yes'),
                                   'on/off'),
        'quality':                ('Chất lượng video',
                                   lambda v: v.strip(),
                                   '480/720/1080/best'),
        'volume':                 ('Âm lượng mặc định',
                                   lambda v: max(0, min(130, int(v))),
                                   '0-130'),
    }
    if not arg.strip():
        section("Cấu Hình Hiện Tại")
        for k, (label, _, hint) in VALID.items():
            val = config.get(k, '?')
            if isinstance(val, bool):
                val = 'on' if val else 'off'
            _out(f"  {Fore.CYAN}{k:<30}{Fore.WHITE}{val}  {Fore.WHITE}({hint})")
        _out()
        return
    parts = arg.strip().split(maxsplit=1)
    if len(parts) < 2:
        warn("Dùng: set <key> <value>  hoặc  set  (xem config)")
        return
    key, val_raw = parts[0].lower(), parts[1].strip()
    if key not in VALID:
        warn(f"Key không hợp lệ: '{key}'. Các key: {', '.join(VALID.keys())}")
        return
    label, converter, hint = VALID[key]
    try:
        val = converter(val_raw)
    except Exception:
        warn(f"Giá trị không hợp lệ. Dùng: {hint}")
        return
    config[key] = val
    save_config(config)
    display = 'on' if val is True else ('off' if val is False else val)
    info(f"{label} → {display}")


def cmd_loop(arg):
    """Đặt chế độ lặp: 0/none, 1/one, 2/all."""
    _lmap = {
        "0": "none", "1": "one", "2": "all",
        "none": "none", "one": "one", "all": "all",
        "off": "none", "on": "all",
    }
    if arg.lower() in _lmap:
        st.loop_mode = _lmap[arg.lower()]
    else:
        warn("Dùng: loop 0 (tắt) | loop 1 (một bài) | loop 2 (tất cả)")
        return
    info(f"Loop: {st.loop_mode.upper()}")


def cmd_shuffle(arg):
    """Bật/tắt shuffle: 1/on hoặc 0/off."""
    if arg in ('1', 'on'):
        st.shuffle_mode = True
    elif arg in ('0', 'off'):
        st.shuffle_mode = False
    else:
        warn("Dùng: sf 1 (bật) | sf 0 (tắt)")
        return
    info(f"Shuffle: {'BẬT' if st.shuffle_mode else 'TẮT'}")


# ══════════════════════════════════════════════════════════════
#  THÔNG TIN & HIỂN THỊ
# ══════════════════════════════════════════════════════════════

def cmd_nowplaying():
    """Hiển thị bài đang phát chi tiết."""
    show_nowplaying()


def cmd_lockscreen(config):
    """Lock screen — now playing với điều khiển phím."""
    live_nowplaying(config)
    show_header(config)
    st.prompt_needed = True


def cmd_history(arg):
    """Xem lịch sử phát. arg: số bài muốn xem (mặc định 10)."""
    n = int(arg) if arg.isdigit() else 10
    history = load_history()
    section(f"Lịch Sử Phát ({n} bài gần nhất)")
    for entry in history[-n:][::-1]:
        _out(f"  {entry.get('played_at','')}  {entry.get('title','?')}")
    _out("")


# ══════════════════════════════════════════════════════════════
#  TÌM KIẾM
# ══════════════════════════════════════════════════════════════

def cmd_search(arg):
    """Tìm kiếm trên YouTube. Cú pháp: search <từ khóa> [-<số kết quả>]"""
    if not arg:
        warn("Dùng: search <từ khóa> [-<số kết quả, mặc định 6>]")
        return

    # Tách flag -N ở cuối: "tên bài -10" -> query="tên bài", limit=10
    import re as _re
    _m = _re.search(r"(?<!\w)-(\d+)\s*$", arg)
    limit = 6
    if _m:
        limit = max(1, min(int(_m.group(1)), 30))
        arg   = arg[:_m.start()].strip()
    if not arg:
        warn("Thiếu từ khóa.")
        return

    st.last_viewed_playlist_content = []
    st.last_viewed_playlist_name = ""
    _out(f"  🔍 Đang tìm: {Fore.YELLOW}{arg}{Fore.WHITE}" + (f"  (top {limit})" if limit != 6 else "") + "  …")
    results = search_yt(arg, limit=limit)
    st.last_active_list   = results
    st.last_active_source = "search"
    print_track_list(results, header=f"Kết Quả: {arg}")


# ══════════════════════════════════════════════════════════════
#  HÀNG CHỜ
# ══════════════════════════════════════════════════════════════

def cmd_page(arg):
    """Chuyển trang danh sách hiện tại. Dùng: page <số>"""
    if not hasattr(st, 'last_active_page'):
        st.last_active_page       = 0
        st.last_active_page_total = 1
    if not st.last_active_list:
        warn("Không có danh sách nào đang hiển thị.")
        return
    try:
        n = int(arg.strip()) - 1   # người dùng đánh số từ 1
    except (ValueError, AttributeError):
        warn("Dùng: page <số trang>  (bắt đầu từ 1)")
        return
    total = getattr(st, 'last_active_page_total', 1)
    if n < 0 or n >= total:
        warn(f"Trang không hợp lệ. Có {total} trang.")
        return
    # Re-render danh sách tại trang mới
    source_labels = {
        "search":   f"Kết Quả Tìm Kiếm",
        "playlist": f"Playlist: {st.last_viewed_playlist_name}",
        "feed":     f"Feed Gợi Ý",
        "library":  f"Thư Viện  •  {library_info()}",
        "history":  "Lịch Sử Phát",
        "queue":    "Hàng Chờ",
        "rec":      "Đề Xuất Theo Playlist",
    }
    header = source_labels.get(st.last_active_source, "")
    print_track_list(st.last_active_list, header=header, page=n)


def cmd_queue_view():
    """Xem hàng chờ hiện tại."""
    import vox_ui as _vui
    if _vui._navigate_cb:
        # GUI mode: chuyển sang queue panel thay vì in text
        _vui._navigate_cb("queue")
        return
    print_track_list(st.music_queue, header="Hàng Chờ")
    st.last_active_list = st.music_queue
    st.last_active_source = "queue"


def cmd_clear(arg):
    """
    Xử lý lệnh clear:
      clear queue [-y]      → xóa hàng chờ
      clear all data [-y]   → xóa toàn bộ dữ liệu
    """
    if re.match(r'^queue(\s+-y)?$', arg.strip(), re.IGNORECASE):
        auto_y = arg.strip().endswith('-y')
        if auto_y or ask_confirm("Xóa sạch hàng chờ?"):
            st.music_queue = []
            info("Đã xóa sạch hàng chờ.")

    elif re.match(r'^all\s+data(\s+-y)?$', arg.strip(), re.IGNORECASE):
        auto_y = arg.strip().endswith('-y')
        data_files = {
            "Lịch sử nghe":  HISTORY_FILE,
            "Feed gợi ý":    SUGGESTION_FILE,
        }
        section("Xóa Toàn Bộ Dữ Liệu")
        for label, path in data_files.items():
            exists = "✔ có" if os.path.exists(path) else "✖ không có"
            _out(f"  • {label:<20} {exists}")
        _out("")
        if auto_y or ask_confirm("Xóa tất cả dữ liệu trên? Không thể hoàn tác"):
            deleted = []
            for label, path in data_files.items():
                if os.path.exists(path):
                    os.remove(path)
                    deleted.append(label)
            st.last_active_list = []
            st.last_active_source = ""
            st.last_viewed_playlist_content.clear()
            st.last_viewed_playlist_name = ""
            info(f"Đã xóa: {', '.join(deleted)}." if deleted else "Không có dữ liệu nào để xóa.")
        else:
            warn("Đã hủy.")
    else:
        warn("Dùng: clear queue | clear all data")


# ══════════════════════════════════════════════════════════════
#  PLAYLIST
# ══════════════════════════════════════════════════════════════

def cmd_playlists():
    """Liệt kê tất cả playlist."""
    pls = load_playlists()
    st.last_playlists_list = list(pls.keys())
    section("Playlist Của Bạn")
    for i, name in enumerate(st.last_playlists_list, 1):
        active = (" ◄ đang phát"
                  if name == st.last_viewed_playlist_name else "")
        _out(f"  {i:02d}. {name}  "
              f"({len(pls[name])} bài){active}")
    _out("")


def cmd_view(arg):
    """Xem nội dung playlist hoặc library."""
    if arg.lower() in ('library', 'lib'):
        _lib_tracks = load_library()
        if not _lib_tracks:
            warn("Thư viện trống. Dùng 'dl' để tải nhạc.")
            return
        print_track_list(_lib_tracks, header=f"Thư Viện  •  {library_info()}")
        st.last_viewed_playlist_content[:] = _lib_tracks
        st.last_viewed_playlist_name  = LIBRARY_SOURCE
        st.last_active_list           = _lib_tracks
        st.last_active_source         = "library"
        _out("")
        return

    pls = load_playlists()
    _vname = fuzzy_find_playlist_name(arg, list(pls.keys()))
    if _vname:
        if _vname != arg:
            info(f"Hiểu là playlist: '{_vname}'")
        st.last_viewed_playlist_content = pls[_vname]
        st.last_viewed_playlist_name    = _vname
        st.last_active_list             = pls[_vname]
        st.last_active_source           = "playlist"
        print_track_list(pls[_vname], header=f"Playlist: {_vname}")
    elif _fuzzy_score(arg.lower(), 'library') >= 60:
        info("Hiểu là: thư viện")
        _lib_tracks = load_library()
        if not _lib_tracks:
            warn("Thư viện trống.")
        else:
            print_track_list(_lib_tracks, header=f"Thư Viện  •  {library_info()}")
            st.last_viewed_playlist_content[:] = _lib_tracks
            st.last_viewed_playlist_name  = LIBRARY_SOURCE
            st.last_active_list           = _lib_tracks
            st.last_active_source         = "library"
            _out("")
    else:
        error(f"Không tìm thấy playlist '{arg}'.")


def cmd_mkpl(arg):
    """Tạo playlist mới."""
    if not arg:
        warn("Dùng: mkpl <tên>")
        return
    pls = load_playlists()
    _existing = fuzzy_find_playlist_name(arg, list(pls.keys()), threshold=85)
    if _existing:
        warn(f"Playlist tương tự đã tồn tại: '{_existing}'.")
    else:
        pls[arg] = []
        save_json(PLAYLIST_FILE, pls)
        info(f"Đã tạo playlist: {arg}")


def cmd_rename(arg):
    """Đổi tên playlist. arg: 'pl <tên_cũ> <tên_mới>'"""
    if not arg.lower().startswith('pl '):
        warn("Dùng: rename pl <tên_cũ> <tên_mới>")
        return
    rest = arg[3:].strip()
    rename_parts = rest.split(maxsplit=1)
    if len(rename_parts) != 2:
        warn("Dùng: rename pl <tên_cũ> <tên_mới>")
        return
    old_name, new_name = rename_parts
    pls = load_playlists()
    _old_matched = fuzzy_find_playlist_name(old_name, list(pls.keys()))
    if not _old_matched:
        error(f"Không tìm thấy playlist '{old_name}'.")
        return
    if _old_matched != old_name:
        info(f"Hiểu là playlist: '{_old_matched}'")
    _dup = fuzzy_find_playlist_name(new_name, list(pls.keys()), threshold=85)
    if _dup and _dup != _old_matched:
        warn(f"Tên tương tự đã tồn tại: '{_dup}'.")
        return
    pls[new_name] = pls.pop(_old_matched)
    save_json(PLAYLIST_FILE, pls)
    info(f"Đã đổi tên: {_old_matched} → {new_name}")


def cmd_add(line, config):
    """
    Thêm bài vào playlist hoặc queue.
    line: toàn bộ dòng lệnh dạng 'add <targets> to <dest> [-y]'
    """
    add_match = re.match(r'^add\s+(.+?)\s+to\s+(.+)$', line, re.IGNORECASE)
    if not add_match:
        warn("Dùng: add <số/tên/this> to <tên_pl|queue> [-y]")
        return

    targets_raw = add_match.group(1).strip()
    dest_raw    = add_match.group(2).strip()
    auto_y = False
    if targets_raw.endswith(' -y'):
        auto_y = True
        targets_raw = targets_raw[:-3].strip()
    if dest_raw.endswith(' -y'):
        auto_y = True
        dest_raw = dest_raw[:-3].strip()

    dest = dest_raw
    raw_parts = [p.strip().strip('"').strip("'") for p in targets_raw.split(',')]
    raw_parts = [p for p in raw_parts if p]

    if dest.lower() != 'queue':
        pls = load_playlists()
        _dest_matched = fuzzy_find_playlist_name(dest, list(pls.keys()), threshold=70)
        if _dest_matched:
            if _dest_matched != dest:
                if not (auto_y or ask_confirm(f"Thêm vào playlist '{_dest_matched}'?")):
                    warn("Đã hủy.")
                    return
            dest = _dest_matched
        if dest not in pls:
            error(f"Playlist '{dest}' không tồn tại.")
            return

    resolved = []
    for part in raw_parts:
        t = resolve_track(part, auto_confirm=auto_y)
        if t:
            if not any(r['id'] == t['id'] for r in resolved):
                resolved.append(t)
        else:
            warn(f"Bỏ qua: không tìm thấy '{part}'.")

    if not resolved:
        error("Không có bài nào được tìm thấy.")
        return

    if dest.lower() == 'queue':
        for t in resolved:
            st.music_queue.append(t)
        info(f"Đã thêm {len(resolved)} bài vào hàng chờ.")
    else:
        pls = load_playlists()
        added, skipped = 0, 0
        for t in resolved:
            if not any(x['id'] == t['id'] for x in pls[dest]):
                pls[dest].append({"id": t["id"], "title": t["title"]})
                added += 1
            else:
                skipped += 1
        save_json(PLAYLIST_FILE, pls)
        msg = f"Đã thêm {added} bài vào '{dest}'."
        if skipped:
            msg += f"  ({skipped} bài đã có sẵn, bỏ qua)"
        info(msg)
        if dest == st.last_viewed_playlist_name:
            st.last_viewed_playlist_content[:] = pls[dest]


# ══════════════════════════════════════════════════════════════
#  XÓA — tất cả các biến thể remove/rm
# ══════════════════════════════════════════════════════════════

def cmd_remove(arg, line):
    """
    Dispatcher thông minh cho tất cả các lệnh remove/rm.
    Thứ tự ưu tiên:
      1. remove/rm playlist/pl <tên>
      2. remove/rm <X> from library
      3. remove/rm <X> from <playlist>
      3. remove/rm <X> from queue
      4. remove/rm <X> from <playlist>
      5. remove/rm <X>  (smart: dựa trên last_active_source)
    """
    if not arg:
        warn("Dùng: rm <X> from queue  |  rm <X> from <playlist>  |  rm <X> from library  |  rm pl <tên>")
        return

    # ── Xóa toàn bộ playlist ──────────────────────────────────
    _rm_pl_match = re.match(r'^(?:playlist|pl)\s+(.+)$', arg.strip(), re.IGNORECASE)
    if _rm_pl_match:
        _remove_playlist(_rm_pl_match.group(1).strip())
        return

    # ── Xóa khỏi library ─────────────────────────────────────
    _rm_lib_match = re.match(
        r'^(.+?)\s+from\s+(?:library|lib)\s*(-y)?\s*$', arg, re.IGNORECASE
    )
    if _rm_lib_match:
        _remove_from_library(
            targets_raw=_rm_lib_match.group(1).strip(),
            auto_y=bool(_rm_lib_match.group(2)),
        )
        return

    # ── Xóa khỏi playlist / queue (with "from") ──────────────
    rm_match = re.match(r'^(.+?)\s+from\s+(.+)$', arg, re.IGNORECASE)
    if rm_match:
        _remove_from_source(
            targets_raw=rm_match.group(1).strip(),
            pl_name=rm_match.group(2).strip(),
        )
        return

    # ── Smart remove (không có "from") ────────────────────────
    _remove_smart(arg)


# ─── Helpers nội bộ của remove ───────────────────────────────

def _remove_playlist(pl_raw):
    auto_y  = pl_raw.endswith(' -y') or pl_raw == '-y'
    pl_name = re.sub(r'\s*-y\s*$', '', pl_raw).strip()
    if not pl_name:
        warn("Thiếu tên playlist.")
        return
    pls = load_playlists()
    _rm_matched = fuzzy_find_playlist_name(pl_name, list(pls.keys()))
    if not _rm_matched:
        error(f"Không tìm thấy playlist '{pl_name}'.")
        return
    if _rm_matched != pl_name:
        info(f"Hiểu là playlist: '{_rm_matched}'")
    if auto_y or ask_confirm(f"Xóa hoàn toàn playlist '{_rm_matched}'?"):
        del pls[_rm_matched]
        save_json(PLAYLIST_FILE, pls)
        if st.last_viewed_playlist_name == _rm_matched:
            st.last_viewed_playlist_content.clear()
            st.last_viewed_playlist_name = ""
        info(f"Đã xóa playlist: {_rm_matched}")


def _remove_from_library(targets_raw, auto_y=False):
    targets_raw = targets_raw.removesuffix(' -y').strip()
    _lib_tracks = load_library()
    if not _lib_tracks:
        warn("Thư viện trống.")
        return

    raw_parts = [p.strip().strip('"').strip("'") for p in targets_raw.split(',')]
    raw_parts = [p for p in raw_parts if p]
    to_remove = []
    for part in raw_parts:
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < len(_lib_tracks):
                t = _lib_tracks[idx]
                if t not in to_remove:
                    to_remove.append(t)
            else:
                warn(f"Chỉ số {part} không hợp lệ.")
        else:
            _mi, _mt = fuzzy_find_in_playlist(part, _lib_tracks)
            if _mt and _mt not in to_remove:
                to_remove.append(_mt)
            elif not _mt:
                warn(f"Không tìm thấy '{part}'.")

    if not to_remove:
        return
    section(f"Xác nhận xóa ({len(to_remove)} bài)")
    for t in to_remove:
        _out(f"  ✖  {truncate(t.get('title','?'), 55)}")
    if not (auto_y or ask_confirm("Xóa và xóa file trên máy luôn?")):
        warn("Đã hủy.")
        return

    deleted, failed = 0, 0
    meta = load_json(LIBRARY_META_FILE, {})
    for t in to_remove:
        vid_id = t.get('id', '')
        fpath  = _dl_path(vid_id)
        if fpath and fpath.exists():
            try:
                fpath.unlink()
                deleted += 1
            except Exception:
                failed += 1
                continue
        meta.pop(vid_id, None)
    save_json(LIBRARY_META_FILE, meta)
    info(f"Đã xóa {deleted} bài." + (f" ({failed} thất bại)" if failed else ""))
    if st.last_active_source == "library":
        _updated = load_library()
        st.last_active_list[:] = _updated
        st.last_viewed_playlist_content[:] = _updated


def _remove_from_source(targets_raw, pl_name):
    """Xóa khỏi queue hoặc playlist cụ thể."""
    auto_y = False
    if targets_raw.endswith(' -y') or pl_name.endswith(' -y'):
        auto_y = True
        targets_raw = targets_raw.removesuffix(' -y').strip()
        pl_name     = pl_name.removesuffix(' -y').strip()

    raw_parts = [p.strip().strip('"').strip("'") for p in targets_raw.split(',')]
    raw_parts = [p for p in raw_parts if p]

    # ── Xóa khỏi queue ───────────────────────────────────────
    if pl_name.lower() == 'queue':
        if all(p.isdigit() for p in raw_parts):
            indices = sorted({int(p) - 1 for p in raw_parts}, reverse=True)
            invalid = [i for i in indices if not (0 <= i < len(st.music_queue))]
            if invalid:
                error(f"Chỉ số không hợp lệ: {', '.join(str(i+1) for i in invalid)}")
                return
            removed = [st.music_queue[i] for i in sorted(indices)]
            section("Xác nhận xóa khỏi queue")
            for t in removed:
                _out(f"  ✖  {t.get('title','?')}")
            if auto_y or ask_confirm(f"Xóa {len(removed)} bài trên?"):
                for i in sorted(indices, reverse=True):
                    st.music_queue.pop(i)
                info(f"Đã xóa {len(removed)} bài khỏi queue.")
        else:
            confirmed = []
            for query in raw_parts:
                mi, mt = fuzzy_find_in_playlist(query, st.music_queue)
                if mt is None:
                    warn(f"Không tìm thấy '{query}' trong queue.")
                    continue
                if not any(i == mi for i, _ in confirmed):
                    confirmed.append((mi, mt))
            if confirmed:
                section("Xác nhận xóa khỏi queue")
                for _, t in confirmed:
                    _out(f"  ✖  {t.get('title','?')}")
                if auto_y or ask_confirm(f"Xóa {len(confirmed)} bài trên?"):
                    for i in sorted({i for i, _ in confirmed}, reverse=True):
                        st.music_queue.pop(i)
                    info(f"Đã xóa {len(confirmed)} bài khỏi queue.")
        return

    # ── Xóa khỏi playlist ────────────────────────────────────
    pls = load_playlists()
    _rm_pl_matched = fuzzy_find_playlist_name(pl_name, list(pls.keys()))
    if not _rm_pl_matched:
        error(f"Không tìm thấy playlist '{pl_name}'.")
        return
    if _rm_pl_matched != pl_name:
        info(f"Hiểu là playlist: '{_rm_pl_matched}'")
        pl_name = _rm_pl_matched
    pl_tracks = pls[pl_name]

    if all(p.isdigit() for p in raw_parts):
        indices_1based = [int(p) for p in raw_parts]
        invalid = [i for i in indices_1based if not (1 <= i <= len(pl_tracks))]
        if invalid:
            error(f"Chỉ số không hợp lệ: {', '.join(str(x) for x in invalid)}")
            return
        to_remove = [(i - 1, pl_tracks[i - 1]) for i in sorted(set(indices_1based))]
        section(f"Xác nhận xóa khỏi '{pl_name}'")
        for _, t in to_remove:
            _out(f"  ✖  {t.get('title','?')}")
        if auto_y or ask_confirm(f"Xóa {len(to_remove)} bài trên?"):
            for idx in sorted({i for i, _ in to_remove}, reverse=True):
                pl_tracks.pop(idx)
            save_json(PLAYLIST_FILE, pls)
            info(f"Đã xóa {len(to_remove)} bài khỏi '{pl_name}'.")
            if pl_name == st.last_viewed_playlist_name:
                st.last_viewed_playlist_content[:] = pl_tracks
        return

    confirmed_removals = []
    for query in raw_parts:
        mi, mt = fuzzy_find_in_playlist(query, pl_tracks)
        if mt is None:
            warn(f"Không tìm thấy bài khớp với: '{query}'")
            continue
        if not any(i == mi for i, _ in confirmed_removals):
            confirmed_removals.append((mi, mt))

    if not confirmed_removals:
        return
    section(f"Xác nhận xóa khỏi '{pl_name}'")
    for i, (_, t) in enumerate(confirmed_removals, 1):
        _out(f"  {i}.  {t.get('title','?')}")
    if auto_y or ask_confirm(f"Xóa {len(confirmed_removals)} bài trên?"):
        for idx in sorted({i for i, _ in confirmed_removals}, reverse=True):
            pl_tracks.pop(idx)
        save_json(PLAYLIST_FILE, pls)
        info(f"Đã xóa {len(confirmed_removals)} bài khỏi '{pl_name}'.")
        if pl_name == st.last_viewed_playlist_name:
            st.last_viewed_playlist_content[:] = pl_tracks


def _remove_smart(arg):
    """Xóa dựa theo last_active_source (không cần 'from')."""
    _srt = arg.strip()
    _sry = _srt.endswith(' -y') or _srt == '-y'
    _srt = _srt.removesuffix(' -y').strip()

    _is_specialized = (
        _srt.lower().startswith('queue') or
        _srt.lower().startswith('pl') or
        re.match(r'^(?:playlist|pl)\s', _srt, re.IGNORECASE)
    )
    if _is_specialized:
        return

    if st.last_active_source == 'library':
        _sr_list, _sr_source, _sr_name = load_library(), 'library', 'thư viện'
    elif st.last_active_source == 'queue':
        _sr_list, _sr_source, _sr_name = st.music_queue, 'queue', 'queue'
    elif st.last_active_source == 'playlist' and st.last_viewed_playlist_name:
        _pls_all = load_playlists()
        _sr_list = _pls_all.get(st.last_viewed_playlist_name, [])
        _sr_source, _sr_name = 'playlist', st.last_viewed_playlist_name
    elif st.last_active_source == 'feed':
        _sr_list, _sr_source, _sr_name = st.last_active_list, 'feed', 'feed'
    elif st.last_active_source == 'rec':
        _sr_list, _sr_source, _sr_name = st.last_active_list, 'rec', 'rec'
    else:
        _sr_list, _sr_source, _sr_name = [], '', ''

    if not _sr_list:
        warn("Chưa có danh sách nào được mở. Dùng: rm <target> from <playlist|queue|library>")
        return

    _tokens = _srt.replace(',', ' ').split()
    if all(t.isdigit() for t in _tokens):
        _srt = ','.join(_tokens)

    _parts = [p.strip() for p in _srt.split(',') if p.strip()]
    _to_rm = []
    for _p in _parts:
        if _p.isdigit():
            _i = int(_p) - 1
            if 0 <= _i < len(_sr_list):
                if _sr_list[_i] not in _to_rm:
                    _to_rm.append(_sr_list[_i])
            else:
                warn(f"Chỉ số {_p} không hợp lệ.")
        else:
            _mi2, _mt2 = fuzzy_find_in_playlist(_p, _sr_list)
            if _mt2 and _mt2 not in _to_rm:
                _to_rm.append(_mt2)
            elif not _mt2:
                warn(f"Không tìm thấy '{_p}'.")

    if not _to_rm:
        return

    section(f"Xác nhận xóa khỏi {_sr_name} ({len(_to_rm)} bài)")
    for _t in _to_rm:
        _out(f"  ✖  {truncate(_t.get('title','?'), 55)}")

    _confirm_msg = ("Xóa và xóa file trên máy luôn?"
                    if _sr_source == 'library'
                    else f"Xóa {len(_to_rm)} bài trên?")
    if not (_sry or ask_confirm(_confirm_msg)):
        warn("Đã hủy.")
        return

    if _sr_source == 'library':
        _meta2 = load_json(LIBRARY_META_FILE, {})
        _del2, _fail2 = 0, 0
        for _t in _to_rm:
            _vid2 = _t.get('id', '')
            _fp2  = _dl_path(_vid2)
            if _fp2 and _fp2.exists():
                try:
                    _fp2.unlink()
                    _del2 += 1
                except Exception:
                    _fail2 += 1
                    continue
            _meta2.pop(_vid2, None)
        save_json(LIBRARY_META_FILE, _meta2)
        info(f"Đã xóa {_del2} bài." + (f" ({_fail2} thất bại)" if _fail2 else ""))
        _upd2 = load_library()
        st.last_active_list[:] = _upd2
        st.last_viewed_playlist_content[:] = _upd2

    elif _sr_source == 'queue':
        _ids = {t.get('id') for t in _to_rm}
        _before = len(st.music_queue)
        st.music_queue[:] = [t for t in st.music_queue if t.get('id') not in _ids]
        info(f"Đã xóa {_before - len(st.music_queue)} bài khỏi queue.")
        st.last_active_list[:] = st.music_queue

    elif _sr_source == 'playlist':
        _pls_all2 = load_playlists()
        _pl_data  = _pls_all2.get(st.last_viewed_playlist_name, [])
        _ids_rm2  = {t.get('id') for t in _to_rm}
        _pl_data[:] = [t for t in _pl_data if t.get('id') not in _ids_rm2]
        _pls_all2[st.last_viewed_playlist_name] = _pl_data
        save_json(PLAYLIST_FILE, _pls_all2)
        info(f"Đã xóa {len(_to_rm)} bài khỏi '{st.last_viewed_playlist_name}'.")
        st.last_active_list[:] = _pl_data
        st.last_viewed_playlist_content[:] = _pl_data

    elif _sr_source == 'feed':
        _ids_rm3 = {t.get('id') for t in _to_rm}
        _feed_d  = load_json(SUGGESTION_FILE, {})
        _feed_d['tracks'] = [
            t for t in _feed_d.get('tracks', []) if t.get('id') not in _ids_rm3
        ]
        save_json(SUGGESTION_FILE, _feed_d)
        info(f"Đã xóa {len(_to_rm)} bài khỏi feed.")
        st.last_active_list[:] = load_feed()

    elif _sr_source == 'rec':
        # Xóa khỏi rec cache của playlist tương ứng
        _ids_rm4  = {t.get('id') for t in _to_rm}
        _rec_pl   = st.last_viewed_playlist_name
        from vox_state import load_rec, save_rec
        _rec_tracks = [t for t in load_rec(_rec_pl) if t.get('id') not in _ids_rm4]
        save_rec(_rec_pl, _rec_tracks)
        info(f"Đã xóa {len(_to_rm)} bài khỏi rec '{_rec_pl}'.")
        st.last_active_list[:] = _rec_tracks


# ══════════════════════════════════════════════════════════════
#  SWAP
# ══════════════════════════════════════════════════════════════

def cmd_swap(arg):
    """Đổi chỗ 2 bài. arg: '<a> <b> [in <queue|feed|library|tên_pl>]'"""
    _swap_m = re.match(
        r'^(\d+)\s+(\d+)(?:\s+in\s+(.+))?$', arg.strip(), re.IGNORECASE
    )
    if not _swap_m:
        warn("Dùng: swap <a> <b>  hoặc  swap <a> <b> in <queue|feed|tên_pl>")
        return
    sa, sb   = _swap_m.group(1), _swap_m.group(2)
    _sw_src  = (_swap_m.group(3) or '').strip()
    ia, ib   = int(sa) - 1, int(sb) - 1

    if _sw_src.lower() == 'queue':
        sw_list, sw_source, sw_name = st.music_queue, 'queue', 'queue'
    elif _sw_src.lower() in ('feed', FEED_PLAYLIST):
        sw_list, sw_source, sw_name = load_feed(), 'feed', 'feed'
    elif _sw_src.lower() in ('library', 'lib', LIBRARY_SOURCE):
        sw_list, sw_source, sw_name = load_library(), 'library', 'library'
    elif _sw_src:
        _pls = load_playlists()
        _sw_pl = fuzzy_find_playlist_name(_sw_src, list(_pls.keys()))
        if not _sw_pl:
            error(f"Không tìm thấy danh sách '{_sw_src}'.")
            return
        if _sw_pl != _sw_src:
            info(f"Hiểu là playlist: '{_sw_pl}'")
        sw_list, sw_source, sw_name = _pls[_sw_pl], 'playlist', _sw_pl
    else:
        if st.last_active_source == 'queue':
            sw_list, sw_source, sw_name = st.music_queue, 'queue', 'queue'
        elif st.last_active_source == 'feed':
            sw_list, sw_source, sw_name = st.last_active_list, 'feed', 'feed'
        elif st.last_active_source == 'rec':
            sw_list, sw_source, sw_name = st.last_active_list, 'rec', st.last_viewed_playlist_name
        elif st.last_active_source == 'library':
            sw_list, sw_source, sw_name = st.last_active_list, 'library', 'library'
        elif st.last_active_source == 'playlist':
            _pls = load_playlists()
            sw_list = _pls.get(st.last_viewed_playlist_name, [])
            sw_source, sw_name = 'playlist', st.last_viewed_playlist_name
        else:
            warn("Chưa có danh sách nào được mở.")
            return

    if not (0 <= ia < len(sw_list) and 0 <= ib < len(sw_list)):
        error(f"Chỉ số không hợp lệ (danh sách có {len(sw_list)} bài).")
        return
    if ia == ib:
        warn("Hai chỉ số giống nhau.")
        return

    sw_list[ia], sw_list[ib] = sw_list[ib], sw_list[ia]
    info(f"Đã đổi chỗ bài {sa} ↔ {sb} trong {sw_name}:")
    _out(f"  {sa}. {truncate(sw_list[ia].get('title','?'), 50)}")
    _out(f"  {sb}. {truncate(sw_list[ib].get('title','?'), 50)}")

    if sw_source == 'playlist':
        _pls = load_playlists()
        _pls[sw_name] = sw_list
        save_json(PLAYLIST_FILE, _pls)
        if sw_name == st.last_viewed_playlist_name:
            st.last_viewed_playlist_content[:] = sw_list
    elif sw_source == 'feed':
        _feed_data = load_json(SUGGESTION_FILE, {})
        _feed_data['tracks'] = sw_list
        save_json(SUGGESTION_FILE, _feed_data)
        if st.last_active_source == 'feed':
            st.last_active_list[:] = sw_list
    elif sw_source == 'rec':
        from vox_state import save_rec
        save_rec(sw_name, sw_list)
        st.last_active_list[:] = sw_list


# ══════════════════════════════════════════════════════════════
#  DOWNLOAD
# ══════════════════════════════════════════════════════════════

def cmd_dl(arg):
    """
    Tải nhạc về máy.
    Các dạng arg:
      this              → tải bài đang phát
      pl <tên>          → tải cả playlist
      <số> in <source>  → tải theo chỉ số trong nguồn
      <số>              → tải theo chỉ số trong danh sách hiện tại
      <tên> [-y]        → tìm và tải
    """
    if not arg:
        warn("Dùng: dl <tên|index> | dl this | dl pl <tên>")
        return

    # ── dl this ──────────────────────────────────────────────
    if arg.strip().lower() == 'this':
        if not st.current_track:
            warn("Không có bài nào đang phát.")
            return
        if is_downloaded(st.current_track.get('id', '')):
            info(f"Đã có sẵn: {truncate(st.current_track.get('title','?'), 50)}")
            return
        enqueue_download([st.current_track])
        info(f"Đã xếp hàng tải: {truncate(st.current_track.get('title','?'), 50)}")
        return

    # ── dl pl <tên> ───────────────────────────────────────────
    _dl_pl_m = re.match(r'^pl(?:aylist)?\s+(.+)$', arg.strip(), re.IGNORECASE)
    if _dl_pl_m:
        _dl_plraw = _dl_pl_m.group(1).strip()
        _pls      = load_playlists()
        _dlpl     = fuzzy_find_playlist_name(_dl_plraw, list(_pls.keys()))
        if not _dlpl:
            error(f"Không tìm thấy playlist '{_dl_plraw}'.")
            return
        if _dlpl != _dl_plraw:
            info(f"Hiểu là playlist: '{_dlpl}'")
        _dl_tracks = _pls[_dlpl]
        if not _dl_tracks:
            warn(f"Playlist '{_dlpl}' trống.")
            return
        _already = sum(1 for t in _dl_tracks if is_downloaded(t.get('id', '')))
        _added   = enqueue_download(_dl_tracks, label=_dlpl)
        if _added:
            info(f"Đã xếp hàng tải '{_dlpl}': {_added} bài (đã có {_already})")
        else:
            info(f"Playlist '{_dlpl}' đã được tải đầy đủ ({_already} bài).")
        return

    # ── dl <số> in <source> ───────────────────────────────────
    _dl_in_m = re.match(r'^(\d+)\s+in\s+(.+)$', arg.strip(), re.IGNORECASE)
    if _dl_in_m:
        _dl_idx = int(_dl_in_m.group(1)) - 1
        _dl_src = _dl_in_m.group(2).strip().lower()
        if _dl_src == 'queue':
            _dl_list = st.music_queue
        elif _dl_src == 'feed':
            _dl_list = load_feed()
        elif _dl_src in ('library', 'lib'):
            _dl_list = load_library()
        else:
            _pls    = load_playlists()
            _dlpl2  = fuzzy_find_playlist_name(_dl_src, list(_pls.keys()))
            _dl_list = _pls.get(_dlpl2, []) if _dlpl2 else []
        if not (0 <= _dl_idx < len(_dl_list)):
            error("Chỉ số không hợp lệ.")
            return
        _dl_t = _dl_list[_dl_idx]
        if is_downloaded(_dl_t.get('id', '')):
            info(f"Đã có sẵn: {truncate(_dl_t.get('title','?'), 50)}")
            return
        enqueue_download([_dl_t])
        info(f"Đã xếp hàng tải: {truncate(_dl_t.get('title','?'), 50)}")
        return

    # ── dl <số> ───────────────────────────────────────────────
    if arg.strip().isdigit():
        _dl_idx  = int(arg.strip()) - 1
        _src_list = (st.music_queue if st.last_active_source == 'queue'
                     else st.last_active_list if st.last_active_list else [])
        if not (0 <= _dl_idx < len(_src_list)):
            error("Chỉ số không hợp lệ.")
            return
        _dl_t = _src_list[_dl_idx]
        if is_downloaded(_dl_t.get('id', '')):
            info(f"Đã có sẵn: {truncate(_dl_t.get('title','?'), 50)}")
            return
        enqueue_download([_dl_t])
        info(f"Đã xếp hàng tải: {truncate(_dl_t.get('title','?'), 50)}")
        return

    # ── dl <tên> [-y] ─────────────────────────────────────────
    _dl_auto_y = arg.endswith(' -y') or arg == '-y'
    _dl_query  = arg.removesuffix(' -y').strip()
    _out(f"  🔍 Đang tìm: {_dl_query}")
    _dl_res = search_yt(_dl_query, limit=1)
    if not _dl_res:
        error("Không tìm thấy kết quả.")
        return
    _dl_t    = _dl_res[0]
    _dl_tag2 = "[Đã có] " if is_downloaded(_dl_t.get('id', '')) else ""
    if not (_dl_auto_y or ask_confirm(
            f"Tải: {_dl_tag2}'{truncate(_dl_t.get('title','?'), 45)}'?")):
        warn("Đã hủy.")
        return
    if is_downloaded(_dl_t.get('id', '')):
        info(f"Đã có sẵn: {truncate(_dl_t.get('title','?'), 50)}")
        return
    enqueue_download([_dl_t])
    info(f"Đã xếp hàng tải: {truncate(_dl_t.get('title','?'), 50)}")


# ══════════════════════════════════════════════════════════════
#  FEED
# ══════════════════════════════════════════════════════════════

# Flag toàn cục: đang refresh feed hay không
_feed_refreshing = False

def cmd_feed(arg):
    """
    Quản lý feed gợi ý.
      feed / feed view  → xem feed
      feed refresh / rf → tạo feed mới ở nền
    """
    global _feed_refreshing
    sub = arg.lower().strip()
    if sub in ('refresh', 'r', 'rf'):
        if _feed_refreshing:
            warn("Đang tạo feed, vui lòng chờ…")
            return
        suggest = _load_suggest()
        if suggest is None:
            error("Không tìm thấy suggest.py.")
            return
        _feed_refreshing = True
        info("⏳ Đang tạo feed… (có thể mất 30-60 giây)")

        def _refresh_thread():
            global _feed_refreshing
            try:
                tracks, err = suggest.run(
                    count=25,
                    history_path=HISTORY_FILE,
                    playlist_path=PLAYLIST_FILE,
                    output_path=SUGGESTION_FILE,
                )
                if err:
                    warn(f"{err}")
                else:
                    info(f"✨ Feed sẵn sàng! {feed_info()}  —  gõ 'feed' để xem")
            finally:
                _feed_refreshing = False
            st.prompt_needed = True

        threading.Thread(target=_refresh_thread, daemon=True).start()
    else:
        tracks = load_feed()
        if not tracks:
            warn("Feed chưa có. Dùng 'feed refresh' để tạo lần đầu (mất ~1 phút).")
        else:
            section(f"Feed Gợi Ý  •  {feed_info()}")
            print_track_list(tracks)
            st.last_viewed_playlist_content[:] = tracks
            st.last_viewed_playlist_name  = FEED_PLAYLIST
            st.last_active_list           = tracks
            st.last_active_source         = "feed"
            _out("")


# Flag toàn cục: đang chạy rec refresh hay không
_rec_running = False

def _do_rec_fetch(pl_name: str, pl_tracks: list, suggest) -> "tuple[list, str|None]":
    """
    Fetch rec cho 1 playlist. Dùng chung cho rec refresh và lần đầu.
    Trả về (tracks, error_str).
    """
    import random, time as _time
    dl_seeds  = [t for t in pl_tracks if is_downloaded(t.get('id',''))]
    non_seeds = [t for t in pl_tracks if not is_downloaded(t.get('id',''))]
    random.shuffle(non_seeds)
    seeds = [t.get('id') for t in (dl_seeds + non_seeds)[:8] if t.get('id')][:5]

    pl_ids      = {t.get('id') for t in pl_tracks if t.get('id')}
    history_ids = {e.get('id') for e in load_history() if e.get('id')}
    exclude     = pl_ids | history_ids

    pool = []
    for sid in seeds:
        batch = suggest._fetch_mix(sid, n=30)
        if len(batch) < 5:
            batch = suggest._fetch_fallback(sid, n=15)
        pool.extend(batch)
        _time.sleep(0.3)

    seen, result = set(), []
    for t in pool:
        vid = t.get('id')
        if not vid or vid in exclude or vid in seen:
            continue
        dur = t.get('duration')
        if dur is not None and (dur < 60 or dur > 900):
            continue
        seen.add(vid)
        result.append(t)

    random.shuffle(result)
    result = result[:25]
    if not result:
        return [], f"Không tìm được bài nào phù hợp với '{pl_name}'."
    return result, None


def cmd_recommend(arg):
    """
    Đề xuất nhạc theo playlist — dùng cache, nhanh.

      rec                    → hiện rec của playlist đang view
      rec <tên playlist>     → hiện rec của playlist chỉ định
      rec refresh            → fetch lại rec cho TẤT CẢ playlists (background)
      rec refresh <tên>      → fetch lại rec cho 1 playlist cụ thể
    """
    global _rec_running

    raw = arg.strip()
    # Chuẩn hóa "for <pl>" → "<pl>"
    if raw.lower().startswith("for "):
        raw = raw[4:].strip()

    # ── rec refresh [<tên>] ───────────────────────────────────
    is_refresh = raw.lower().startswith("refresh") or raw.lower().startswith("rf")
    if is_refresh:
        if _rec_running:
            warn("Đang refresh rec, vui lòng chờ…")
            return
        suggest = _load_suggest()
        if suggest is None:
            error("Không tìm thấy suggest.py.")
            return

        # Xác định: refresh tất cả hay 1 playlist?
        after_kw = raw.split(maxsplit=1)[1].strip() if len(raw.split()) > 1 else ""
        pls = load_playlists()

        if after_kw:
            # Refresh 1 playlist cụ thể
            matched = fuzzy_find_playlist_name(after_kw, list(pls.keys()))
            if not matched:
                error(f"Không tìm thấy playlist '{after_kw}'.")
                return
            target_pls = {matched: pls[matched]}
        else:
            # Refresh tất cả (bỏ qua playlist trống)
            target_pls = {n: t for n, t in pls.items() if t}

        if not target_pls:
            warn("Không có playlist nào có bài để tạo rec.")
            return

        _rec_running = True
        info(f"⏳ Đang refresh rec cho {len(target_pls)} playlist… (~1 phút/playlist)")

        def _refresh_all():
            global _rec_running
            done, failed = 0, 0
            try:
                for pl_name, pl_tracks in target_pls.items():
                    tracks, err = _do_rec_fetch(pl_name, pl_tracks, suggest)
                    if err:
                        warn(f"  '{pl_name}': {err}")
                        failed += 1
                    else:
                        save_rec(pl_name, tracks)
                        done += 1
            except Exception as e:
                error(f"Lỗi rec refresh: {e}")
            finally:
                _rec_running = False
            info(f"✨ Rec refresh xong! {done} playlist OK" +
                 (f", {failed} thất bại" if failed else ""))
            st.prompt_needed = True

        threading.Thread(target=_refresh_all, daemon=True).start()
        return

    # ── rec [<tên playlist>] — hiện cache ────────────────────
    pls = load_playlists()
    if raw:
        pl_name = fuzzy_find_playlist_name(raw, list(pls.keys()))
        if not pl_name:
            error(f"Không tìm thấy playlist '{raw}'.")
            return
    elif st.last_viewed_playlist_name and st.last_viewed_playlist_name in pls:
        pl_name = st.last_viewed_playlist_name
    else:
        warn("Chưa view playlist nào. Dùng: rec <tên playlist>  hoặc  rec refresh")
        return

    cached = load_rec(pl_name)

    if not cached:
        # Chưa có cache → hỏi người dùng có muốn fetch không
        warn(f"Chưa có rec cho '{pl_name}'. Dùng: rec refresh để tạo.")
        return

    # Hiện cache ngay lập tức
    if pl_name != st.last_viewed_playlist_name:
        info(f"Hiểu là playlist: '{pl_name}'")
    section(f"Đề Xuất Theo '{pl_name}'  •  {rec_info(pl_name)}")
    print_track_list(cached)
    st.last_active_list   = cached
    st.last_active_source = "rec"
    st.last_active_page   = 0
    _out("")


# ══════════════════════════════════════════════════════════════
#  PLAY — lệnh phức tạp nhất
# ══════════════════════════════════════════════════════════════

def cmd_play(arg, config):
    """
    Phát nhạc.
    Các dạng arg:
      queue                       → phát cả hàng chờ
      pl <tên> [-shuffle] [-v]    → phát playlist
      library/lib [-shuffle] [-v] → phát thư viện
      feed [-shuffle] [-v]        → phát feed
      <số>                        → phát theo chỉ số
      <tên> [-y] [-v]             → tìm và phát
      <tên1>, <tên2>, ...         → multi-play
    """
    if not arg:
        warn("Thiếu tham số. Dùng: play <số> | <tên> | pl <pl> | queue")
        return

    use_video    = ' -v' in arg or arg.endswith('-v')
    auto_confirm = ' -y' in arg or arg.endswith('-y')
    flag_shuffle = (' -shuffle' in arg or ' -sf' in arg or
                    arg.endswith('-shuffle') or arg.endswith('-sf'))
    clean_arg    = (arg.replace(' -shuffle', '').replace('-shuffle', '')
                       .replace(' -sf', '').replace(' -v', '').replace('-v', '')
                       .replace(' -y', '').replace('-y', '').strip())
    effective_shuffle = st.shuffle_mode or flag_shuffle

    # ── play queue ────────────────────────────────────────────
    if clean_arg.lower() == 'queue':
        if st.music_queue:
            to_play = st.music_queue.copy()
            st.music_queue = []
            play_engine(to_play, config, force_video=use_video)
        else:
            warn("Hàng chờ đang trống.")
        return

    # ── play pl <tên> ─────────────────────────────────────────
    if re.match(r'^pl(?:aylist)?\s', clean_arg, re.IGNORECASE):
        pl_name = re.split(
            r'^pl(?:aylist)?\s+', clean_arg, maxsplit=1, flags=re.IGNORECASE
        )[-1].strip()
        pls = load_playlists()
        _matched_pl = fuzzy_find_playlist_name(pl_name, list(pls.keys()))
        if _matched_pl:
            if _matched_pl != pl_name:
                info(f"Hiểu là playlist: '{_matched_pl}'")
            tracks = pls[_matched_pl].copy()
            if effective_shuffle:
                random.shuffle(tracks)
            if tracks:
                info(f"Đang nạp playlist '{_matched_pl}' ({len(tracks)} bài)...")
                play_engine(tracks, config, force_video=use_video)
            else:
                warn(f"Playlist '{_matched_pl}' đang trống.")
        else:
            error(f"Không tìm thấy playlist '{pl_name}'.")
        return

    # ── play library ──────────────────────────────────────────
    if clean_arg.lower() in ('library', 'lib'):
        tracks = load_library()
        if not tracks:
            warn("Thư viện trống.")
        else:
            if effective_shuffle:
                random.shuffle(tracks)
            info(f"Phát thư viện ({len(tracks)} bài)…")
            play_engine(tracks, config, force_video=use_video)
        return

    # ── play feed ─────────────────────────────────────────────
    if clean_arg.lower() == 'feed':
        tracks = load_feed()
        if not tracks:
            warn("Feed chưa có. Dùng 'feed refresh' để tạo lần đầu (mất ~1 phút).")
        else:
            if effective_shuffle:
                random.shuffle(tracks)
            info(f"Phát feed ({len(tracks)} bài)…")
            play_engine(tracks, config, force_video=use_video)
        return

    # ── Multi-play: nhiều bài ─────────────────────────────────
    raw_parts = [p.strip().strip('"').strip("'") for p in clean_arg.split(',')]
    raw_parts = [p for p in raw_parts if p]

    if len(raw_parts) > 1:
        if all(p.isdigit() for p in raw_parts):
            source   = st.last_active_list
            resolved = []
            for p in raw_parts:
                idx = int(p) - 1
                if 0 <= idx < len(source):
                    resolved.append(source[idx])
                else:
                    warn(f"Số {p} không hợp lệ, bỏ qua.")
        else:
            resolved = []
            for query in raw_parts:
                if query.isdigit():
                    source = st.last_active_list
                    idx = int(query) - 1
                    if 0 <= idx < len(source):
                        resolved.append(source[idx])
                        continue
                _out(f"  🔍 Tìm: {query}")
                res = search_yt(query, limit=1)
                if res:
                    resolved.append(res[0])
                else:
                    warn(f"Không tìm thấy: '{query}', bỏ qua.")

        if not resolved:
            error("Không có bài nào để phát.")
            return

        if not auto_confirm:
            section(f"Xác nhận phát {len(resolved)} bài")
            for i, t in enumerate(resolved, 1):
                _out(f"  {i:02d}. {truncate(t.get('title','?'), 52)}")
            if not ask_confirm(f"Thêm {len(resolved)} bài vào queue và phát?"):
                warn("Đã hủy.")
                return

        play_engine(resolved, config, force_video=use_video)
        return

    # ── Single play ───────────────────────────────────────────
    single = raw_parts[0] if raw_parts else clean_arg

    if single.isdigit():
        idx = int(single) - 1
        if st.last_active_source == "queue":
            if st.music_queue and 0 <= idx < len(st.music_queue):
                if st.loop_mode == "all" and st.current_track:
                    st.music_queue.append(st.current_track)
                selected    = st.music_queue.pop(idx)
                target_list = [selected] + st.music_queue.copy()
                st.music_queue.clear()
            else:
                error("Số thứ tự không hợp lệ.")
                return
        elif st.last_active_list and 0 <= idx < len(st.last_active_list):
            # Search / feed / rec → chỉ play bài được chọn, KHÔNG kéo cả list
            # Playlist / library → giữ nguyên hành vi cũ (play từ vị trí đó)
            if st.last_active_source in ("search", "feed", "rec"):
                target_list = [st.last_active_list[idx]]
            else:
                target_list = st.last_active_list[idx:] + st.last_active_list[:idx]
        elif st.music_queue and 0 <= idx < len(st.music_queue):
            if st.loop_mode == "all" and st.current_track:
                st.music_queue.append(st.current_track)
            selected    = st.music_queue.pop(idx)
            target_list = [selected] + st.music_queue.copy()
            st.music_queue.clear()
        else:
            error("Số thứ tự không hợp lệ.")
            return

        play_engine(target_list, config, force_video=use_video)
        return

    # ── Tìm và phát theo tên ──────────────────────────────────
    _out(f"  🔍 Đang tìm: {Fore.YELLOW}{single}{Fore.WHITE} …")
    res = search_yt(single, limit=1)
    if res:
        candidate = res[0]
        _dl_tag = ("[DL] "
                   if is_downloaded(candidate.get('id', '')) else "")
        if auto_confirm or ask_confirm(
                f"Phát: {_dl_tag}'{truncate(candidate['title'], 45)}'?"):
            play_engine([candidate], config, force_video=use_video)
        else:
            warn("Đã hủy.")
    else:
        error("Không tìm thấy kết quả.")