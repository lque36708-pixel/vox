"""
vox_player.py — Engine phát nhạc: mpv IPC, play_engine, stop, next, prev,
                search YouTube, resolve_track, auto_next_worker
"""
import os
import sys
import json
import socket
import shutil
import random
import subprocess
import threading

import vox_state as st
from vox_state import (
    Fore, Style, YoutubeDL,
    MPV_SOCKET, MPV_DIR_PATH, CREATE_NO_WINDOW,
    get_play_url, add_to_history, is_downloaded, _play_history,
)

# ──────────────────────────────────────────────────────────────
#  MPV IPC
# ──────────────────────────────────────────────────────────────
def send_mpv_command(command):
    try:
        payload = (json.dumps(command) + '\n').encode()
        if os.name == 'nt':
            import _winapi
            try:
                handle = _winapi.CreateFile(
                    MPV_SOCKET,
                    _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                    0, _winapi.NULL, _winapi.OPEN_EXISTING, 0, _winapi.NULL
                )
                _winapi.WriteFile(handle, payload)
                res_data, _ = _winapi.ReadFile(handle, 4096)
                _winapi.CloseHandle(handle)
                for line in res_data.decode().strip().split('\n'):
                    msg = json.loads(line)
                    if "data" in msg or "error" in msg:
                        return msg
                return None
            except Exception:
                return None
        else:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect(MPV_SOCKET)
                s.sendall(payload)
                response = s.recv(4096).decode()
                return json.loads(response.split('\n')[0])
    except Exception:
        return None

def get_mpv_property(prop):
    res = send_mpv_command({"command": ["get_property", prop]})
    if isinstance(res, dict) and res.get("error") == "success":
        return res.get("data")
    return None

def set_mpv_volume(vol):
    send_mpv_command({"command": ["set_property", "volume", max(0, min(130, vol))]})

# ──────────────────────────────────────────────────────────────
#  Cleanup socket
# ──────────────────────────────────────────────────────────────
def _cleanup_mpv_ipc_socket():
    if os.name != 'nt':
        try:
            from pathlib import Path
            p = Path(MPV_SOCKET)
            if p.exists() and p.is_socket():
                p.unlink(missing_ok=True)
        except Exception:
            pass

