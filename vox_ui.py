"""
vox_ui.py — Giao diện: UI helpers, fuzzy match/parse, show_header,
            print_help, nowplaying, lock screen
"""
import os
import sys
import time
import re

import vox_state as st
from vox_state import (
    Fore, Style, HAS_FUZZ, fuzz_process,
    VERSION, MPV_SOCKET,
)

# ──────────────────────────────────────────────────────────────
#  GUI redirect hooks
#  Set by GUI, None = dùng terminal như bình thường (CLI)
#  _output_cb(kind, text) — kind: 'info'|'warn'|'error'|'section'|'raw'
#  _confirm_cb(message)   — return bool
#  _navigate_cb(dest)     — dest: 'queue' | 'feed' | etc → GUI navigate
# ──────────────────────────────────────────────────────────────
_output_cb   = None
_confirm_cb  = None
_navigate_cb = None

def _out(text="", end="\n"):
    """In ra terminal hoặc redirect qua GUI nếu hook được set."""
    if _output_cb:
        _output_cb("raw", str(text))
    else:
        print(text, end=end)

# ──────────────────────────────────────────────────────────────
#  Tiện ích hệ thống
# ──────────────────────────────────────────────────────────────
def clear_line():
    sys.stdout.write("\r\x1b[2K")
    sys.stdout.flush()

def terminal_width():
    try:
        return os.get_terminal_size().columns
    except Exception:
        return 80

def set_terminal_title(title):
    import ctypes
    if os.name == 'nt':
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    else:
        sys.stdout.write(f"\x1b]2;{title}\x07")
        sys.stdout.flush()

# ──────────────────────────────────────────────────────────────
#  Format helpers
# ──────────────────────────────────────────────────────────────
def format_time(seconds):
    if seconds is None:
        return "--:--"
    s = int(seconds)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

def truncate(text, max_len=50):
    return text if len(text) <= max_len else text[:max_len - 1] + "…"

def make_progress_bar(pos, dur, width=20):
    if dur and dur > 0:
        filled = int((pos / dur) * width)
        return "━" * filled + "╸" + "─" * (width - filled)
    return "─" * (width + 1)

# ──────────────────────────────────────────────────────────────
#  UI primitives
# ──────────────────────────────────────────────────────────────
def info(msg):
    if _output_cb: _output_cb("info", msg); return
    clear_line()
    print(f"{Fore.CYAN}  ✔  {Fore.WHITE}{msg}")

def warn(msg):
    if _output_cb: _output_cb("warn", msg); return
    clear_line()
    print(f"{Fore.YELLOW}  ⚠  {Fore.WHITE}{msg}")

def error(msg):
    if _output_cb: _output_cb("error", msg); return
    clear_line()
    print(f"{Fore.RED}  ✖  {Fore.WHITE}{msg}")

def section(title):
    if _output_cb: _output_cb("section", title); return
    w = min(terminal_width(), 60)
    label = f"{ACCENT}── {Style.BRIGHT}{title}{Style.RESET_ALL}{ACCENT} " + "─" * max(0, w - len(title) - 8)
    print(f"\n{label}")

def ask_confirm(message):
    if _confirm_cb: return _confirm_cb(message)
    sys.stdout.write(f"\r{Fore.YELLOW}? {message} {Fore.WHITE}(y/n): ")
    sys.stdout.flush()
    return sys.stdin.readline().strip().lower() == 'y'

PAGE_SIZE = 10   # số bài mỗi trang

def print_track_list(tracks, header=None, show_duration=True, page=0):
    """
    In danh sách bài nhạc, có phân trang nếu > PAGE_SIZE bài.
    page=0 là trang đầu. Dùng lệnh `page <n>` để chuyển trang.
    """
    import vox_state as _st
    from vox_state import is_downloaded, current_track
    if header:
        section(header)
    if not tracks:
        warn("Danh sách trống.")
        return

    total      = len(tracks)
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page        = max(0, min(page, total_pages - 1))

    # Lưu trạng thái phân trang để lệnh 'page N' dùng lại
    _st.last_active_page       = page
    _st.last_active_page_total = total_pages

    start  = page * PAGE_SIZE
    end    = min(start + PAGE_SIZE, total)
    subset = tracks[start:end]

    for i, t in enumerate(subset, start + 1):
        dur      = t.get('duration')
        dl_badge = "  [DL]" if is_downloaded(t.get('id', '')) else ""
        is_cur   = current_track and t.get('id') == current_track.get('id')
        if _output_cb:
            marker  = "►" if is_cur else f"{i:02d}"
            dur_str = f"  [{format_time(dur)}]" if dur and show_duration else ""
            _output_cb("track", f"  {marker}. {truncate(t.get('title','?'), 48)}{dl_badge}{dur_str}")
        else:
            dur_str  = f"  {MUTED}[{format_time(dur)}]{Style.RESET_ALL}" if dur and show_duration else ""
            dl_badge = f"  {Fore.GREEN}[DL]{Style.RESET_ALL}" if is_downloaded(t.get('id', '')) else ""
            marker   = (f"{ACCENT}►{Style.RESET_ALL}" if is_cur else f"{Fore.YELLOW}{i:02d}{Style.RESET_ALL}")
            print(f"  {marker}. {Fore.WHITE}{truncate(t.get('title','?'), 48)}{Style.RESET_ALL}{dl_badge}{dur_str}")

    # Chú thích phân trang (chỉ khi CLI, GUI tự xử lý)
    if not _output_cb and total_pages > 1:
        print(f"\n  {Fore.YELLOW}Trang {page+1}/{total_pages}  "
              f"{Fore.WHITE}({start+1}\u2013{end}/{total} b\u00e0i)  "
              f"{Fore.WHITE}|  d\u00f9ng {Fore.CYAN}page <s\u1ed1>{Fore.WHITE} \u0111\u1ec3 chuy\u1ec3n trang")

