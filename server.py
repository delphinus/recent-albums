"""最近追加したアルバムを、追加日・再生回数付きで iPhone に見せる Web アプリ。

    python3 server.py [--port 8765] [--days 365] [--interval 3600]

一覧のアルバムをタップすると shortcuts:// で iPhone のショートカット「アルバムを再生」を
呼び、iPhone の Music アプリで再生させる。Web ページから Music アプリを直接操作する手段は
無いため、この形にしている。

アルバムは album 名だけでまとめる。1 枚の中で albumArtist が曲ごとに違うアルバムもあり、
albumArtist を鍵に含めるとそれが複数枚に割れる。

DJ mix かどうかは、プレイリスト「DJ Mix」に曲が入っているか、アルバム名で判定する。
ライブラリには DJ mix を示す情報が無く、グループやコメントの欄は既に別の用途で使われているため。
プレイリストとは曲の persistentID で照らし合わせ、一部の曲だけが入っていれば「一部が mix」とする。
その mix の部分だけを入れたプレイリスト「<アルバム名> Mix」があれば、それを流す手段も出す。

一覧は --interval ごとに裏で取り直してファイルに置き、要求にはそれをすぐ返す。Music.app への
問い合わせは 3 秒ほど掛かり、たまにしか開かない使い方では要求時に取るとほぼ毎回待たされる。

検索とプレイリストの一覧のために、ライブラリ全体のアルバムとプレイリストも同じ間隔で取り直しておく。
アルバムやプレイリストを開いたときに曲の一覧を出せるよう、曲ごとの情報も一緒に持っておく。

シリーズは、アルバム名の番号より前の部分が同じアルバムが SERIES_MIN 枚以上あるものとみなす。
ライブラリにはシリーズを示す情報が無く、"Otographic Arts 029" のように名前に番号を振る形がほとんどのため。
"""

import argparse
import gzip
import json
import re
import subprocess
import threading
import time
import unicodedata
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import songs

HERE = Path(__file__).resolve().parent
CACHE_DIR = Path.home() / "Library/Caches/recent-albums"
# monthly_top.py が作った月ごとのランキング (YYYY-MM.json)
TOP_DIR = Path.home() / "Library/Application Support/recent-albums/top"
MONTH_RE = re.compile(r"\d{4}-\d{2}")
ART_SIZE = 320  # px。一覧の 96pt x 3 倍 = 288px を少し上回る大きさ
# アイコン。iPhone のホーム画面は SVG を使えないので PNG も置く。/favicon.ico は
# <link rel="icon"> を見ずに取りに来るブラウザ向けで、PNG を返しても表示される
ICONS = {
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/favicon.ico": ("apple-touch-icon.png", "image/png"),
}
# 複数の画面で共通に使うファイル。更新がすぐ反映されるよう、キャッシュさせない
ASSETS = {
    "/play.js": "text/javascript; charset=utf-8",
    "/table.js": "text/javascript; charset=utf-8",
    "/same.js": "text/javascript; charset=utf-8",
    "/pull.js": "text/javascript; charset=utf-8",
    "/table.css": "text/css; charset=utf-8",
}
# player/main.swift の playlistName
PLAYER_PLAYLIST = "recent-albums で再生中"
PID_RE = re.compile(r"[0-9A-F]{16}")
# アルバム名に mix が単語として入っていれば DJ mix とみなす。ただしシングル・EP と、
# "(Extended Mix)" や "(Bonus Mix Edition)" のような曲や版の名前に入っているものは除く
DJ_MIX_RE = re.compile(r"(?i)\b(mega)?mix\b|\bmixed by\b")
NOT_DJ_MIX_RE = re.compile(
    r"(?i) - (single|ep)$|\((extended|original|radio|club|rave|[^)]*remix|[^)]*edition)[^)]*\)"
)

# シリーズの番号。"#45" "5th" "Vol. 3" の 3 などを拾い、"R4" や "Trance4nations" の 4 は拾わない
SERIES_NUM_RE = re.compile(r"(?<![\w.])#?(\d+)(?:st|nd|rd|th)?\b")
# 番号の前に付く "Volume" "Episode" や区切りの記号は、シリーズ名に含めない
SERIES_TAIL_RE = re.compile(
    r"(?i)[\s,:\-–#(\[]*\b(?:vol(?:ume)?|episode|ep|pt|part|chapter|no|disc|cd)\.?[\s,:\-–#(\[]*$|[\s,:\-–#(\[]+$"
)
SERIES_MIN = 3

