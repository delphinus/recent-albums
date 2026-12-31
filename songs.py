"""曲ごとの追加日と再生回数の台帳。Music.app が失った値を、過去のスナップショットから補う。

    python3 songs.py init <tracks-YYYY-MM-DD.tsv> ...   # 台帳を新しく作る (music-relink の週次ダンプから)
    python3 songs.py report                             # 補正の件数を見る

Music.app の値には次の問題がある。
  - 曲を消して入れ直すと persistentID が変わり、追加日と再生回数が最初からになる
  - iCloud の同期で、聴いた回数が 0 に戻ることがある (最後に再生した日だけが残る)

台帳にはライブラリを読むたびに、変わった値だけを足していく。元の値は書き換えない。補正した値は、
読み出すときに毎回計算する。計算の決め方を変えても、台帳を作り直さずに済む。

Music.app へは何も書き戻さない。
"""

import argparse
import csv
import json
import re
import sqlite3
import sys
import unicodedata
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

STATE_DIR = Path.home() / "Library/Application Support/recent-albums"
DB_FILE = STATE_DIR / "songs.sqlite"
# monthly_top.py replace が書く、入れ替えの対応 ({古い persistentID: 新しい persistentID})
REPLACED_FILE = STATE_DIR / "replaced.json"

# 長さの差がこの秒数より小さければ、同じ音源とみなす
SAME_SEC = 3
# 消えた曲と、その代わりに現れた曲の間隔。週次ダンプの間隔 (7 日) より長くする
REPLACE_WINDOW = timedelta(days=14)
# 読めた曲がこの割合より少なければ、起動直後などで途中までしか読めていないとみなして捨てる
MIN_RATIO = 0.9