# ──────────────────────────────────────────────────────────────
#  Thanh tiến trình (background)
# ──────────────────────────────────────────────────────────────
def progress_worker():
    from vox_player import get_mpv_property
    while st.is_running:
        if st.current_process and st.current_process.poll() is None and st.current_track:
            pos = get_mpv_property("time-pos")
            dur = get_mpv_property("duration")
            if pos is not None and dur is not None and dur > 0:
                title_short = truncate(st.current_track.get('title', ''), 36)
                icon = "⏸" if st.is_paused else "▶"
                set_terminal_title(f"{icon} {title_short}  {format_time(pos)}/{format_time(dur)}")
        else:
            set_terminal_title("♫ VOX")
        time.sleep(1)

# ──────────────────────────────────────────────────────────────
#  Header & Prompt
# ──────────────────────────────────────────────────────────────
ACCENT = Fore.CYAN
MUTED  = Style.DIM
_ANSI_RE = re.compile(r'(\x1b\[[0-9;]*[a-zA-Z])')

def show_header(config):
    if _output_cb:
        # GUI mode: gửi chỉ thị "cls" để xóa console, rồi gửi status sạch
        _output_cb("cls", "")
        _output_cb("section", f"VOX  v{VERSION}")
        _output_cb("raw",
            f"  Queue: {len(st.music_queue)} bài   "
            f"Loop: {st.loop_mode.upper()}   "
            f"Shuffle: {'ON' if st.shuffle_mode else 'OFF'}   "
            f"Vol: {st.volume_level}%"
        )
        return
    os.system('cls' if os.name == 'nt' else 'clear')
    w       = terminal_width()
    divider = ACCENT + "─" * min(w, 60)
    lc      = {"none": Fore.WHITE, "one": ACCENT, "all": Fore.GREEN}.get(st.loop_mode, Fore.WHITE)
    shuf    = f"{Fore.YELLOW}SHUFFLE" if st.shuffle_mode else ""
    print(f"\n  {ACCENT}♫{Fore.WHITE}  VOX {ACCENT}v{VERSION}{Fore.WHITE}  —  {ACCENT}youtube music player")
    print(divider)
    print(f"  {ACCENT}Queue:{Fore.WHITE} {Fore.YELLOW}{len(st.music_queue)}{Fore.WHITE}  │  "
          f"{ACCENT}Loop:{Fore.WHITE} {lc}{st.loop_mode.upper()}{Fore.WHITE}  │  "
          f"{ACCENT}Vol:{Fore.WHITE} {Fore.YELLOW}{st.volume_level}%"
          + (f"  │  {Fore.YELLOW}SHUFFLE" if st.shuffle_mode else ""))
    print(divider)
    print(f"  {ACCENT}[s]{Fore.WHITE}Stop  {ACCENT}[p]{Fore.WHITE}Pause/Res  {ACCENT}[n]{Fore.WHITE}Next  {ACCENT}[?]{Fore.WHITE}Help\n")

def get_prompt_str() -> str:
    state = ""
    if st.current_track:
        icon = "⏸ " if st.is_paused else "▶ "
        state = f" {Fore.YELLOW}{icon}{truncate(st.current_track.get('title', ''), 30)}{Fore.WHITE}"
    prompt = f"{ACCENT}♪{Fore.WHITE}{state} {ACCENT}›{Fore.WHITE} "
    return _ANSI_RE.sub(lambda m: f'\x01{m.group(1)}\x02', prompt)

def print_prompt():
    st.prompt_needed = False
    sys.stdout.write("\r" + get_prompt_str())
    sys.stdout.flush()