# Apple Music の日本のストアから入った曲は和名のジャンルが付く。英名に寄せて絞り込みを 1 つにする。
# ライブラリの表記はそのままで、表示だけを変える
GENRE_EN = {
    "ハードコア": "Hardcore",
    "トランス": "Trance",
    "ダンス": "Dance",
    "エレクトロニック": "Electronic",
    "テクノ": "Techno",
    "サウンドトラック": "Soundtrack",
    "アニメ": "Anime",
    "ゲーム": "Game",
    "ポップ": "Pop",
    "ロック": "Rock",
    "ハードロック": "Hard Rock",
    "オルタナティブ": "Alternative",
    "ブルース": "Blues",
    "ラップ": "Rap",
    "ヒップホップ": "Hip-Hop/Rap",
    "クラシック": "Classical",
    "イージーリスニング": "Easy Listening",
    "フュージョン": "Fusion",
    "オールディーズ": "Oldies",
    "ボーカル": "Vocal",
    "その他": "Other",
}

_snapshots: dict[int, dict] = {}
_lock = threading.Lock()
_library: dict | None = None
_library_lock = threading.Lock()
SEARCH_LIMIT = 100
# 画面に入った画像がまとめて要求されるので、osascript が同時に何本も走らないよう絞る
_art_sem = threading.Semaphore(2)


def fetch_tracks(days: int) -> dict:
    """{"tracks": [...], "djMixIds": [...], "playlists": [...]} を返す。

    普段は数秒で済むが、Mac が混んでいると 30 秒以上掛かることがあるので、長めに待つ。
    """
    out = subprocess.run(
        ["osascript", "-l", "JavaScript", str(HERE / "recent.js"), str(days)],
        capture_output=True, text=True, timeout=180, check=True,
    )
    return json.loads(out.stdout)


def fetch_playlists() -> list[dict]:
    # 初回は swift のコンパイルが入るので長めに待つ
    out = subprocess.run(
        ["swift", str(HERE / "playlists.swift")],
        capture_output=True, text=True, timeout=180, check=True,
    )
    # 曲を流すアプリが使うものは、流すたびに中身が変わるので一覧に出さない
    playlists = [p for p in json.loads(out.stdout) if p["name"] != PLAYER_PLAYLIST]
    playlists.sort(key=lambda p: (natural_key(p["folder"]), natural_key(p["name"])))
    return playlists


def natural_key(s: str) -> list:
    """数字を数として比べる並べ替えの鍵。"#11" "#16" "#112" の順になる。"""
    return [(0, int(x), "") if x.isdigit() else (1, 0, normalize(x)) for x in re.split(r"(\d+)", s) if x]


def dj_mix_kind(album: str, ts: list[dict], dj_mix_ids: set[str]) -> str | None:
    """"full" (DJ mix)、"part" (一部が mix)、None (DJ mix ではない) のどれかを返す。"""
    n = sum(t["persistentID"] in dj_mix_ids for t in ts)
    if n:
        return "full" if n == len(ts) else "part"
    return "full" if DJ_MIX_RE.search(album) and not NOT_DJ_MIX_RE.search(album) else None


def track_rows(tracks: list[dict]) -> list[dict]:
    """アルバムやプレイリストを開いたときに出す、曲ごとの情報。group_albums と同じく実体の無い項目は除く。"""
    return [{
        "pid": t["persistentID"],
        "name": t.get("name") or "",
        "artist": t.get("artist") or "",
        "album": t["album"],
        "disc": t.get("discNumber") or 0,
        "no": t.get("trackNumber") or 0,
        "duration": t["duration"],
        "plays": t.get("playedCount") or 0,
    } for t in tracks if t.get("album") and t.get("duration")]


def playlist_art(playlists: list[dict], tracks: list[dict], albums: list[dict]) -> None:
    """プレイリストのアイコンに使うアートワークを、含む曲のアルバムから選んで "artPids" に入れる。

    Music.app のスクリプトからはプレイリストに設定したアートワークを読めない (どれも 0 枚と返る) ので、
    Apple Music が設定の無いプレイリストに使うのと同じく、曲順で最初の 4 枚のアルバムのものを並べる。
    """
    album_of = {t["pid"]: t["album"] for t in tracks}
    art = {a["album"]: a["artPid"] for a in albums}
    for p in playlists:
        seen: dict[str, str] = {}
        for i in p.get("items", []):
            name = album_of.get(i)
            if name and name not in seen and name in art:
                seen[name] = art[name]
                if len(seen) == 4:
                    break
        p["artPids"] = list(seen.values())


