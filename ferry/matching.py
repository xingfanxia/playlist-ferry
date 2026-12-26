"""Decide whether a search result is the same recording as an Apple Music track.

A candidate is ``{"id", "titles": [..], "artists": [[names of one artist], ..], "album", "ms", "playable"}``.
"""

import difflib
import re
import unicodedata

from opencc import OpenCC

_t2s = OpenCC("t2s")
_BRACKETS = re.compile(r"[(\[（【][^()\[\]（）【】]*[)\]）】]")
_FEAT = re.compile(r"\s(feat|ft|featuring|with)\.?\s.*$")
_SPLIT = re.compile(r"\s*(?:,|&|、|/|;| x | feat\.? | with | and |\+)\s*")
_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
_VERSIONS = {
    "live": r"(?<![a-z])live(?![a-z])|现场|演唱会|音乐会",
    "remix": r"remix|(?<![a-z])mix(?![a-z])",
    "instrumental": r"instrumental|伴奏|karaoke|off ?vocal",
    "acoustic": r"acoustic|不插电|unplugged",
    "demo": r"(?<![a-z])demo(?![a-z])",
    "cover": r"(?<![a-z])cover(?![a-z])|翻唱|翻自",
    "speed": r"sped ?up|slowed|nightcore|加速版|降调|dj ?版",
}


def norm(s):
    return _t2s.convert(unicodedata.normalize("NFKC", s or "")).lower()


def full(s):
    return re.sub(r"[\W_]+", "", norm(s))


def _unbracket(s):
    while (shorter := _BRACKETS.sub("", s)) != s:  # innermost first: "(Acoustic (Piano) / Live)"
        s = shorter
    return s


def base(s):
    """The title without brackets, "feat." and " - Single" style tails."""
    s = re.sub(r"\s+-\s+.*$", "", norm(s))
    return re.sub(r"[\W_]+", "", _FEAT.sub("", _unbracket(s)))


def people(s):
    return {a for a in map(full, _SPLIT.split(norm(s))) if a}


def versions(s):
    n = norm(s)
    return {k for k, pattern in _VERSIONS.items() if re.search(pattern, n)}


