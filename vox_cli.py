#Bản mới nhất

"""
vox_cli.py — Entry point cho chế độ CLI và main loop
──────────────────────────────────────────────────────
Trách nhiệm của file này:
  • Khởi động ứng dụng (cleanup, load config, show header)
  • Vòng lặp đọc lệnh từ stdin
  • Xử lý chuỗi lệnh `&&`
  • Phím tắt một ký tự (s / p / n / ?)
  • Fuzzy-parse chuẩn hóa lệnh
  • Gọi vox_parser.dispatch() để thực thi

Không chứa bất kỳ logic nghiệp vụ nào — mọi thứ đó ở core.py.

Cách chạy:
  python vox_cli.py
  python -m vox_cli
"""

import sys
import threading
import atexit

try:
    import readline
except ImportError:
    pass

import vox_state as st
from vox_state import Fore, load_config
from vox_ui import show_header, get_prompt_str, fuzzy_parse
from vox_player import (
    auto_next_worker, stop_music,
    cleanup_orphaned_mpv, _cleanup_mpv_ipc_socket,
)
from vox_ui import progress_worker
import vox_parser

# Đăng ký dọn dẹp khi thoát
atexit.register(stop_music)
atexit.register(_cleanup_mpv_ipc_socket)


def _handle_shortcut(lw: str) -> "str | None":
    """
    Chuyển đổi phím tắt một ký tự thành lệnh đầy đủ.
    Trả về chuỗi lệnh, hoặc None nếu đã xử lý tại chỗ (warn, v.v.).
    """
    if lw == 's':
        return 'stop'
    if lw == 'p':
        return 'resume' if st.is_paused else 'pause'
    if lw == 'n':
        return 'next'
    if lw in ('?', 'h'):
        return 'help'
    if lw == 'l':
        from vox_ui import warn
        warn("Dùng: loop 0/1/2")
        return None   # đã xử lý xong, không dispatch
    return lw         # không phải phím tắt, trả nguyên


def _read_line() -> "str | None":
    """
    Đọc một dòng lệnh từ stdin.
    Trả về None nếu EOF.
    Arrow up/down navigate lịch sử lệnh (readline).
    """
    if not st.prompt_needed:
        try:
            raw = input()
        except EOFError:
            return None
        st.prompt_needed = True
        return raw.strip()
    st.prompt_needed = False
    try:
        raw = input("\r" + get_prompt_str())
    except EOFError:
        return None
    st.prompt_needed = True
    return raw.strip()


def main():
    """Vòng lặp chính của CLI VOX."""
    cleanup_orphaned_mpv()
    config = load_config()
    st.volume_level = config.get("volume", 100)

    show_header(config)
    print(f"  {Fore.WHITE}Gõ {Fore.CYAN}?{Fore.WHITE} để xem danh sách lệnh.\n")

    # Khởi động các worker chạy nền
    threading.Thread(target=auto_next_worker, args=(config,), daemon=True).start()
    threading.Thread(target=progress_worker,  daemon=True).start()

    while st.is_running:
        try:
            # ── Lấy lệnh kế tiếp ─────────────────────────────
            if st._cmd_buffer:
                # Còn lệnh từ chuỗi &&
                line = st._cmd_buffer.popleft()
                st.prompt_needed = False
            else:
                line = _read_line()
                if line is None:        # EOF
                    break
                if not line:
                    continue

                # Tách chuỗi && thành nhiều lệnh
                if '&&' in line:
                    parts = [p.strip() for p in line.split('&&') if p.strip()]
                    if len(parts) > 1:
                        line = parts[0]
                        st._cmd_buffer.extend(parts[1:])

            if not line:
                continue

            # ── Chuẩn hóa phím tắt & fuzzy-parse ─────────────
            normalized = _handle_shortcut(line.lower())
            if normalized is None:
                # Phím tắt đã tự xử lý (ví dụ: warn cho 'l')
                continue
            if normalized == line.lower() and len(line) > 1:
                # Không phải phím tắt → fuzzy-parse
                line = fuzzy_parse(line)
            else:
                line = normalized

            # ── Dispatch ──────────────────────────────────────
            result = vox_parser.dispatch(line, config)
            if result == "exit":
                break

        except KeyboardInterrupt:
            print()
            st.is_running = False
            stop_music()
            break
        except Exception as e:
            from vox_ui import error
            error(f"Lỗi không xác định: {e}")
            st.prompt_needed = True


if __name__ == "__main__":
    main()