def group_albums(tracks: list[dict], dj_mix_ids: set[str], playlists: set[str]) -> list[dict]:
    by_album: dict[str, list[dict]] = {}
    for t in tracks:
        # 一括取得には出るが個別には引けない (-1728) 実体の無い項目がある。
        # 名前もアルバム名も数字だけで、duration が null になっている
        if t.get("album") and t.get("duration"):
            by_album.setdefault(t["album"], []).append(t)

    albums = []
    for name, ts in by_album.items():
        ts.sort(key=lambda t: (t.get("discNumber") or 0, t.get("trackNumber") or 0))
        played = [t["playedDate"] for t in ts if t.get("playedDate")]
        kind = dj_mix_kind(name, ts, dj_mix_ids)
        artists = list(dict.fromkeys(t.get("albumArtist") or t.get("artist") or "" for t in ts))
        albums.append({
            "album": name,
            "artPid": ts[0]["persistentID"],
            "artist": " / ".join(a for a in artists if a),
            "genre": GENRE_EN.get(ts[0].get("genre") or "", ts[0].get("genre") or ""),
            "tracks": len(ts),
            "duration": sum(t.get("duration") or 0 for t in ts),
            "dateAdded": max(t["dateAdded"] for t in ts),
            # 先頭トラックの回数 = 頭から聴き始めた回数、最終トラック = 最後まで聴いた回数
            "playsStarted": ts[0].get("playedCount") or 0,
            "playsFinished": ts[-1].get("playedCount") or 0,
            "lastPlayed": max(played) if played else None,
            "djMix": kind,
            # 一部が mix のアルバムなら mix の部分、ゲスト回の放送のように全体が mix なら流したいパート
            "mixPlaylist": f"{name} Mix" if kind and f"{name} Mix" in playlists else None,
        })
    albums.sort(key=lambda a: a["dateAdded"], reverse=True)
    return albums


def series_key(album: str) -> tuple[str, int] | None:
    """アルバム名からシリーズ名と番号を取り出す。番号が無ければ None。"""
    name = re.sub(r"(?i) - (single|ep)$", "", album)
    m = SERIES_NUM_RE.search(name)
    if not m or m.start() == 0:
        return None
    # "Asot 893 - A State of Trance Episode 893" のように略称の後ろに正式な名前が続くものは、後ろで数える
    rest = name[m.end():]
    if rest.startswith(" - ") and m.group(1) in rest and (k := series_key(rest[3:])):
        return k
    prefix = SERIES_TAIL_RE.sub("", name[:m.start()]).strip()
    return (prefix, int(m.group(1))) if len(prefix) >= 3 else None


def list_series() -> list[dict]:
    """ライブラリ全体のアルバムをシリーズにまとめる。シリーズは新しく追加したもの順、中は番号の昇順。"""
    groups: dict[str, list[tuple[int, dict]]] = {}
    names: dict[str, str] = {}
    # 新しいものから見るので、シリーズ名の表記は最も新しいアルバムのものになる
    for a in sorted(get_library()["albums"], key=lambda a: a["dateAdded"], reverse=True):
        if k := series_key(a["album"]):
            key = normalize(k[0])
            groups.setdefault(key, []).append((k[1], a))
            names.setdefault(key, k[0])
    series = []
    for key, items in groups.items():
        if len(items) < SERIES_MIN:
            continue
        series.append({
            "name": names[key],
            "dateAdded": items[0][1]["dateAdded"],
            # アイコンには新しい 4 枚を並べる
            "artPids": [a["artPid"] for _, a in items[:4]],
            "albums": [a for _, a in sorted(items, key=lambda x: (x[0], natural_key(x[1]["album"])))],
        })
    series.sort(key=lambda s: s["dateAdded"], reverse=True)
    return series


def snapshot_path(days: int) -> Path:
    return CACHE_DIR / f"albums-{days}.json"


