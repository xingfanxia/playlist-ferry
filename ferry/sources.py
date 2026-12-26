"""Read playlists out of an export: Apple Music's, or one that ``ferry read`` saved.

Every reader returns ``[{"name", "tracks": [{"name", "artist", "album", "cid", "ms"}]}]``.
``cid`` is the Apple Music catalog ID when the export has one, else "".
"""

import csv
import json
import plistlib
import zipfile
from pathlib import Path


def track(name, artist, album="", cid="", ms=0):
    cid = str(cid or "")
    return {
        "name": str(name or "").strip(),
        "artist": str(artist or "").strip(),
        "album": str(album or "").strip(),
        "cid": cid if cid.isdigit() else "",
        "ms": int(ms or 0),
    }


def key(t):
    """What makes two rows the same song: the catalog ID, or the words."""
    return t["cid"] or f"x:{t['name']}\t{t['artist']}\t{t['album']}"


def read_hezel(path):
    """A Hezel backup: a zip holding backup.json."""
    with zipfile.ZipFile(path) as z:
        if z.getinfo("backup.json").file_size > 512 * 1024**2:
            raise ValueError("backup.json is implausibly large")
        data = json.loads(z.read("backup.json"))
    out = []
    for p in data["playlists"]:
        rows = []
        for t in p["relationships"]["tracks"]["data"]:
            a = t["attributes"]
            rows.append(track(a.get("name"), a.get("artistName"), a.get("albumName"), a.get("catalogID")))
        out.append({"name": p["attributes"]["name"], "tracks": rows})
    return out


def read_xml(path):
    """Music.app: File > Library > Export Library / Export Playlist."""
    with open(path, "rb") as f:
        data = plistlib.load(f)
    songs = data.get("Tracks", {})
    out = []
    for p in data.get("Playlists", []):
        if p.get("Master") or p.get("Folder") or "Distinguished Kind" in p:
            continue
        rows = []
        for item in p.get("Playlist Items", []):
            s = songs.get(str(item["Track ID"]))
            if s and not s.get("Podcast") and not s.get("Has Video"):
                rows.append(track(s.get("Name"), s.get("Artist"), s.get("Album"), ms=s.get("Total Time")))
        out.append({"name": p["Name"], "tracks": rows})
    return out


def read_csv(path):
    """title / artist / album columns; a playlist column if there is more than one, else the file's name."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [{(k or "").strip().lower(): v for k, v in r.items()} for r in csv.DictReader(f)]
    if rows and not ({"title", "name"} & rows[0].keys()):
        raise ValueError(f"{path}: needs a 'title' (or 'name') column")
    lists = {}
    for r in rows:
        ms = r.get("ms") or ""
        title, cid = r.get("title") or r.get("name"), r.get("apple id")
        t = track(title, r.get("artist"), r.get("album"), cid, ms if ms.isdigit() else 0)
        lists.setdefault((r.get("playlist") or "").strip() or Path(path).stem, []).append(t)
    return [{"name": n, "tracks": t} for n, t in lists.items()]


def read_json(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not all(isinstance(p, dict) and "tracks" in p for p in data):
        raise ValueError(f"{path}: not a file that `ferry read` saved")
    return [{"name": p["name"], "tracks": [track(**t) for t in p["tracks"]]} for p in data]


def write(path, playlists):
    """Save playlists as .json or .csv, either of which ``read`` takes back."""
    path = Path(path)
    if path.suffix.lower() == ".json":
        path.write_text(json.dumps(playlists, ensure_ascii=False, indent=1), encoding="utf-8")
    elif path.suffix.lower() == ".csv":
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            out = csv.writer(f)
            out.writerow(["playlist", "title", "artist", "album", "apple id", "ms"])
            for p in playlists:
                for t in p["tracks"]:
                    out.writerow([p["name"], t["name"], t["artist"], t["album"], t["cid"], t["ms"]])
    else:
        raise ValueError(f"{path.name}: save as .json or .csv")


READERS = {".hezel": read_hezel, ".xml": read_xml, ".csv": read_csv, ".json": read_json}


def read(path):
    path = Path(path)
    reader = READERS.get(path.suffix.lower())
    if not reader:
        raise ValueError(f"{path.name}: expected one of {', '.join(READERS)}")
    return reader(path)