# ──────────────────────────────────────────────────────────────
#  Help
# ──────────────────────────────────────────────────────────────
def print_help():
    section(f"HỆ THỐNG LỆNH  {VERSION}")
    lines = [
        ("PHÁT NHẠC", None),
        ("search <từ khóa>",                    "Tìm kiếm trên YouTube (hiển thị 6 kết quả)"),
        ("play <số>",                            "Phát theo số thứ tự từ kết quả / playlist đang xem"),
        ("play <tên> [-y] [-v]",                 "Tự tìm và phát  |  -y bỏ xác nhận  |  -v xem video"),
        ("play <tên1>, <tên2>, ... [-y] [-v]",   "Multi-play: tìm nhiều bài, hỏi xác nhận rồi phát"),
        ("play <s1>, <s2>, ... [-y]",            "Multi-play theo số thứ tự (vd: play 1, 3, 5)"),
        ("play pl <tên_pl> [-s/-shuffle] [-v]", "Phát toàn bộ playlist  |  -s/-shuffle trộn ngẫu nhiên"),
        ("play feed [-s/-shuffle] [-v]",         "Phát toàn bộ feed gợi ý"),
        ("play queue",                           "Phát toàn bộ hàng chờ ngay"),
        ("HÀNG CHỜ", None),
        ("queue",                                "Xem hàng chờ hiện tại"),
        ("add <số/tên/this> to queue [-y]",      "Thêm bài vào hàng chờ"),
        ("remove <số/tên> from queue",           "Xóa bài khỏi hàng chờ"),
        ("swap <a> <b> [in <ds>]",               "Đổi chỗ 2 bài"),
        ("clear queue",                          "Xóa sạch hàng chờ"),
        ("clear all data",                       "Xóa toàn bộ dữ liệu đã thu thập"),
        ("PLAYLIST", None),
        ("playlists / pls",                      "Liệt kê tất cả playlist"),
        ("view <tên_pl>",                        "Xem nội dung playlist"),
        ("mkpl <tên>",                           "Tạo playlist mới"),
        ("add <số/tên/this> to <tên_pl> [-y]",  "Thêm bài vào playlist"),
        ("remove <số/tên> from <tên_pl> [-y]",  "Xóa bài khỏi playlist"),
        ("remove/rm playlist/pl <tên> [-y]",    "Xóa toàn bộ playlist"),
        ("rename pl <tên_cũ> <tên_mới>",        "Đổi tên playlist"),
        ("ĐIỀU KHIỂN", None),
        ("s / stop",                        "Dừng phát và xóa hàng chờ"),
        ("p / pause · resume",              "Tạm dừng / Tiếp tục"),
        ("n / next  ·  prev",               "Bài tiếp theo / trước"),
        ("loop 0/1/2",                      "Chế độ lặp: 0=tắt  1=một bài  2=tất cả"),
        ("shuffle 0/1  (alias: sf)",        "Bật/tắt shuffle"),
        ("+<giây> / -<giây>",               "Tua nhanh/chậm"),
        ("vol <0-130>",                     "Chỉnh âm lượng"),
        ("seek <mm:ss>",                    "Nhảy đến vị trí"),
        ("LỊCH SỬ & KHÁC", None),
        ("history [<n>]",                   "Xem lịch sử phát gần nhất"),
        ("nowplaying / np",                 "Hiển thị bài đang phát chi tiết"),
        ("ls / lockscreen",                 "Lock screen — now playing + điều khiển"),
        ("DOWNLOAD & THƯ VIỆN", None),
        ("dl <tên/index> [-y]",             "Tìm và tải bài về máy"),
        ("dl this",                         "Tải ngay bài đang phát"),
        ("dl pl <tên_pl>",                  "Tải toàn bộ playlist"),
        ("view library / view lib",         "Xem thư viện nhạc đã tải"),
        ("play library [-s] [-v]",          "Phát toàn bộ thư viện"),
        ("rm <số/tên> from library [-y]",   "Xóa bài khỏi thư viện + xóa file"),
        ("FEED GỢI Ý", None),
        ("feed",                            "Xem feed bài mới gợi ý"),
        ("feed refresh",                    "Tạo feed mới từ lịch sử nghe"),
        ("rec [<tên playlist>]",            "Hiện đề xuất nhạc theo playlist (từ cache)"),
        ("rec refresh [<tên>]",             "Fetch lại rec cho tất cả / 1 playlist"),
        ("page <số>",                       "Chuyển trang danh sách đang hiển thị"),
        ("timer <phút>",                    "Hẹn giờ tắt nhạc sau N phút"),
        ("timer off",                        "Hủy timer đang chạy"),
        ("KHÁC", None),
        ("set",                             "Xem toàn bộ cấu hình"),
        ("set <key> <value>",               "Đặt cấu hình  (vd: set lockscreen_hide_cursor off)"),
        ("cls / clear",                     "Làm mới màn hình"),
        ("help / ?",                        "Hiển thị trợ giúp này"),
        ("exit / quit",                     "Thoát chương trình"),
        ("cmd1 && cmd2",                    "Chạy nhiều lệnh tuần tự"),
    ]
    for cmd, desc in lines:
        if desc is None:
            _out(f"\n  ▸ {cmd}" if _output_cb else f"\n  {ACCENT}▸ {Style.BRIGHT}{cmd}{Style.RESET_ALL}")
        else:
            _out(f"    {cmd:<40}{desc}" if _output_cb else f"    {ACCENT}{cmd:<40}{MUTED}{desc}{Style.RESET_ALL}")
    _out()

