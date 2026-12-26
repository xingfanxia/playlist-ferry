"""NetEase's fill() against a small in-memory playlist."""

import json

import pytest

from ferry.netease import NetEase, NetEaseError, Throttled
from ferry.sources import key, read


class Fake(NetEase):
    def __init__(self, songs, bad=()):
        self.songs, self.bad, self.log = list(songs), set(bad), []

    def items(self, pid):
        return list(self.songs)

    def _edit(self, op, pid, ids):
        self.log.append(op)
        if op == "add":
            if self.bad & set(ids):
                raise NetEaseError("add", {"code": 404})
            self.songs = ids + self.songs  # NetEase puts new songs on top
        elif op == "del":
            self.songs = [s for s in self.songs if s not in ids]
        else:
            self.songs = list(ids)


def test_fill_replaces_and_orders():
    p = Fake([1, 2, 3])
    assert p.fill(0, [5, 2, 4]) == []
    assert p.songs == [5, 2, 4]
    assert p.log.index("add") < p.log.index("del")


def test_one_bad_song_does_not_sink_the_batch():
    want = list(range(100))
    p = Fake([], bad={37})
    assert p.fill(0, want) == [37]
    assert p.songs == [i for i in want if i != 37]


def test_refused_songs_keep_the_old_ones():
    p = Fake([8, 9], bad={1, 2})
    assert p.fill(0, [1, 2]) == [1, 2]
    assert p.songs == [8, 9]
    p = Fake([8, 9], bad={1})
    assert p.fill(0, [1, 2], partial=True) == [1]
    assert p.songs == [2]


def test_read_csv(tmp_path):
    f = tmp_path / "Mix.csv"
    f.write_text("title,artist,album\nA,B,C\n", encoding="utf-8")
    [p] = read(f)
    assert p["name"] == "Mix" and key(p["tracks"][0]) == "x:A\tB\tC"


def test_read_hezel(tmp_path):
    import zipfile

    a = {"name": "A", "artistName": "B", "albumName": "C", "catalogID": "12"}
    data = {
        "playlists": [
            {"attributes": {"name": "P"}, "relationships": {"tracks": {"data": [{"attributes": a}]}}}
        ]
    }
    f = tmp_path / "b.hezel"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("backup.json", json.dumps(data))
    assert key(read(f)[0]["tracks"][0]) == "12"


def test_throttling_stops_at_once(monkeypatch):
    p, sent = NetEase.__new__(NetEase), []
    monkeypatch.setattr(p, "_wait", lambda: None, raising=False)
    monkeypatch.setattr(
        p, "_send", lambda *a: sent.append(a) or {"code": -462, "message": "later"}, raising=False
    )
    with pytest.raises(Throttled):
        p.call("cloudsearch/get/web", {})
    assert len(sent) == 1


def test_netease_titles_lose_their_emoji():
    assert NetEase.title("起飞🛫️🚀") == "起飞"
    assert NetEase.title("🚀") == "Playlist"
    assert NetEase.title("Lofi Girl - beats to relax/study to") == "Lofi Girl - beats to relax/study to"


def test_netease_reads_every_page():
    p, asked = NetEase.__new__(NetEase), []
    p.uid = 1

    def call(path, data):
        asked.append(data["offset"])
        row = {"id": len(asked), "name": "x", "creator": {"userId": 1}, "privacy": 10}
        return {"playlist": [row], "more": len(asked) < 3}

    p.call = call
    assert [q["id"] for q in p.playlists()] == [1, 2, 3]
    assert asked == [0, 1, 2]


def test_spotify_puts_the_old_songs_back_when_a_later_batch_fails():
    from ferry.spotify import Spotify

    p, there = Spotify.__new__(Spotify), ["old"]
    p.items = lambda pid: list(there)

    def call(method, path, body, retry=True):
        if method == "PUT":
            there[:] = body["uris"]
        else:
            raise RuntimeError("refused")

    p.call = call
    with pytest.raises(RuntimeError):
        p.fill("x", [str(i) for i in range(101)])
    assert there == ["old"]