def store(path: Path, data: dict):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def recent_tracks(tracks: list[dict], days: int) -> list[dict]:
    """days 日以内に追加した曲を含むアルバムの、全曲を返す。recent.js に日数を渡したときと同じ絞り方。"""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    albums = {t["album"] for t in tracks if t.get("album") and (t.get("dateAdded") or "") > since}
    return [t for t in tracks if t.get("album") in albums]


def make_snapshot(days: int, fetched: dict, tracks: list[dict]) -> dict:
    snap = {
        "fetchedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "albums": group_albums(tracks, set(fetched["djMixIds"]), set(fetched["playlists"])),
        "tracks": track_rows(tracks),
    }
    _snapshots[days] = snap
    store(snapshot_path(days), snap)
    return snap


def refresh_snapshot(days: int) -> dict:
    """最近の一覧だけを Music.app から取り直す。"""
    with _lock:
        fetched = fetch_tracks(days)
        correct_plays(fetched["tracks"])
        return make_snapshot(days, fetched, fetched["tracks"])


def get_snapshot(days: int, force: bool) -> dict:
    """手元にある一覧を返す。メモリ → ファイルの順に探し、どちらにも無いときだけ取りに行く。"""
    if not force:
        if days in _snapshots:
            return _snapshots[days]
        try:
            _snapshots[days] = json.loads(snapshot_path(days).read_text())
            return _snapshots[days]
        except (OSError, ValueError):
            pass
    return refresh_snapshot(days)


def library_path() -> Path:
    return CACHE_DIR / "library.json"


def refresh_library(days: int | None = None) -> dict:
    """ライブラリ全体のアルバムとプレイリストを取り直し、メモリとファイルの両方に置く。

    days を渡すと、同じ読み取りから最近の一覧も作る。Music.app が混んでいると 1 回の読み取りに数十秒掛かるので、
    2 回読まずに済ませる。
    """
    global _library
    with _library_lock:
        fetched = fetch_tracks(0)
        update_songs(fetched["tracks"])
        correct_plays(fetched["tracks"])
        if days is not None:
            make_snapshot(days, fetched, recent_tracks(fetched["tracks"], days))
        lib = {
            "fetchedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "albums": group_albums(fetched["tracks"], set(fetched["djMixIds"]), set(fetched["playlists"])),
            "playlists": fetch_playlists(),
            "tracks": track_rows(fetched["tracks"]),
        }
        playlist_art(lib["playlists"], lib["tracks"], lib["albums"])
        _library = lib
        store(library_path(), lib)
        return lib


# 取り直しは 1 度に 1 つだけにする。画面はこの状態を見て、終わるのを待つ
_refresh_lock = threading.Lock()
_refresh_error = ""


def refresh_all(days: int) -> bool:
    """Music.app から全部を取り直す。既に進めているときは何もせず False を返す。"""
    global _refresh_error
    if not _refresh_lock.acquire(blocking=False):
        return False
    try:
        # osascript は Music.app を起動してしまう (refresher を参照)
        if not music_running():
            _refresh_error = "Music.app が起動していません"
            print("refresh skipped: Music is not running", flush=True)
            return True
        lib = refresh_library(days)
        # 次に開いたときに待たせないよう、曲の一覧も計算しておく
        load_songs()
        _refresh_error = ""
        print(f"refreshed: {len(lib['albums'])} albums, {len(lib['playlists'])} playlists", flush=True)
    except Exception as e:  # noqa: BLE001 - 失敗しても、前に取ったもので動き続ける
        _refresh_error = f"Music.app から読めませんでした ({type(e).__name__})"
        print(f"refresh failed: {e}", flush=True)
    finally:
        _refresh_lock.release()
    return True


def update_songs(tracks: list[dict]):
    """曲の台帳に、いま読んだライブラリを足す。台帳は songs.py init で作っておく。"""
    if not songs.DB_FILE.exists():
        return
    try:
        with closing(songs.connect(songs.DB_FILE)) as db:
            n = songs.ingest(db, tracks, songs.utc(datetime.now(timezone.utc)), "Music.app")
        print(f"songs updated: {n} changed", flush=True)
    except (ValueError, songs.sqlite3.Error) as e:
        # 台帳に足せなくても、アルバムやプレイリストの一覧は出せる
        print(f"songs update failed: {e}", flush=True)