# ──────────────────────────────────────────────────────────────
#  Now Playing
# ──────────────────────────────────────────────────────────────
def show_nowplaying():
    from vox_player import get_mpv_property
    if not st.current_track:
        warn("Không có bài nào đang phát.")
        return
    pos  = get_mpv_property("time-pos")
    dur  = get_mpv_property("duration")
    vol  = get_mpv_property("volume")
    bar  = make_progress_bar(pos or 0, dur or 1, 24)
    icon = "⏸" if st.is_paused else "▶"
    section("Đang Phát")
    _out(f"  {Style.BRIGHT}{st.current_track.get('title','?')}{Style.RESET_ALL}")
    _out(f"  {MUTED}https://youtu.be/{st.current_track.get('id','')}{Style.RESET_ALL}")
    _out(f"\n  {icon}  {ACCENT}{bar}{Fore.WHITE}  {format_time(pos)} / {format_time(dur)}")
    _out(f"\n  {MUTED}Loop:{Style.RESET_ALL} {st.loop_mode.upper()}   "
         f"{MUTED}Shuffle:{Style.RESET_ALL} {'ON' if st.shuffle_mode else 'OFF'}   "
         f"{MUTED}Vol:{Style.RESET_ALL} {int(vol) if vol else st.volume_level}%")
    _out(f"  {MUTED}Queue:{Style.RESET_ALL} {len(st.music_queue)} bài tiếp theo\n")

