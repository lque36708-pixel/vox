"""
suggest.py — Music Suggestion Engine  v2
─────────────────────────────────────────
Thuật toán chọn seed thông minh hơn: không chỉ "5 bài nghe nhiều nhất".

  Seed được chọn theo 3 nhóm song song:
  ┌──────────────────────────────────────────────────────────┐
  │  RECENT   (3 seed) — bài nghe gần nhất, không trùng     │
  │  FREQUENT (3 seed) — top score có time-decay, không      │
  │                       trùng recent                        │
  │  EXPLORE  (1 seed) — chọn ngẫu nhiên ngoài 2 nhóm trên  │
  │                       để khám phá vùng nghe chưa quen    │
  └──────────────────────────────────────────────────────────┘

  Time-decay: mỗi lần nghe đóng góp score = 2^(-age_ngày / 30)
  → Bài nghe tuần trước có trọng số ~4× bài nghe 2 tháng trước,
    dù cả hai chỉ nghe 1 lần. Tránh feed bị dominate bởi bài
    nghe vặt cách đây cả năm.

  Quota mỗi seed: BẰNG NHAU — không để 1 bài nghe 50 lần
  chiếm hết pool, giúp kết quả đa dạng hơn.

  Lọc: trùng, đã nghe, đã có playlist, < 1 phút, > 15 phút.
"""

import os, json, time, math, random, argparse

def _ensure(lib):
    try: __import__(lib.replace('-', '_'))
    except ImportError:
        print(f"  [suggest] Installing {lib}...")
        os.system(f'pip install {lib} -q')

_ensure('yt-dlp')
_ensure('colorama')

from colorama import init, Fore
from yt_dlp import YoutubeDL
init(autoreset=True)


class _NullLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass

BASE_DIR        = os.path.dirname(os.path.abspath(__file__))
DATA_DIR        = os.path.join(BASE_DIR, "data")
HISTORY_FILE    = os.path.join(DATA_DIR, "history.json")
PLAYLIST_FILE   = os.path.join(DATA_DIR, "playlists.json")
SUGGESTION_FILE = os.path.join(DATA_DIR, "suggestion.json")

MIN_HISTORY = 5      # unique bài tối thiểu
MIX_FETCH   = 35     # bài fetch từ mỗi mix
DECAY_DAYS  = 30.0   # half-life: score giảm 50% sau 30 ngày

# ──────────────────────────────────────────────────────────────
def _load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, 'r', encoding='utf-8') as f:
        try:    return json.load(f)
        except: return default

def _save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

# ──────────────────────────────────────────────────────────────
def _parse_ts(s) -> float:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(str(s), fmt))
        except Exception:
            pass
    return 0.0


def analyze_history(history: list) -> dict:
    """
    Phân tích history, chọn seeds theo 3 chiến lược.
    Returns dict: unique_count, seeds, seed_info, known_ids
    """
    now    = time.time()
    scores = {}
    meta   = {}

    for entry in history:
        vid = entry.get('id')
        if not vid:
            continue
        ts    = _parse_ts(entry.get('played_at', ''))
        age_d = (now - ts) / 86400 if ts > 0 else 180
        # exponential decay
        scores[vid] = scores.get(vid, 0.0) + math.pow(2.0, -age_d / DECAY_DAYS)

        prev = meta[vid]['last_ts'] if vid in meta else 0
        if ts >= prev:
            meta[vid] = {'title': entry.get('title', '?'), 'last_ts': ts}

    unique_ids = list(scores.keys())
    n = len(unique_ids)

    if n < MIN_HISTORY:
        return {'unique_count': n, 'seeds': [], 'seed_info': {},
                'known_ids': set(unique_ids)}

    # Nhóm 1 — RECENT: 3 bài nghe gần nhất
    by_recency = sorted(unique_ids,
                        key=lambda i: meta[i]['last_ts'], reverse=True)
    recent = by_recency[:3]

    # Nhóm 2 — FREQUENT: top decay-score, loại trừ recent
    recent_set = set(recent)
    by_score   = sorted([i for i in unique_ids if i not in recent_set],
                        key=lambda i: scores[i], reverse=True)
    frequent   = by_score[:3]

    # Nhóm 3 — EXPLORE: 1 bài ngẫu nhiên từ phần còn lại
    used    = recent_set | set(frequent)
    rest    = [i for i in unique_ids if i not in used]
    explore = random.sample(rest, 1) if rest else []

    seeds = recent + frequent + explore

    seed_info = {}
    for sid, reason in ([(s, 'recent') for s in recent] +
                        [(s, 'frequent') for s in frequent] +
                        [(s, 'explore') for s in explore]):
        seed_info[sid] = {'title': meta[sid]['title'],
                          'score': round(scores[sid], 2),
                          'reason': reason}

    return {'unique_count': n, 'seeds': seeds,
            'seed_info': seed_info, 'known_ids': set(unique_ids)}


def _playlist_ids(playlists: dict) -> set:
    ids = set()
    for tracks in playlists.values():
        for t in tracks:
            if t.get('id'): ids.add(t['id'])
    return ids