def correct_plays(tracks: list[dict]):
    """曲の再生回数と最後に再生した日を、台帳で補った値に置き換える。台帳が無ければ何もしない。

    台帳に足すのは Music.app の値そのものなので、update_songs より後に呼ぶ。台帳より後に聴いた曲は
    Music.app の値のほうが大きいことがあるので、大きいほうを使う。
    """
    if not songs.DB_FILE.exists():
        return
    try:
        with closing(songs.connect(songs.DB_FILE)) as db:
            fixed = {r["pid"]: r for r in songs.songs(db, songs.load_replaced())}
    except songs.sqlite3.Error as e:
        print(f"songs read failed: {e}", flush=True)
        return
    for t in tracks:
        if r := fixed.get(t["persistentID"]):
            t["playedCount"] = max(t.get("playedCount") or 0, r["plays"])
            t["playedDate"] = max(t.get("playedDate") or "", r["played"] or "") or None


_songs: tuple[tuple, bytes, dict[str, list]] | None = None
_songs_lock = threading.Lock()
# 同じ曲かどうかの判断を変えるたびに増やし、曲の一覧を計算し直させる
_verdict_rev = 0


def load_songs() -> tuple[tuple, bytes, dict[str, list]] | None:
    """曲の一覧を (鍵, gzip した JSON, persistentID ごとの行) で返す。台帳が無ければ None。

    計算に数秒掛かるので、変わるまで使い回す。
    """
    global _songs
    if not songs.DB_FILE.exists():
        return None
    with _songs_lock:
        rep = songs.REPLACED_FILE
        with closing(songs.connect(songs.DB_FILE)) as db:
            key = (db.execute("SELECT MAX(at) FROM snapshot").fetchone()[0],
                   rep.stat().st_mtime_ns if rep.exists() else 0, _verdict_rev)
            if _songs is None or _songs[0] != key:
                data = songs.payload(db, songs.load_replaced(), GENRE_EN)
                body = gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(), 6)
                _songs = key, body, {r[0]: r for r in data["rows"]}
        return _songs


def get_songs() -> bytes | None:
    s = load_songs()
    return s and s[1]


SAME_LIMIT = 100
SAME_MAX = 100  # 1 度に判断できる曲の数


def list_same() -> dict | None:
    """同じ曲かもしれない組と、最近の判断。"""
    s = load_songs()
    if not s:
        return None
    rows = [dict(zip(songs.COLUMNS, r)) for r in s[2].values()]
    by_pid = {r["pid"]: r for r in rows}
    keys = ("pid", "name", "artist", "album", "duration", "discNumber", "trackNumber", "plays", "added", "cloudStatus")

    def brief(g: list[dict]) -> list[dict]:
        return [{k: r[k] for k in keys} for r in g]

    with closing(songs.connect(songs.DB_FILE)) as db:
        links = songs.load_links(db, songs.load_replaced())
        found = songs.candidates(rows, songs.load_verdicts(db, links)[1])
        recent = songs.decisions(db, SAME_LIMIT)
    decided = []
    for same, *sides in recent:
        now = [[by_pid[q] for p in side if (q := songs.resolve(p, links)) in by_pid] for side in sides]
        if all(now):
            # 取り消すときは、残した時点の persistentID で指定する
            decided.append({"same": same, "a": brief(now[0]), "b": brief(now[1]), "keys": sides})
    return {"total": len(found), "candidates": [{"a": brief(g), "b": brief(h)} for g, h in found[:SAME_LIMIT]],
            "decided": decided}


def save_verdict(body: bytes):
    """{"op": "same" | "different" | "clear", "a": [persistentID], "b": [persistentID]} を台帳に残す。"""
    global _verdict_rev
    d = json.loads(body)
    op, a, b = (d.get(k) for k in ("op", "a", "b")) if isinstance(d, dict) else (None,) * 3
    for v in (a, b):
        if not isinstance(v, list) or not 0 < len(v) <= SAME_MAX or not all(isinstance(p, str) and PID_RE.fullmatch(p) for p in v):
            raise ValueError("曲の指定が正しくない")
    if not songs.DB_FILE.exists():
        raise ValueError("曲の台帳がまだ無い")
    with closing(songs.connect(songs.DB_FILE)) as db:
        songs.judge(db, op, a, b)
    with _songs_lock:
        _verdict_rev += 1