# ──────────────────────────────────────────────────────────────
#  Lock Screen
# ──────────────────────────────────────────────────────────────
def live_nowplaying(config):
    """Lock screen — now playing, cập nhật mỗi giây, nhấn phím để điều khiển."""
    from vox_player import (get_mpv_property, send_mpv_command,
                            set_mpv_volume, stop_music, next_track, prev_track)
    from vox_state import is_downloaded

    KEY_ACTIONS = {
        's': 'stop',  'p': 'pause',
        'b': 'next',  'v': 'prev',
        'm': 'forward', 'n': 'backward',
        'l': 'vol_up',  'k': 'vol_down',
        'o': 'loop',
        '\r': 'quit',   '\n': 'quit',
    }

    def _handle(key):
        action = KEY_ACTIONS.get(key)
        if action == 'quit':       return True
        if action == 'stop':       stop_music(); st.music_queue.clear()
        elif action == 'pause':
            st.is_paused = not st.is_paused
            send_mpv_command({"command": ["set_property", "pause", st.is_paused]})
        elif action == 'next':     next_track(config)
        elif action == 'prev':     prev_track(config)
        elif action == 'forward':  send_mpv_command({"command": ["seek",  10, "relative"]})
        elif action == 'backward': send_mpv_command({"command": ["seek", -10, "relative"]})
        elif action == 'vol_up':
            st.volume_level = min(130, st.volume_level + 5); set_mpv_volume(st.volume_level)
        elif action == 'vol_down':
            st.volume_level = max(0,   st.volume_level - 5); set_mpv_volume(st.volume_level)
        elif action == 'loop':
            modes = ["none", "one", "all"]
            st.loop_mode = modes[(modes.index(st.loop_mode) + 1) % 3]
        return False

    def _render(cache=None):
        """cache: dict {'pos','dur','vol'} từ bg thread (Windows).
           Nếu None thì gọi get_mpv_property trực tiếp (Linux/fallback)."""
        def _get(prop):
            if cache is not None:
                return cache.get({'time-pos':'pos','duration':'dur','volume':'vol'}.get(prop,prop))
            return get_mpv_property(prop)

        # Không clear — ghi đè từng dòng để không flash
        w      = terminal_width()
        cap    = max(40, w)
        div    = ACCENT + "─" * cap
        lc_map = {"none": Fore.WHITE, "one": ACCENT, "all": Fore.GREEN}

        print(f"\n{div}")
        print(f"  {ACCENT}♫  {Style.BRIGHT}NOW PLAYING{Style.RESET_ALL}")
        print(f"{div}")

        if not st.current_track:
            print(f"\n  {Fore.YELLOW}⚠  Không có bài nào đang phát.\n")
            print(f"{div}")
            print(f"  {Fore.WHITE}[Enter] Thoát")
            return

        pos     = _get("time-pos")
        dur     = _get("duration")
        vol     = _get("volume")
        icon    = "⏸" if st.is_paused else "▶"
        pct     = int((pos / dur) * 100) if dur and dur > 0 and pos else 0
        vol_val = int(vol) if vol else st.volume_level
        bar     = make_progress_bar(pos or 0, dur or 1, max(16, cap - 36))
        lc      = lc_map.get(st.loop_mode, Fore.WHITE)
        dl_tag  = f" {Fore.GREEN}[DL]{Style.RESET_ALL}" if is_downloaded(st.current_track.get('id', '')) else ""

        if st.last_active_source == "playlist" and st.last_viewed_playlist_name:
            _src = f"  {MUTED}Playlist:{Style.RESET_ALL} {Fore.YELLOW}{st.last_viewed_playlist_name}"
        elif st.last_active_source == "feed":
            _src = f"  {MUTED}Nguồn:{Style.RESET_ALL} {Fore.YELLOW}feed"
        elif st.last_active_source == "library":
            _src = f"  {MUTED}Nguồn:{Style.RESET_ALL} {Fore.YELLOW}thư viện"
        elif st.last_active_source == "queue":
            _src = f"  {MUTED}Nguồn:{Style.RESET_ALL} {Fore.YELLOW}queue"
        elif st.last_active_source == "search":
            _src = f"  {MUTED}Nguồn:{Style.RESET_ALL} {Fore.YELLOW}kết quả tìm kiếm"
        else:
            _src = ""

        print(f"\n  {Fore.YELLOW}{Style.BRIGHT}{truncate(st.current_track.get('title','?'), cap - 4)}{Style.RESET_ALL}{dl_tag}")
        if _src: print(_src)
        print(f"  {MUTED}https://youtu.be/{st.current_track.get('id', '')}{Style.RESET_ALL}\n")
        print(f"  {icon}  {ACCENT}{bar}{Fore.WHITE}  {format_time(pos)} / {format_time(dur)}  {MUTED}({pct}%){Style.RESET_ALL}")
        print(f"\n  {MUTED}Loop:{Style.RESET_ALL} {lc}{st.loop_mode.upper()}{Fore.RESET}   "
              f"{MUTED}Shuffle:{Style.RESET_ALL} {Fore.CYAN}{'ON' if st.shuffle_mode else 'OFF'}{Fore.RESET}   "
              f"{MUTED}Vol:{Style.RESET_ALL} {Fore.CYAN}{vol_val}%   "
              f"{MUTED}Queue:{Style.RESET_ALL} {Fore.YELLOW}{len(st.music_queue)} bài")

        try:
            import core as _core
            _ts = _core.timer_status()
            if _ts:
                print(f"  {MUTED}{_ts}{Style.RESET_ALL}")
        except Exception:
            pass

        print(f"\n{div}")
        print(f"  {ACCENT}[s]{Fore.WHITE}Stop   "
              f"{ACCENT}[p]{Fore.WHITE}Pause   "
              f"{ACCENT}[b]{Fore.WHITE}Next   "
              f"{ACCENT}[v]{Fore.WHITE}Prev   "
              f"{ACCENT}[m/n]{Fore.WHITE}±10s   "
              f"{ACCENT}[l/k]{Fore.WHITE}Vol±   "
              f"{ACCENT}[o]{Fore.WHITE}Loop   "
              f"{ACCENT}[Enter]{Fore.WHITE}Thoát")

    if os.name == 'nt':
        import msvcrt
        import threading

        # get_mpv_property trên Windows tốn ~0.5s/lần (named pipe).
        # Cache trong bg thread → _render() chạy instant → input không bị lag.
        _cache     = {'pos': None, 'dur': None, 'vol': None}
        _cache_stop = threading.Event()

        def _cache_worker():
            while not _cache_stop.is_set():
                _cache['pos'] = get_mpv_property("time-pos")
                _cache['dur'] = get_mpv_property("duration")
                _cache['vol'] = get_mpv_property("volume")
                time.sleep(0.5)

        # Điền lần đầu
        _cache['pos'] = get_mpv_property("time-pos")
        _cache['dur'] = get_mpv_property("duration")
        _cache['vol'] = get_mpv_property("volume")

        cache_thread = threading.Thread(target=_cache_worker, daemon=True)
        cache_thread.start()

        try:
            last_render = 0.0
            while True:
                now = time.time()
                if now - last_render >= 1.0:
                    _render(cache=_cache)
                    last_render = time.time()

                if msvcrt.kbhit():
                    ch  = msvcrt.getch()
                    key = ch.decode('utf-8', errors='ignore').lower()
                    if _handle(key): return
                    _render(cache=_cache)   # phản hồi ngay
                    last_render = time.time()

                time.sleep(0.05)
        finally:
            _cache_stop.set()
    else:
        import select, tty, termios, signal, io

        fd  = sys.stdin.fileno()
        old = None
        hide_cursor = config.get('lockscreen_hide_cursor', True)

        # Vào alternate screen + ẩn cursor
        sys.stdout.write('\033[?1049h')
        if hide_cursor:
            sys.stdout.write('\033[?25l')
        sys.stdout.flush()

        # SIGWINCH để bắt resize
        _resize_flag = [False]
        def _on_resize(sig, frame):
            _resize_flag[0] = True
        old_sigwinch = signal.signal(signal.SIGWINCH, _on_resize)

        # Double-buffer: lưu nội dung cũ, chỉ ghi dòng thay đổi
        _prev_lines = []

        def _flush_frame(new_lines):
            nonlocal _prev_lines
            buf = io.StringIO()
            # Đảm bảo đủ dòng
            max_lines = max(len(new_lines), len(_prev_lines))
            for i in range(max_lines):
                new = new_lines[i] if i < len(new_lines) else ''
                old_line = _prev_lines[i] if i < len(_prev_lines) else None
                if old_line != new:
                    # Di chuyển đến dòng i, cột 0, xóa dòng, ghi mới
                    buf.write(f'\033[{i+1};1H\033[2K{new}')
            sys.stdout.write(buf.getvalue())
            sys.stdout.flush()
            _prev_lines = list(new_lines)

        def _render_to_lines():
            """Render lockscreen vào list dòng thay vì stdout."""
            cap    = max(40, terminal_width())
            div    = ACCENT + '─' * cap + Style.RESET_ALL
            lc_map = {'none': Fore.WHITE, 'one': ACCENT, 'all': Fore.GREEN}

            from vox_player import get_mpv_property
            from vox_state import is_downloaded as _isdl
            pos = get_mpv_property('time-pos')
            dur = get_mpv_property('duration')
            vol = get_mpv_property('volume')

            icon    = '⏸' if st.is_paused else '▶'
            pct     = int((pos / dur) * 100) if dur and dur > 0 and pos else 0
            vol_val = int(vol) if vol else st.volume_level
            bar     = make_progress_bar(pos or 0, dur or 1, max(16, cap - 36))
            lc      = lc_map.get(st.loop_mode, Fore.WHITE)
            dl_tag  = f' {Fore.GREEN}[DL]{Style.RESET_ALL}' if (
                st.current_track and _isdl(st.current_track.get('id', ''))) else ''

            lines = ['', div,
                     f'  {ACCENT}♫  {Style.BRIGHT}NOW PLAYING{Style.RESET_ALL}',
                     div, '']

            if not st.current_track:
                lines += [f'  {Fore.YELLOW}⚠  Không có bài nào đang phát.', '',
                          div, f'  {Fore.WHITE}[Enter] Thoát']
                return lines

            title = truncate(st.current_track.get('title', '?'), cap - 4)
            lines.append(f'  {Fore.YELLOW}{Style.BRIGHT}{title}{Style.RESET_ALL}{dl_tag}')

            if st.last_active_source == 'playlist' and st.last_viewed_playlist_name:
                lines.append(f'  {MUTED}Playlist:{Style.RESET_ALL} {Fore.YELLOW}{st.last_viewed_playlist_name}')
            elif st.last_active_source == 'feed':
                lines.append(f'  {MUTED}Nguồn:{Style.RESET_ALL} {Fore.YELLOW}feed')
            elif st.last_active_source == 'library':
                lines.append(f'  {MUTED}Nguồn:{Style.RESET_ALL} {Fore.YELLOW}thư viện')

            lines.append(f'  {MUTED}https://youtu.be/{st.current_track.get("id", "")}{Style.RESET_ALL}')
            lines.append('')
            lines.append(f'  {icon}  {ACCENT}{bar}{Fore.WHITE}  {format_time(pos)} / {format_time(dur)}  {MUTED}({pct}%){Style.RESET_ALL}')
            lines.append('')
            lines.append(f'  {MUTED}Loop:{Style.RESET_ALL} {lc}{st.loop_mode.upper()}{Fore.RESET}   '
                         f'{MUTED}Shuffle:{Style.RESET_ALL} {Fore.CYAN}{"ON" if st.shuffle_mode else "OFF"}{Fore.RESET}   '
                         f'{MUTED}Vol:{Style.RESET_ALL} {Fore.CYAN}{vol_val}%   '
                         f'{MUTED}Queue:{Style.RESET_ALL} {Fore.YELLOW}{len(st.music_queue)} bài')

            try:
                import core as _core
                _ts = _core.timer_status()
                if _ts:
                    lines.append(f'  {MUTED}{_ts}{Style.RESET_ALL}')
            except Exception:
                pass

            lines.append('')
            lines.append(div)
            lines.append(f'  {ACCENT}[s]{Fore.WHITE}Stop   '
                         f'{ACCENT}[p]{Fore.WHITE}Pause   '
                         f'{ACCENT}[b]{Fore.WHITE}Next   '
                         f'{ACCENT}[v]{Fore.WHITE}Prev   '
                         f'{ACCENT}[m/n]{Fore.WHITE}±10s   '
                         f'{ACCENT}[l/k]{Fore.WHITE}Vol±   '
                         f'{ACCENT}[o]{Fore.WHITE}Loop   '
                         f'{ACCENT}[Enter]{Fore.WHITE}Thoát')
            return lines

        try:
            old = termios.tcgetattr(fd)
            tty.setcbreak(fd)
            # Clear lần đầu
            sys.stdout.write('\033[2J\033[H')
            sys.stdout.flush()
            while True:
                _flush_frame(_render_to_lines())
                _resize_flag[0] = False
                deadline = time.time() + 1.0
                while time.time() < deadline:
                    if _resize_flag[0]:
                        # Resize: reset buffer để redraw toàn bộ
                        _prev_lines = []
                        sys.stdout.write('\033[2J')
                        sys.stdout.flush()
                        break
                    if select.select([sys.stdin], [], [], 0.2)[0]:
                        ch = sys.stdin.read(1)
                        if ch == '\x1b':
                            if select.select([sys.stdin], [], [], 0.05)[0]:
                                seq = sys.stdin.read(2)
                                ch  = 'm' if seq == '[C' else ('b' if seq == '[D' else ch)
                        if _handle(ch.lower()):
                            raise StopIteration
                        break
        except StopIteration:
            pass
        finally:
            signal.signal(signal.SIGWINCH, old_sigwinch)
            if old:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
            if hide_cursor:
                sys.stdout.write('\033[?25h')
            sys.stdout.write('\033[?1049l')
            sys.stdout.flush()