META = ["name", "artist", "albumArtist", "album", "genre", "discNumber", "trackNumber", "year",
        "duration", "kind", "cloudStatus", "favorited"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot (at TEXT PRIMARY KEY, source TEXT NOT NULL, tracks INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS track (
  pid TEXT PRIMARY KEY, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, meta TEXT NOT NULL);
-- 値が変わったときだけ 1 行足す
CREATE TABLE IF NOT EXISTS observation (
  pid TEXT NOT NULL, at TEXT NOT NULL, plays INTEGER NOT NULL, played_date TEXT, date_added TEXT,
  PRIMARY KEY (pid, at)) WITHOUT ROWID;
-- 自動で見つけた入れ替え。後で曲名が変わると見つけ直せないので、見つけた時点で残す
CREATE TABLE IF NOT EXISTS link (old TEXT PRIMARY KEY, new TEXT NOT NULL, at TEXT NOT NULL);
"""


def norm(s) -> str:
    """全角・半角、大文字・小文字、記号と空白の違いを無視して比べるための形。"""
    s = unicodedata.normalize("NFKC", str(s or "")).casefold()
    # 記号だけの曲名が空になって、互いに同じとみなされるのを防ぐ
    return re.sub(r"[\W_]+", "", s) or s


def utc(s: str | datetime) -> str:
    """日時を UTC の同じ書式にそろえる。文字列のまま前後を比べられるようにする。"""
    d = s if isinstance(s, datetime) else datetime.fromisoformat(s)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=30)
    db.executescript(SCHEMA)
    return db


def ingest(db: sqlite3.Connection, tracks: list[dict], at: str, source: str) -> int:
    """ライブラリ全体の曲を台帳に足す。値の変わった曲の数を返す。古い順に渡すこと。"""
    # 名前や長さの無い、実体の無い項目が混じる (server.py の group_albums を参照)
    tracks = [t for t in tracks if t.get("name") and t.get("duration")]
    last = db.execute("SELECT at, tracks FROM snapshot ORDER BY at DESC LIMIT 1").fetchone()
    if last:
        if at <= last[0]:
            raise ValueError(f"台帳の最新 ({last[0]}) より古いので足せない: {at}")
        if len(tracks) < last[1] * MIN_RATIO:
            raise ValueError(f"曲が少なすぎるので足さない: {len(tracks)} 曲 (前回 {last[1]} 曲)")
    prev = {r[0]: r[1:] for r in db.execute(
        "SELECT pid, plays, played_date, date_added, MAX(at) FROM observation GROUP BY pid")}
    changed = 0
    with db:
        for t in tracks:
            pid = t["persistentID"]
            meta = json.dumps({k: t.get(k) for k in META}, ensure_ascii=False)
            db.execute("INSERT INTO track VALUES (?, ?, ?, ?) ON CONFLICT (pid) DO UPDATE "
                       "SET last_seen = excluded.last_seen, meta = excluded.meta", (pid, at, at, meta))
            now = (int(t.get("playedCount") or 0),
                   utc(t["playedDate"]) if t.get("playedDate") else None,
                   utc(t["dateAdded"]) if t.get("dateAdded") else None)
            if pid not in prev or prev[pid][:3] != now:
                db.execute("INSERT INTO observation VALUES (?, ?, ?, ?, ?)", (pid, at, *now))
                changed += 1
        if last:
            find_replacements(db, at)
        db.execute("INSERT INTO snapshot VALUES (?, ?, ?)", (at, source, len(tracks)))
    return changed


def find_replacements(db: sqlite3.Connection, at: str):
    """最近消えた曲の代わりに入った曲を探す。

    曲名・アーティスト・アルバム・長さが同じで、消えた時期の前後に初めて現れた曲が 1 つに決まるときだけ
    結び付ける。前から並んで居た同じ名前の曲は、入れ替えではなく重複なので対象にしない。
    """
    def key(m: dict) -> tuple:
        return norm(m["name"]), norm(m["artist"]), norm(m["album"])

    since = utc(datetime.fromisoformat(at) - REPLACE_WINDOW)
    # 消えてから何日か後に入れ直すこともあるので、直前に消えた曲だけでなく、しばらく前に消えた曲も見る
    gone = db.execute("SELECT pid, meta FROM track WHERE last_seen < ? AND last_seen >= ? "
                      "AND pid NOT IN (SELECT old FROM link)", (at, since)).fetchall()
    if not gone:
        return
    first = db.execute("SELECT MIN(at) FROM snapshot").fetchone()[0]
    fresh = defaultdict(list)
    # 最初のスナップショットに居た曲は、いつ現れたか分からないので候補にしない
    for pid, meta in db.execute("SELECT pid, meta FROM track WHERE last_seen = ? AND first_seen >= ? AND first_seen > ? "
                                "AND pid NOT IN (SELECT new FROM link)", (at, since, first)):
        m = json.loads(meta)
        fresh[key(m)].append((pid, m["duration"]))
    found = {}
    for pid, meta in gone:
        m = json.loads(meta)
        c = [p for p, dur in fresh[key(m)] if abs(dur - m["duration"]) < SAME_SEC]
        if len(c) == 1:
            found.setdefault(c[0], []).append(pid)
    for new, olds in found.items():
        # 1 つの曲に 2 曲以上が当てはまるなら、どれの入れ替えか決められない
        if len(olds) == 1:
            db.execute("INSERT INTO link VALUES (?, ?, ?)", (olds[0], new, at))


def count_plays(obs: list[tuple]) -> tuple[int, int]:
    """(plays, played_date) を古い順に受け取り、(本当の回数, 途中で失われた回数) を返す。

    回数が減ったら、減った分を失われた回数として覚えておき、その後に増えた分へ足す。ただし、手で書き直す
    などして元の回数まで一度に戻ったときは、失われていなかったことにする。そうしないと二重に数える。
    """
    lost = peak = 0  # peak は、減る前に Music.app が持っていた最大の回数
    prev_n, prev_date = obs[0]
    for n, date in obs[1:]:
        if n < prev_n:
            lost += prev_n - n
            peak = max(peak, prev_n)
        elif lost and n > prev_n and n >= peak:
            # 最後に再生した日が進んでいれば、書き戻したのではなく聴いている。週次ダンプには再生した日が
            # 無く見分けられないので、多く数えすぎないよう、書き戻したとみなす
            if not (date and prev_date and date > prev_date):
                lost = peak = 0
        prev_n, prev_date = n, date or prev_date
    total = prev_n + lost
    # 最後に再生した日があるのに 0 回なのは、聴いた回数が失われた曲。少なくとも 1 回は聴いている
    if total == 0 and prev_date:
        return 1, 1
    return total, lost


def load_replaced() -> dict[str, str]:
    try:
        return json.loads(REPLACED_FILE.read_text())
    except (OSError, ValueError):
        return {}


def resolve(pid: str, links: dict[str, str]) -> str:
    seen = set()
    while pid in links and pid not in seen:
        seen.add(pid)
        pid = links[pid]
    return pid


def load_chains(db: sqlite3.Connection, replaced: dict[str, str]) -> tuple[dict[str, list[str]], dict[str, list[tuple]]]:
    """いま居る曲ごとの [入れ替える前の曲, ..., 今の曲] と、曲ごとの (at, 回数, 最後に再生した日, 追加日) を古い順に返す。"""
    latest = db.execute("SELECT MAX(at) FROM snapshot").fetchone()[0]
    # 手で記録した対応を、自動で見つけたものより優先する
    links = dict(db.execute("SELECT old, new FROM link")) | replaced
    seen = {pid: (first, last) for pid, first, last in db.execute("SELECT pid, first_seen, last_seen FROM track")}
    olds = defaultdict(list)
    for old in links:
        # 入れ替えの途中で古い曲がまだ残っている間は、別の曲として扱う
        if old in seen and seen[old][1] < latest and (new := resolve(old, links)) != old:
            olds[new].append(old)
    obs = defaultdict(list)
    for pid, at, n, played, added in db.execute(
            "SELECT pid, at, plays, played_date, date_added FROM observation ORDER BY pid, at"):
        obs[pid].append((at, n, played, added))
    chains = {pid: sorted(olds[pid], key=lambda p: seen[p]) + [pid]
              for pid, (_, last) in seen.items() if last == latest}
    return chains, obs


def plays_at(chains: dict[str, list[str]], obs: dict[str, list[tuple]], at: str, counts: dict[str, int]) -> dict[str, int]:
    """at の時点での、補正した再生回数。counts はその時点の Music.app の値 (monthly_top.py の控え)。

    台帳の記録は週に 1 度しか無い時期もあるので、at までの記録の後ろに counts を足して数える。
    その時点でまだ居なかった曲は含めない。
    """
    out = {}
    for pid, chain in chains.items():
        rows = []
        for p in chain:
            rows += [(n, played) for t, n, played, _ in obs[p] if t < at]
            if p in counts:
                rows.append((counts[p], None))
        if rows:
            out[pid] = count_plays(rows)[0]
    return out


def songs(db: sqlite3.Connection, replaced: dict[str, str]) -> list[dict]:
    """いまライブラリに居る曲を、補正した値を付けて返す。"""
    chains, obs = load_chains(db, replaced)
    out = []
    for pid, meta in db.execute("SELECT pid, meta FROM track"):
        if pid not in chains:
            continue
        # 古い曲から順に 1 本につなぐ。新しい曲が 0 回から始まるのは、回数が 0 に戻ったのと同じに扱える
        chain = chains[pid]
        rows = [r for p in chain for r in obs[p]]
        plays, lost = count_plays([(r[1], r[2]) for r in rows])
        now = obs[pid][-1]
        out.append(json.loads(meta) | {
            "pid": pid,
            "plays": plays, "rawPlays": now[1], "lost": lost,
            "added": min((r[3] for r in rows if r[3]), default=None), "rawAdded": now[3],
            "played": max((r[2] for r in rows if r[2]), default=None),
            "replaced": len(chain) - 1,
        })
    group_same(out)
    return out


def group_same(rows: list[dict]):
    """曲名とアーティストが同じで長さもほぼ同じ曲を組にし、組の番号と合算の再生回数を付ける。

    別のアルバムに入っている同じ曲や、Apple Music の曲と手持ちのファイルを、合わせて数えるためのもの。
    録音が違うこともあるので、行そのものはまとめない。
    """
    by_name = defaultdict(list)
    for r in rows:
        by_name[norm(r["name"]), norm(r["artist"])].append(r)
    no = 0
    for rs in by_name.values():
        rs.sort(key=lambda r: r["duration"])
        start = 0
        for i in range(1, len(rs) + 1):
            # 組の先頭と比べる。隣どうしで比べると、少しずつ違う曲が 1 つにつながってしまう
            if i == len(rs) or rs[i]["duration"] - rs[start]["duration"] >= SAME_SEC:
                total = sum(r["plays"] for r in rs[start:i])
                for r in rs[start:i]:
                    r |= {"group": no, "groupSize": i - start, "groupPlays": total}
                no += 1
                start = i


COLUMNS = ["pid", "name", "artist", "albumArtist", "album", "genre", "discNumber", "trackNumber", "year", "duration",
           "kind", "cloudStatus", "favorited", "added", "rawAdded", "plays", "rawPlays", "lost", "played",
           "replaced", "group", "groupSize", "groupPlays"]


def payload(db: sqlite3.Connection, replaced: dict[str, str], genres: dict[str, str]) -> dict:
    """画面に渡す形。5 万曲あるので、列の名前を曲ごとに繰り返さない。"""
    rows = songs(db, replaced)
    for r in rows:
        r["genre"] = genres.get(r["genre"] or "", r["genre"] or "")
        r["duration"] = round(r["duration"])
    first, last = db.execute("SELECT MIN(at), MAX(at) FROM snapshot").fetchone()
    return {"since": first, "fetchedAt": last, "columns": COLUMNS, "rows": [[r[c] for c in COLUMNS] for r in rows]}


def read_tsv(path: Path) -> list[dict]:
    """music-relink の週次ダンプを、recent.js が返すのと同じ形で読む。"""
    out = []
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            r["duration"] = float(r["duration"] or 0)
            for k in ("trackNumber", "year"):
                r[k] = int(r[k] or 0)
            out.append(r)
    return out


def init(files: list[Path], path: Path):
    if path.exists():
        sys.exit(f"台帳が既にある: {path}\n作り直すなら、先に別の名前へ移す")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(connect(tmp)) as db:
        # ファイル名の日付順。ダンプは朝 5 時に取っている
        for f in sorted(files, key=lambda f: f.stem[-10:]):
            at = utc(datetime.fromisoformat(f.stem[-10:] + "T05:00:00"))
            print(f"{f.name}: {ingest(db, read_tsv(f), at, f.name)} 曲が変化", file=sys.stderr)
    tmp.replace(path)


def report(db: sqlite3.Connection):
    rows = songs(db, load_replaced())
    dup = [r for r in rows if r["groupSize"] > 1]
    print(f"曲: {len(rows)}")
    print(f"入れ替えを引き継いだ曲: {sum(r['replaced'] > 0 for r in rows)}")
    print(f"追加日を補正した曲: {sum(r['added'] != r['rawAdded'] for r in rows)}")
    print(f"再生回数を補正した曲: {sum(r['plays'] != r['rawPlays'] for r in rows)} "
          f"(計 {sum(r['plays'] - r['rawPlays'] for r in rows)} 回)")
    print(f"同じ曲とみなした組: {len({r['group'] for r in dup})} ({len(dup)} 曲)")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db", type=Path, default=DB_FILE)
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="週次ダンプから台帳を新しく作る")
    i.add_argument("tsv", type=Path, nargs="+")
    sub.add_parser("report", help="補正の件数を見る")
    a = p.parse_args()
    if a.cmd == "init":
        init(a.tsv, a.db)
    elif not a.db.exists():
        sys.exit(f"台帳が無い: {a.db}")
    with closing(connect(a.db)) as db:
        report(db)


if __name__ == "__main__":
    main()