def ratio(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def learn_aliases(localized):
    """Artist names Apple localises, learnt from the library itself: Jay Chou -> 周杰伦."""
    out = {}
    for stores in localized.values():
        us = stores.get("us")
        for store in ("cn", "tw"):
            other = stores.get(store)
            if not us or not other or re.search(r"[,&]", us[1] + other[1]):
                continue
            if _CJK.search(other[1]) and not _CJK.search(us[1]):
                out.setdefault(full(us[1]), other[1])
    return out


class Song:
    """One Apple Music track with every name we know for it."""

    def __init__(self, track, localized=None, aliases=None):
        rows = [(track["name"], track["artist"], track["album"])]
        alias = (aliases or {}).get(full(_SPLIT.split(track["artist"])[0]))
        if alias:
            rows.append((track["name"], alias, track["album"]))
        stores = list((localized or {}).values())
        rows += [tuple(r[:3]) for r in stores]
        seen, self.names = set(), []
        for r in rows:
            k = (norm(r[0]), norm(r[1]))
            if k not in seen:
                seen.add(k)
                self.names.append(r)
        self.names.sort(key=lambda r: not _CJK.search(r[0] + r[1]))
        self.ms = track.get("ms") or next((r[3] for r in stores if r[3]), 0)
        self.versions = set().union(*(versions(r[0]) for r in rows))
        self.albums = [r[2] for r in rows if r[2]]
        # A single named after its song says nothing about who sings it.
        self.album_tells = any(base(a) != base(r[0]) for r in rows for a in [r[2]] if base(a))

    def queries(self):
        out = []
        for title, artist, _ in self.names[:3]:
            out.append(f"{_plain(title)} {_SPLIT.split(artist)[0]}")
        out += [f"{self.names[0][0]} {self.names[0][2]}", _plain(self.names[0][0])]
        seen = set()
        return [q.strip() for q in out if q.strip() and not (norm(q) in seen or seen.add(norm(q)))]


def _plain(title):
    return _unbracket(title).strip() or title


def compare(song, c):
    """``(score, title, artist, album, seconds apart or None)``."""
    title = 0.0
    for name, _, _ in song.names:
        for t in c["titles"]:
            if full(name) and full(name) == full(t):
                r = 1.0
            elif base(name) and base(name) == base(t):
                r = 0.95
            else:
                r = 0.9 * ratio(base(name), base(t))
            title = max(title, r)

    wanted = set().union(*(people(a) for _, a, _ in song.names))
    names = set().union(*(people(n) for one in c["artists"] for n in one)) if c["artists"] else set()
    if wanted & names:
        artist = 1.0
    else:
        artist = max((0.9 * ratio(a, b) for a in wanted for b in names), default=0.0)
        if any(min(len(a), len(b)) > 2 and (a in b or b in a) for a in wanted for b in names):
            artist = max(artist, 0.9)

    album = max((ratio(base(a), base(c["album"])) for a in song.albums), default=0.0)
    apart = abs(song.ms - c["ms"]) / 1000 if song.ms and c["ms"] else None
    length = (
        0.5 if apart is None else 1.0 if apart <= 3 else 0.8 if apart <= 6 else 0.4 if apart <= 15 else 0.0
    )

    # Another version is another song however well the rest fits: one clash sinks the score.
    has = versions(" ".join(c["titles"]))
    if "cover" in versions(c["album"]) and not any("cover" in versions(a) for a in song.albums):
        has.add("cover")
    if apart is None or apart > 2:  # a plain title on a concert album; the same length means a studio reissue
        has |= versions(c["album"]) & {"live"}
    may = song.versions | {v for a in song.albums for v in versions(a)}
    clashes = len(has - may) + len(song.versions - has)
    strangers = (
        sum(not (set().union(*map(people, one)) & wanted) for one in c["artists"]) if artist == 1 else 0
    )

    score = 0.42 * title + 0.33 * artist + 0.15 * length + 0.10 * album - clashes - 0.04 * strangers
    return score, title, artist, album, apart


def verdict(song, score, title, artist, album, apart, titles=()):
    """ "high", "mid" (worth a look) or None (not the same song)."""
    if apart is not None and apart > 15 and album < 0.85:
        return None  # same title, another recording
    if title >= 0.93 and artist >= 0.85 and score >= 0.68:
        return "high"
    close, exact = (apart is not None and apart <= limit for limit in (4, 1))
    if title >= 0.93 and close and album >= 0.6 and score >= 0.55:
        return "high"  # the artist is only spelled differently
    if title >= (0.7 if exact else 0.8) and artist >= 0.85 and score >= 0.6 and (album >= 0.85 or close):
        return "mid"
    # Same singer, album and length can still be the next track over, so the title must be partly
    # right, or written in another script and so impossible to compare.
    ours, theirs = {bool(_CJK.search(n[0])) for n in song.names}, {bool(_CJK.search(t)) for t in titles}
    translated = title >= 0.4 or not ours & theirs
    if translated and artist == 1 and exact and album >= 0.5 and score >= 0.55:
        return "mid"
    timed = apart is not None and apart <= 6  # without the singer, the length has to speak for it
    if title >= 0.95 and album >= 0.95 and song.album_tells and timed and score >= 0.5:
        return "mid"
    return None


def find(song, search):
    """Best candidate over the song's queries: ``{"status", "id", ...}``."""
    best = None
    for q in song.queries():
        for c in search(q):
            z = compare(song, c)
            grade = verdict(song, *z, titles=c["titles"])
            rank = (grade is not None, z[0] - (0 if c["playable"] else 0.12))
            if best is None or rank > best[0]:
                best = (rank, grade, z, c)
        if best:
            _, grade, z, c = best
            sure = z[3] >= 0.6 or (z[4] is not None and z[4] <= 2)
            if grade == "high" and z[0] >= 0.9 and c["playable"] and sure:
                break
    if not best:
        return {"status": "none"}
    _, grade, z, c = best
    return result(grade or "low", c, z)


def result(status, c, why=()):
    return {
        "status": status,
        "id": c["id"],
        "title": c["titles"][0],
        "artist": "/".join(one[0] for one in c["artists"]),
        "album": c["album"],
        "playable": c["playable"],
        "why": [None if v is None else round(v, 2) for v in why],
    }