# ──────────────────────────────────────────────────────────────
#  Fuzzy match tên bài / playlist
# ──────────────────────────────────────────────────────────────
def fuzzy_find_in_playlist(query, tracks):
    if not tracks:
        return None, None
    titles = [t.get('title', '') for t in tracks]
    if HAS_FUZZ:
        best_title, score = fuzz_process.extractOne(query, titles)
        if score < 40:
            return None, None
        idx = titles.index(best_title)
    else:
        query_words = set(query.lower().split())
        scores = [len(query_words & set(t.lower().split())) for t in titles]
        best_score = max(scores)
        if best_score == 0:
            return None, None
        idx = scores.index(best_score)
    return idx, tracks[idx]

def fuzzy_find_playlist_name(query: str, pl_names: list, threshold: int = 55) -> "str | None":
    if not pl_names:
        return None
    for name in pl_names:
        if name.lower() == query.lower():
            return name
    if HAS_FUZZ:
        best, score = fuzz_process.extractOne(query, pl_names)
        return best if score >= threshold else None
    query_words = set(query.lower().split())
    best_name, best_score = None, 0
    for name in pl_names:
        s = len(query_words & set(name.lower().split()))
        if s > best_score:
            best_score, best_name = s, name
    return best_name if best_score > 0 else None