def song_table(tracks: list[dict]) -> dict | None:
    """アルバムやプレイリストの中を曲の一覧と同じ表で出すための行。tracks と同じ順番で返す。"""
    s = load_songs()
    if not s:
        return None

    def bare(t: dict) -> list:
        # 台帳にまだ無い、追加したばかりの曲
        d = dict.fromkeys(songs.COLUMNS) | {
            "pid": t["pid"], "name": t["name"], "artist": t["artist"], "album": t["album"], "discNumber": t["disc"],
            "trackNumber": t["no"], "duration": round(t["duration"]), "plays": t["plays"], "rawPlays": t["plays"]}
        return [d[c] for c in songs.COLUMNS]

    return {"columns": songs.COLUMNS, "rows": [s[2].get(t["pid"]) or bare(t) for t in tracks]}


def get_library() -> dict:
    """手元にあるライブラリ全体の一覧を返す。get_snapshot と同じくメモリ → ファイル → 取得の順。"""
    global _library
    if _library is None:
        try:
            _library = json.loads(library_path().read_text())
        except (OSError, ValueError):
            return refresh_library()
    return _library


def without(d: dict, key: str) -> dict:
    """一覧の応答から曲ごとの情報 (一覧の "tracks"、プレイリストの "items") を外す。"""
    return {k: v for k, v in d.items() if k != key}


def album_detail(name: str) -> dict | None:
    """アルバムと、その曲をディスク・トラック番号の順に返す。

    最近の一覧のほうが新しいことがある (ライブラリ全体は後から取り直す) ので、そちらを先に見る。
    曲の情報を持たない古いキャッシュでは、曲の一覧は空になる。
    """
    for src in (get_snapshot(Handler.default_days, False), get_library()):
        album = next((a for a in src["albums"] if a["album"] == name), None)
        if album:
            tracks = sorted((t for t in src.get("tracks", []) if t["album"] == name),
                            key=lambda t: (t["disc"], t["no"]))
            return {"album": album, "tracks": tracks}
    return None


def playlist_detail(pid: str) -> dict | None:
    """プレイリストと、その曲を並び順に返す。曲は playlists.swift が出した先頭の playlistItems 曲まで。"""
    lib = get_library()
    p = next((p for p in lib["playlists"] if p["id"] == pid), None)
    if not p:
        return None
    by_pid = {t["pid"]: t for t in lib.get("tracks", [])}
    # 曲ごとにアートワークを取ると 曲の数だけ osascript を呼ぶことになるので、アルバムの代表の曲のものを使う
    art = {a["album"]: a["artPid"] for a in lib["albums"]}
    tracks = [t | {"artPid": art.get(t["album"], t["pid"])} for i in p.get("items", []) if (t := by_pid.get(i))]
    return {"playlist": without(p, "items"), "tracks": tracks}


def normalize(s: str) -> str:
    # 全角・半角や大文字・小文字の違いを無視して比べる
    return unicodedata.normalize("NFKC", s).casefold()


def search(q: str) -> dict:
    """空白で区切った語をすべて含むアルバム (名前・アーティスト)、シリーズ (名前)、プレイリスト (名前・フォルダ) を返す。"""
    terms = normalize(q).split()
    lib = get_library()

    def hit(*fields: str) -> bool:
        s = normalize(" ".join(fields))
        return all(t in s for t in terms)

    return {
        "albums": [a for a in lib["albums"] if hit(a["album"], a["artist"])][:SEARCH_LIMIT],
        "series": [{k: v for k, v in s.items() if k != "albums"} | {"count": len(s["albums"])}
                   for s in list_series() if hit(s["name"])],
        "playlists": [without(p, "items") for p in lib["playlists"] if hit(p["name"], p["folder"])][:SEARCH_LIMIT],
    }


TOP_ARTISTS = 10  # カードに出すトップアーティストの数


def top_summary(t: dict) -> dict:
    return {k: t[k] for k in ("name", "from", "to")} | {
        "count": len(t["tracks"]),
        "minutes": t.get("minutes", 0),
        "artists": [a["name"] for a in t.get("artists", [])[:TOP_ARTISTS]],
    }


def list_top() -> list[dict]:
    """月ごとのランキングの一覧。新しい月が先。曲の明細は含めない。"""
    out = []
    for p in sorted(TOP_DIR.glob("*.json"), reverse=True):
        t = json.loads(p.read_text())
        out.append({"month": t["month"]} | top_summary(t))
    return out


