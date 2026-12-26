"""Read playlists out of an Apple Music export.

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
    """One playlist per file, with title / artist / album columns."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [{(k or "").strip().lower(): v for k, v in r.items()} for r in csv.DictReader(f)]
    if rows and not ({"title", "name"} & rows[0].keys()):
        raise ValueError(f"{path}: needs a 'title' (or 'name') column")
    tracks = [track(r.get("title") or r.get("name"), r.get("artist"), r.get("album")) for r in rows]
    return [{"name": Path(path).stem, "tracks": tracks}]


READERS = {".hezel": read_hezel, ".xml": read_xml, ".csv": read_csv}


def read(path):
    path = Path(path)
    reader = READERS.get(path.suffix.lower())
    if not reader:
        raise ValueError(f"{path.name}: expected one of {', '.join(READERS)}")
    return reader(path)