def parse_indices(token):
    parts = [p.strip() for p in token.split(',')]
    if all(p.isdigit() for p in parts):
        return [int(p) for p in parts]
    return []

# ──────────────────────────────────────────────────────────────
#  Fuzzy Command Parser
# ──────────────────────────────────────────────────────────────
import re

_CMD_TREE = {
    'exit':      ['quit', 'exitt'],
    'set':       ['sett', 'config', 'cfg', 'setting'],
    'help':      ['halp', 'hlep'],
    'cls':       ['clear'],
    'stop':      ['stp'],
    'pause':     ['pausa', 'pse'],
    'resume':    ['resum', 'resme'],
    'next':      ['nxt', 'nect'],
    'prev':      ['previous', 'prv', 'pre', 'back'],
    'loop':      ['lop', 'lopo'],
    'shuffle':   ['sf', 'shuffl', 'shufle', 'shffle'],
    'np':        ['nowplaying', 'nw', 'nwp'],
    'ls':        ['lockscreen', 'lock', 'lckscr'],
    'history':   ['hist', 'histry', 'histori'],
    'queue':     ['que', 'queu', 'qeue'],
    'playlists': ['pls', 'playlist', 'playlst'],
    'search':    ['srch', 'serach', 'sarch'],
    'vol':       ['volume', 'voume', 'vlm'],
    'seek':      ['sek', 'seeck'],
    'mkpl':      ['makepl', 'mkplaylist', 'newpl', 'make'],
    'view':      ['veiw', 'vew'],
    'rename':    ['ren', 'rname'],
    'add':       ['ad', 'addd'],
    'remove':    ['rem', 'remov', 'rm'],
    'swap':      ['sp', 'swp', 'swapp'],
    'dl':        ['download', 'dwnld', 'dlpl'],
    'page':      ['pg', 'pag'],
    'timer':     ['timr', 'tmer', 'alarm'],
    'recommend': {
        '_aliases': ['rec', 'rcm', 'recom', 'recomm'],
        '_subs': {
            'refresh': ['refesh', 'refres', 'refreesh', 'rfresh', 'rf'],
        }
    },
    'play': {
        '_aliases': ['paly', 'plaay', 'playy', 'pla'],
        '_subs': {
            'pl':      ['playlist', 'playl', 'plist'],
            'feed':    ['fed', 'feeed', 'fedd'],
            'queue':   ['que', 'queu', 'qeue'],
        }
    },
    'feed': {
        '_aliases': ['feeed', 'fed', 'fedd', 'fee'],
        '_subs': {
            'refresh': ['refesh', 'refres', 'refreesh', 'rfresh', 'ref'],
        }
    },
    'clear': {
        '_aliases': ['clr', 'cls', 'clar'],
        '_subs': {
            'queue':    ['que', 'queu', 'qeue'],
            'all data': ['alldata', 'all-data'],
        }
    },
}