def list_years() -> list[dict]:
    """年間のリプレイの一覧。新しい年が先。"""
    out = []
    for p in sorted((TOP_DIR / "year").glob("*.json"), reverse=True):
        t = json.loads(p.read_text())
        out.append({"year": t["year"]} | top_summary(t))
    return out


def music_running() -> bool:
    return subprocess.run(["pgrep", "-xq", "Music"]).returncode == 0


def refresher(days: int, interval: int):
    """一覧とアートワークを定期的に取り直す。

    Music.app が起動していない回は見送る。osascript は Music.app を起動してしまうので、
    ライブラリのバックアップのように Music.app を止めて行う作業とぶつかりうる。
    """
    while True:
        refresh_all(days)
        try:
            for a in get_snapshot(days, False)["albums"]:
                get_artwork(a["artPid"])
            for s in list_series():
                for pid in s["artPids"]:
                    get_artwork(pid)
            # 初めての回は数千枚になり時間が掛かるが、2 回目からはほぼキャッシュに当たる
            for p in get_library()["playlists"]:
                for pid in p.get("artPids", []):
                    get_artwork(pid)
        except Exception as e:  # noqa: BLE001 - 1 回の失敗で定期取得を止めない
            print(f"artwork failed: {e}", flush=True)
        time.sleep(interval)


def get_artwork(pid: str) -> bytes | None:
    """縮小したアートワークを返す。無ければ None。結果はどちらもディスクに残す。"""
    # サイズをファイル名に含め、ART_SIZE を変えたら取り直す
    jpg, none = CACHE_DIR / f"{pid}-{ART_SIZE}.jpg", CACHE_DIR / f"{pid}.none"
    if jpg.exists():
        return jpg.read_bytes()
    if none.exists():
        return None
    with _art_sem:
        if jpg.exists():
            return jpg.read_bytes()
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        raw = CACHE_DIR / f"{pid}.raw"
        out = subprocess.run(
            ["osascript", str(HERE / "artwork.applescript"), pid, str(raw)],
            capture_output=True, text=True, timeout=30,
        )
        if out.returncode != 0 or out.stdout.strip() == "none":
            none.touch()
            return None
        subprocess.run(
            ["sips", "-Z", str(ART_SIZE), "-s", "format", "jpeg", str(raw), "--out", str(jpg)],
            capture_output=True, timeout=30, check=True,
        )
        raw.unlink()
        return jpg.read_bytes()