def cleanup_orphaned_mpv():
    if os.name == 'nt':
        if shutil.which('taskkill'):
            subprocess.run(['taskkill', '/F', '/IM', 'mpv.exe'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        for cmd in (['pkill', '-x', 'mpv'], ['killall', 'mpv']):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                break

# ──────────────────────────────────────────────────────────────
#  Tìm kiếm YouTube
# ──────────────────────────────────────────────────────────────
def search_yt(query, limit=6):
    from vox_ui import error
    ydl_opts = {'quiet': True, 'no_warnings': True, 'extract_flat': True}
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
            return info.get('entries', [])
    except Exception as e:
        error(f"Lỗi tìm kiếm: {e}")
        return []

# ──────────────────────────────────────────────────────────────
#  Engine phát nhạc
# ──────────────────────────────────────────────────────────────
def _find_mpv_executable() -> str:
    from pathlib import Path
    candidates = []
    if os.name == 'nt':
        candidates += [MPV_DIR_PATH / 'mpv.exe', MPV_DIR_PATH / 'mpv.com']
    else:
        candidates.append(MPV_DIR_PATH / 'mpv')
    for c in candidates:
        try:
            if c.exists():
                return str(c)
        except Exception:
            pass
    return shutil.which('mpv') or shutil.which('mpv.exe') or ('mpv.exe' if os.name == 'nt' else 'mpv')


def play_engine(video_list, config, force_video=False, keep_queue=False):
    from vox_ui import clear_line, error
    from pathlib import Path

    if not video_list:
        return

    st.video_enabled = force_video
    if len(video_list) > 1:
        st.music_queue = list(video_list[1:])
    elif not keep_queue:
        # 1 bài duy nhất và không giữ queue → clear queue cũ
        st.music_queue = []

    item = video_list[0]
    stop_music(silent=True)

    st.current_track = item
    st.is_paused     = False
    url              = get_play_url(item)
    add_to_history(item)

    clear_line()
    mode_tag = f"{Fore.MAGENTA}[VIDEO]" if st.video_enabled else f"{Fore.RED}♫"
    print(f"  {mode_tag} {Fore.WHITE}{Style.BRIGHT}Đang phát: {Fore.YELLOW}{item.get('title','?')}")
    sys.stdout.flush()
    st.prompt_needed = True

    qual    = config.get('quality', '720')
    mpv_exe = _find_mpv_executable()

    if os.name != 'nt':
        try:
            p = Path(MPV_SOCKET)
            if p.exists():
                p.unlink(missing_ok=True)
        except Exception:
            pass

    cmd = [
        mpv_exe, url,
        f"--ytdl-format=bestvideo[height<={qual}]+bestaudio/best",
        f"--input-ipc-server={MPV_SOCKET}",
        f"--volume={st.volume_level}",
        "--no-terminal",
    ]
    if not st.video_enabled:
        cmd += ["--no-video", "--force-window=no"]
    else:
        cmd += ["--geometry=50%:50%", "--autofit=800x450"]

    try:
        flags = CREATE_NO_WINDOW if (not st.video_enabled and os.name == 'nt') else 0
        st.current_process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        if os.name == 'nt' and st.h_job:
            try:
                import ctypes
                ctypes.windll.kernel32.AssignProcessToJobObject(
                    st.h_job, int(st.current_process._handle))
            except Exception:
                pass
    except FileNotFoundError:
        error("Không tìm thấy mpv. Hãy cài mpv và thêm vào PATH.")
    except Exception as e:
        error(f"Lỗi mpv: {e}")


def stop_music(silent=False):
    from vox_ui import set_terminal_title
    if st.current_process:
        try:
            st.current_process.terminate()
            st.current_process.wait(timeout=0.5)
        except Exception:
            try:
                st.current_process.kill()
            except Exception:
                pass
    st.current_process = None
    _cleanup_mpv_ipc_socket()
    if not silent:
        st.current_track = None
        set_terminal_title("♫ VOX")


def next_track(config):
    if st.current_track:
        _play_history.append(st.current_track)
        if len(_play_history) > 50:
            _play_history.pop(0)

    if st.loop_mode == "one" and st.current_track:
        play_engine([st.current_track], config, force_video=st.video_enabled, keep_queue=True)
    elif st.music_queue:
        if st.shuffle_mode:
            idx       = random.randrange(len(st.music_queue))
            next_item = st.music_queue.pop(idx)
        else:
            next_item = st.music_queue.pop(0)
        if st.loop_mode == "all" and st.current_track:
            st.music_queue.append(st.current_track)
        play_engine([next_item], config, force_video=st.video_enabled, keep_queue=True)
    elif st.loop_mode == "all" and st.current_track:
        play_engine([st.current_track], config, force_video=st.video_enabled, keep_queue=True)
    else:
        stop_music()
        from vox_ui import warn
        warn("Hết danh sách chờ.")
        st.prompt_needed = True


def prev_track(config):
    from vox_ui import warn
    if not _play_history:
        warn("Không có bài nào trước đó.")
        return
    prev = _play_history.pop()
    if st.current_track:
        st.music_queue.insert(0, st.current_track)
    play_engine([prev], config, force_video=st.video_enabled, keep_queue=True)


def auto_next_worker(config):
    while st.is_running:
        if st.current_process and st.current_process.poll() is not None:
            import time; time.sleep(1)
            if st.is_running:
                next_track(config)
        import time; time.sleep(1)

# ──────────────────────────────────────────────────────────────
#  Resolve track (helper dùng chung)
# ──────────────────────────────────────────────────────────────
def resolve_track(target_raw, auto_confirm=False):
    """Trả về dict track hoặc None dựa trên target_raw (this / số / tên)."""
    from vox_ui import warn, ask_confirm, truncate

    if target_raw.lower() == "this":
        return st.current_track

    if target_raw.isdigit():
        idx = int(target_raw) - 1
        # Luôn dùng last_active_list — đây là danh sách đang hiển thị
        # (search / feed / rec / playlist / library / queue)
        source = st.last_active_list
        if source and 0 <= idx < len(source):
            return source[idx]
        warn("Số thứ tự không hợp lệ.")
        return None

    print(f"  {Fore.CYAN}🔍 Đang tìm: {Fore.WHITE}{target_raw}")
    res = search_yt(target_raw, limit=1)
    if not res:
        return None
    candidate = res[0]
    if auto_confirm or ask_confirm(f"Tìm thấy: '{truncate(candidate['title'], 45)}'. Xác nhận?"):
        return candidate
    return None