# ──────────────────────────────────────────────────────────────
def _fetch_mix(seed_id: str, n: int = MIX_FETCH) -> list:
    url  = f"https://www.youtube.com/watch?v={seed_id}&list=RD{seed_id}"
    opts = {'quiet': True, 'no_warnings': True,
            'extract_flat': True, 'playlistend': n,
            'logger': _NullLogger()}
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            out  = []
            for e in (info.get('entries') or []):
                vid = e.get('id') or e.get('url', '').split('v=')[-1]
                ttl = e.get('title', '')
                dur = e.get('duration')
                if vid and ttl and ttl not in ('[Private video]', '[Deleted video]'):
                    out.append({'id': vid, 'title': ttl, 'duration': dur})
            return out
    except Exception:
        return []


def _fetch_fallback(seed_id: str, n: int = 10) -> list:
    opts = {'quiet': True, 'no_warnings': True, 'extract_flat': True,
            'logger': _NullLogger()}
    try:
        with YoutubeDL(opts) as ydl:
            info  = ydl.extract_info(
                f"https://www.youtube.com/watch?v={seed_id}", download=False)
            title = info.get('title', '')
            if not title: return []
            res = ydl.extract_info(f"ytsearch{n}:{title}", download=False)
            return [{'id': e.get('id'), 'title': e.get('title', ''),
                     'duration': e.get('duration')}
                    for e in (res.get('entries') or []) if e.get('id')]
    except Exception:
        return []


def _filter(candidates: list, known_ids: set) -> list:
    seen, out = set(), []
    for t in candidates:
        vid = t.get('id')
        if not vid or vid in known_ids or vid in seen:
            continue
        dur = t.get('duration')
        if dur is not None and (dur < 60 or dur > 900):
            continue
        seen.add(vid)
        out.append(t)
    return out

# ──────────────────────────────────────────────────────────────
def build_suggestions(history_path=HISTORY_FILE, playlist_path=PLAYLIST_FILE,
                      target_count=25, verbose=False):
    history   = _load(history_path,  [])
    playlists = _load(playlist_path, {})
    analysis  = analyze_history(history)

    if analysis['unique_count'] < MIN_HISTORY:
        return [], (f"Chưa đủ dữ liệu. Cần nghe ít nhất {MIN_HISTORY} bài khác nhau "
                    f"(hiện có {analysis['unique_count']}).")

    known = analysis['known_ids'] | _playlist_ids(playlists)

    if verbose:
        clr = {'recent': Fore.GREEN, 'frequent': Fore.YELLOW, 'explore': Fore.MAGENTA}
        print(f"\n{Fore.CYAN}  Seeds ({len(analysis['seeds'])}):")
        for sid in analysis['seeds']:
            info = analysis['seed_info'][sid]
            c    = clr.get(info['reason'], Fore.WHITE)
            print(f"    {c}[{info['reason']:8s}]{Fore.WHITE}"
                  f"  score={info['score']:.2f}  {info['title'][:50]}")
        print()

    pool = []
    for sid in analysis['seeds']:
        batch = _fetch_mix(sid, n=MIX_FETCH)
        if len(batch) < 5:
            batch = _fetch_fallback(sid, n=MIX_FETCH)
        pool.extend(batch)
        if verbose:
            print(f"    {Fore.WHITE}← {len(batch):3d} bài  {analysis['seed_info'][sid]['title'][:40]}")
        time.sleep(0.4)

    candidates = _filter(pool, known)
    random.shuffle(candidates)
    result = candidates[:target_count]

    if not result:
        return [], "Không lấy được bài nào từ YouTube."
    return result, None


def _write(tracks, path=SUGGESTION_FILE):
    _save(path, {"generated_at": time.strftime("%Y-%m-%d %H:%M"),
                 "count": len(tracks), "tracks": tracks})

# ──────────────────────────────────────────────────────────────
def run(count=25, dry_run=False, verbose=False,
        history_path=HISTORY_FILE, playlist_path=PLAYLIST_FILE,
        output_path=SUGGESTION_FILE):
    tracks, err = build_suggestions(
        history_path=history_path, playlist_path=playlist_path,
        target_count=count, verbose=verbose)

    if err or not tracks:
        return [], err

    if dry_run:
        print(f"\n{Fore.CYAN}  ── Dry run ({len(tracks)} bài) ──────────────")
        for i, t in enumerate(tracks, 1):
            dur = t.get('duration')
            ds  = f"  [{dur//60:02d}:{dur%60:02d}]" if dur else ""
            print(f"  {Fore.YELLOW}{i:02d}. {Fore.WHITE}{t['title'][:55]}{ds}")
        print()
    else:
        _write(tracks, output_path)

    return tracks, None

# ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Tạo feed gợi ý nhạc.")
    ap.add_argument('--count',    type=int, default=25)
    ap.add_argument('--dry-run',  action='store_true')
    ap.add_argument('--verbose',  action='store_true')
    ap.add_argument('--history',   default=HISTORY_FILE)
    ap.add_argument('--playlists', default=PLAYLIST_FILE)
    ap.add_argument('--output',    default=SUGGESTION_FILE)
    args = ap.parse_args()

    tracks, err = run(count=args.count, dry_run=args.dry_run, verbose=args.verbose,
                      history_path=args.history, playlist_path=args.playlists,
                      output_path=args.output)
    if err:
        print(f"\n{Fore.YELLOW}  ⚠  {err}")
    elif tracks:
        print(f"\n{Fore.GREEN}  ✔  Xong — {len(tracks)} bài.")