class Handler(BaseHTTPRequestHandler):
    default_days = 365

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", (HERE / "index.html").read_bytes())
        elif u.path == "/replay":
            self._send(200, "text/html; charset=utf-8", (HERE / "replay.html").read_bytes())
        elif u.path == "/songs":
            self._send(200, "text/html; charset=utf-8", (HERE / "songs.html").read_bytes())
        elif u.path == "/same":
            self._send(200, "text/html; charset=utf-8", (HERE / "same.html").read_bytes())
        elif u.path == "/api/same":
            body = list_same()
            if body:
                self._send(200, "application/json; charset=utf-8", json.dumps(body, ensure_ascii=False).encode())
            else:
                self._send(404, "text/plain; charset=utf-8", "曲の台帳がまだありません (songs.py init で作る)".encode())
        elif u.path == "/api/refresh":
            # 取り直しを始めて、終わるのは待たずに返す。終わったかは /api/status で見る
            threading.Thread(target=refresh_all, args=(self.default_days,), daemon=True).start()
            self._send(200, "application/json", b"{}")
        elif u.path == "/api/status":
            self._send(200, "application/json; charset=utf-8",
                       json.dumps({"refreshing": _refresh_lock.locked(), "error": _refresh_error}, ensure_ascii=False).encode())
        elif u.path == "/api/songs":
            body = get_songs()
            if body:
                self._send(200, "application/json; charset=utf-8", body, encoding="gzip")
            else:
                self._send(404, "text/plain; charset=utf-8", "曲の台帳がまだありません (songs.py init で作る)".encode())
        elif u.path in ASSETS:
            self._send(200, ASSETS[u.path], (HERE / u.path[1:]).read_bytes())
        elif u.path in ICONS:
            name, ctype = ICONS[u.path]
            self._send(200, ctype, (HERE / name).read_bytes(), cache="max-age=86400")
        elif u.path == "/api/albums":
            days = int(parse_qs(u.query).get("days", [self.default_days])[0])
            try:
                body = json.dumps(without(get_snapshot(days, False), "tracks"), ensure_ascii=False)
                self._send(200, "application/json; charset=utf-8", body.encode())
            except subprocess.CalledProcessError as e:
                self._send(500, "text/plain; charset=utf-8", e.stderr.encode())
        elif u.path in ("/api/search", "/api/playlists", "/api/series"):
            try:
                if u.path == "/api/search":
                    body = search(parse_qs(u.query).get("q", [""])[0])
                elif u.path == "/api/series":
                    body = {"fetchedAt": get_library()["fetchedAt"], "series": list_series()}
                else:
                    lib = get_library()
                    body = {"fetchedAt": lib["fetchedAt"], "playlists": [without(p, "items") for p in lib["playlists"]]}
                self._send(200, "application/json; charset=utf-8", json.dumps(body, ensure_ascii=False).encode())
            except subprocess.CalledProcessError as e:
                self._send(500, "text/plain; charset=utf-8", e.stderr.encode())
        elif u.path in ("/api/album", "/api/playlist"):
            key = parse_qs(u.query).get("name" if u.path == "/api/album" else "id", [""])[0]
            try:
                body = album_detail(key) if u.path == "/api/album" else playlist_detail(key)
            except subprocess.CalledProcessError as e:
                self._send(500, "text/plain; charset=utf-8", e.stderr.encode())
                return
            if body:
                body["songs"] = song_table(body["tracks"])
                self._send(200, "application/json; charset=utf-8", json.dumps(body, ensure_ascii=False).encode())
            else:
                self._send(404, "text/plain; charset=utf-8", "見つかりません".encode())
        elif u.path == "/api/top":
            self._send(200, "application/json; charset=utf-8",
                       json.dumps({"months": list_top(), "years": list_years()}, ensure_ascii=False).encode())
        elif u.path.startswith("/api/top/") and MONTH_RE.fullmatch(u.path[9:]):
            f = TOP_DIR / f"{u.path[9:]}.json"
            if f.exists():
                self._send(200, "application/json; charset=utf-8", f.read_bytes())
            else:
                self._send(404, "text/plain; charset=utf-8", "その月のランキングはありません".encode())
        elif u.path.startswith("/api/year/") and re.fullmatch(r"\d{4}", u.path[10:]):
            f = TOP_DIR / "year" / f"{u.path[10:]}.json"
            if f.exists():
                self._send(200, "application/json; charset=utf-8", f.read_bytes())
            else:
                self._send(404, "text/plain; charset=utf-8", "その年のリプレイはありません".encode())
        elif u.path.startswith("/art/") and PID_RE.fullmatch(u.path[5:]):
            img = get_artwork(u.path[5:])
            if img:
                self._send(200, "image/jpeg", img, cache="max-age=86400")
            else:
                self._send(404, "text/plain", b"no artwork")
        else:
            self._send(404, "text/plain", b"not found")

    def do_POST(self):
        # 他のサイトのページから送らせないため、JSON と明示したものだけを受ける。よそのページがこの指定で送ろうとすると
        # ブラウザが先に OPTIONS で確かめに来るが、それには応じないので届かない
        length = self.headers.get("Content-Length", "")
        if self.path != "/api/same":
            self._send(404, "text/plain", b"not found")
        elif self.headers.get_content_type() != "application/json" or not length.isdecimal() or int(length) > 20000:
            self._send(400, "text/plain", b"bad request")
        else:
            try:
                save_verdict(self.rfile.read(int(length)))
                self._send(200, "application/json", b"{}")
            except ValueError as e:
                self._send(400, "text/plain; charset=utf-8", str(e).encode())

    def _send(self, code: int, ctype: str, body: bytes, cache: str = "no-store", encoding: str = ""):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if encoding:
            self.send_header("Content-Encoding", encoding)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--days", type=int, default=365)
    p.add_argument("--interval", type=int, default=3600, help="一覧を取り直す間隔 (秒)")
    a = p.parse_args()
    Handler.default_days = a.days
    threading.Thread(target=refresher, args=(a.days, a.interval), daemon=True).start()
    print(f"listening on :{a.port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", a.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