_FUZZY_THRESHOLD = 65

def _fuzzy_score(a: str, b: str) -> int:
    if HAS_FUZZ:
        from thefuzz import fuzz
        return fuzz.ratio(a, b)
    if a == b: return 100
    if not a or not b: return 0
    la, lb = len(a), len(b)
    match_dist = max(la, lb) // 2 - 1
    a_matches = [False] * la
    b_matches = [False] * lb
    matches = 0
    for i in range(la):
        lo = max(0, i - match_dist)
        hi = min(i + match_dist + 1, lb)
        for j in range(lo, hi):
            if not b_matches[j] and a[i] == b[j]:
                a_matches[i] = b_matches[j] = True
                matches += 1
                break
    if matches == 0: return 0
    t = sum(a[i] != b[j]
            for i, j in zip(
                [i for i in range(la) if a_matches[i]],
                [j for j in range(lb) if b_matches[j]]
            )) / 2
    jaro = (matches/la + matches/lb + (matches-t)/matches) / 3
    prefix = sum(1 for k in range(min(4, la, lb)) if a[k] == b[k])
    score  = jaro + prefix * 0.1 * (1 - jaro)
    return int(score * 100)

def _best_match(token: str, candidates: list) -> "tuple[str | None, int]":
    token = token.lower()
    best_c, best_s = None, 0
    for c in candidates:
        s = _fuzzy_score(token, c.lower())
        if s > best_s:
            best_s, best_c = s, c
    return best_c, best_s

def fuzzy_parse(line: str) -> str:
    if not line.strip():
        return line
    line = re.sub(r'^(?:rm|remove)\s*pl(?:aylist)?\s+', 'remove pl ', line.strip(), flags=re.IGNORECASE)
    line = re.sub(r'^(?:mk|make)\s+pl(?:aylist)?\s+',   'mkpl ',     line.strip(), flags=re.IGNORECASE)
    line = re.sub(r'^(?:dl|download)\s*pl(?:aylist)?\s+','dl pl ',    line.strip(), flags=re.IGNORECASE)
    line = re.sub(r'^playpl\s+',                        'play pl ',  line.strip(), flags=re.IGNORECASE)
    line = re.sub(r'^l(?:ock)?\s*s(?:creen)?$',         'ls',        line.strip(), flags=re.IGNORECASE)
    line = re.sub(r'^live\s+n(?:ow)?\s*p(?:laying)?$',  'ls',        line.strip(), flags=re.IGNORECASE)

    parts   = line.strip().split(maxsplit=1)
    raw_cmd = parts[0].lower()
    rest    = parts[1] if len(parts) > 1 else ""

    all_canonicals = {}
    for canonical, val in _CMD_TREE.items():
        aliases = val.get('_aliases', val) if isinstance(val, dict) else val
        all_canonicals[canonical] = canonical
        for a in (aliases if isinstance(aliases, list) else []):
            all_canonicals[a] = canonical

    if raw_cmd in all_canonicals:
        matched_cmd = all_canonicals[raw_cmd]
    else:
        alias_pool = {}
        for canonical, val in _CMD_TREE.items():
            aliases = val.get('_aliases', val) if isinstance(val, dict) else val
            for a in (aliases if isinstance(aliases, list) else []):
                alias_pool[a] = canonical
        all_pool = list(_CMD_TREE.keys()) + list(alias_pool.keys())
        best, score = _best_match(raw_cmd, all_pool)
        if score < _FUZZY_THRESHOLD or best is None:
            return line
        matched_cmd = alias_pool.get(best, best)

    node = _CMD_TREE.get(matched_cmd)
    if not isinstance(node, dict) or not rest:
        return (matched_cmd + " " + rest).strip()

    subs = node.get('_subs', {})
    if not subs:
        return (matched_cmd + " " + rest).strip()

    rest_parts = rest.split(maxsplit=1)
    raw_sub    = rest_parts[0].lower()
    sub_rest   = rest_parts[1] if len(rest_parts) > 1 else ""

    sub_pool = {}
    for sub_canonical, sub_aliases in subs.items():
        sub_pool[sub_canonical] = sub_canonical
        for a in sub_aliases:
            sub_pool[a] = sub_canonical

    if raw_sub in sub_pool:
        return f"{matched_cmd} {sub_pool[raw_sub]} {sub_rest}".strip()

    best_sub, sub_score = _best_match(raw_sub, list(sub_pool.keys()))
    if sub_score >= _FUZZY_THRESHOLD and best_sub:
        return f"{matched_cmd} {sub_pool[best_sub]} {sub_rest}".strip()

    return (matched_cmd + " " + rest).strip()