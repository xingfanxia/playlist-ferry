"""match -> report -> push against a small in-memory service."""

import json
import types

import pytest

from ferry import apple, applemusic, cli, service, sources


class Service(service.Service):
    batch = 100

    def __init__(self, overwrites=True, bad=()):
        self.lists, self.names, self.overwrites, self.bad = {}, {}, overwrites, set(bad)
        self.public, self.made = set(), 0

    def add(self, name, items):
        pid = f"p{self.made}"
        self.made += 1
        self.lists[pid], self.names[pid] = list(items), name
        return pid

    def library(self):
        return [
            {"id": p, "name": self.names[p], "public": p in self.public, "kind": "mine"} for p in self.lists
        ]

    def items(self, pid):
        return list(self.lists[pid])

    title = staticmethod(lambda name: name)

    def create(self, name, public=False):
        return self.add(name, [])

    def delete(self, pid):
        del self.lists[pid]

    def fill(self, pid, ids, partial=False):
        refused = [i for i in ids if i in self.bad]
        if not (refused and self.lists[pid] and not partial):
            self.lists[pid] = [i for i in ids if i not in self.bad]
        return refused

    def equivalents(self, cids):
        return {c: self.song(c) for c in cids if c == "1"}

    def search(self, query):
        return [self.song("1"), self.song("2")]

    @staticmethod
    def song(i):
        title = {"1": "One", "2": "Two"}[i]
        return {
            "id": "s" + i,
            "titles": [title],
            "artists": [["Who"]],
            "album": "A",
            "ms": 0,
            "playable": True,
        }


@pytest.fixture
def go(tmp_path, monkeypatch):
    export = tmp_path / "Mix.csv"
    export.write_text("title,artist,album\nOne,Who,A\nTwo,Who,A\n", encoding="utf-8")
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)

    def run(command, service, to="netease", **more):
        monkeypatch.setattr(cli, "connect", lambda args: service)
        args = {"to": to, "export": export, "only": None, "work": tmp_path / "w", "jobs": 1}
        args |= {"replace": False, "partial": False, "public": False, "dry_run": False} | more
        command(types.SimpleNamespace(**args))

    run.work = tmp_path / "w"
    return run


def test_replace_and_verify(go):
    s = Service()
    pid = s.add("Mix", ["old"])
    go(cli.match, s)
    go(cli.push, s)
    assert s.lists[pid] == ["old"]
    go(cli.push, s, replace=True)
    assert s.lists[pid] == ["s1", "s2"]


def test_unfinished_match_never_overwrites(go):
    s = Service()
    pid = s.add("Mix", ["old"])
    go(cli.match, s)
    done = json.loads((go.work / "netease.json").read_text())
    done.popitem()
    (go.work / "netease.json").write_text(json.dumps(done))
    with pytest.raises(SystemExit):
        go(cli.push, s, replace=True)
    assert s.lists[pid] == ["old"]


def test_refused_songs_keep_the_old_playlist(go):
    s = Service(bad={"s2"})
    pid = s.add("Mix", ["old"])
    go(cli.match, s)
    with pytest.raises(SystemExit):
        go(cli.push, s, replace=True)
    assert s.lists[pid] == ["old"]
    with pytest.raises(SystemExit):
        go(cli.push, s, replace=True, partial=True)
    assert s.lists[pid] == ["s1"]


def test_interrupted_push_goes_on(go):
    s = Service()
    go(cli.match, s)
    fill = s.fill

    def half(pid, ids, partial=False):
        s.lists[pid] = ids[:1]
        raise RuntimeError("connection lost")

    s.fill = half
    with pytest.raises(SystemExit):
        go(cli.push, s)
    s.fill = fill
    go(cli.push, s)
    [songs] = s.lists.values()
    assert songs == ["s1", "s2"]
    assert json.loads((go.work / "netease-unfinished.json").read_text()) == {}


def test_apple_results_do_not_mix_with_the_names(go, monkeypatch):
    monkeypatch.setattr(applemusic, "storefront", lambda: "cn")
    monkeypatch.setattr(apple, "enrich", lambda ids, known: {"9": {"us": ["One", "Who", "A", 1000]}, "8": {}})
    s = Service(overwrites=False)
    go(cli.match, s, to="apple")
    assert json.loads((go.work / "names.json").read_text()).keys() == {"9", "8"}
    assert len(json.loads((go.work / "apple-cn.json").read_text())) == 2
    go(cli.push, s, to="apple")
    assert len(s.lists) == 1


def test_apple_playlist_in_another_order_is_left_alone(go, monkeypatch):
    monkeypatch.setattr(applemusic, "storefront", lambda: "cn")
    s = Service(overwrites=False)
    pid = s.add("Mix", ["s2"])
    go(cli.match, s, to="apple")
    with pytest.raises(SystemExit):
        go(cli.push, s, to="apple")
    assert s.lists[pid] == ["s2"]


def test_restore_refuses_apple(monkeypatch, tmp_path):
    f = tmp_path / "b.json"
    f.write_text(json.dumps({"id": "p", "name": "x", "items": ["1"]}))
    monkeypatch.setattr(cli, "connect", lambda args: Service(overwrites=False))
    with pytest.raises(SystemExit):
        cli.restore(types.SimpleNamespace(backup=[f], to="apple", partial=False))


def test_apple_skips_what_cannot_be_played(go, monkeypatch):
    monkeypatch.setattr(applemusic, "storefront", lambda: "cn")
    s = Service(overwrites=False)
    s.takes_unplayable = False
    s.search = lambda q: [Service.song("1") | {"playable": False}, Service.song("2")]
    go(cli.match, s, to="apple")
    go(cli.push, s, to="apple")
    assert list(s.lists.values()) == [["s2"]]


def test_netease_says_how_to_sign_in(monkeypatch, tmp_path):
    from ferry.netease import NetEase

    monkeypatch.delenv("NETEASE_COOKIE", raising=False)
    with pytest.raises(RuntimeError, match="--cookie-file"):
        NetEase(tmp_path / "none")


def _run(command, service, tmp_path, monkeypatch, to="netease", **more):
    monkeypatch.setattr(cli, "connect", lambda args: service)
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    command(types.SimpleNamespace(to=to, work=tmp_path, **more))


def test_clear_backs_up_and_restore_brings_it_back(tmp_path, monkeypatch):
    s = Service()
    s.add("Old", ["a", "b"])
    s.add("Other", ["c"])
    _run(cli.clear, s, tmp_path, monkeypatch, yes=True, keep=None)
    assert s.lists == {}
    [old] = [f for f in (tmp_path / "backups").iterdir() if json.loads(f.read_text())["name"] == "Old"]
    for _ in range(2):  # a second run finds the one it made
        _run(cli.restore, s, tmp_path, monkeypatch, backup=[old], partial=False)
        assert list(s.lists.values()) == [["a", "b"]]


def test_clear_asks_first(tmp_path, monkeypatch):
    s = Service()
    s.add("Old", ["a"])
    monkeypatch.setattr("builtins.input", lambda _: "no")
    with pytest.raises(SystemExit):
        _run(cli.clear, s, tmp_path, monkeypatch, yes=False, keep=None)
    assert list(s.lists.values()) == [["a"]]


def test_clear_stops_when_a_playlist_changed(tmp_path, monkeypatch):
    s = Service()
    pid = s.add("Old", ["a"])
    monkeypatch.setattr("builtins.input", lambda _: s.lists[pid].append("new") or "netease")
    with pytest.raises(SystemExit):
        _run(cli.clear, s, tmp_path, monkeypatch, yes=False, keep=None)
    assert s.lists[pid] == ["a", "new"]


def test_empty_namesakes_do_not_stop_a_push(go):
    s = Service()
    s.add("Mix", [])
    s.add("Mix", [])
    go(cli.match, s)
    go(cli.push, s)
    assert sorted(s.lists.values()) == [[], ["s1", "s2"]]


def test_refused_restore_keeps_what_is_there(tmp_path, monkeypatch):
    s = Service(bad={"gone"})
    pid = s.add("Mix", ["now"])
    f = tmp_path / "b.json"
    f.write_text(json.dumps({"to": "netease", "id": pid, "name": "Mix", "items": ["gone"]}))
    with pytest.raises(SystemExit):
        _run(cli.restore, s, tmp_path, monkeypatch, backup=[f], partial=False)
    assert s.lists[pid] == ["now"]
    with pytest.raises(SystemExit):
        _run(cli.restore, s, tmp_path, monkeypatch, to="spotify", backup=[f], partial=False)
    assert len(s.lists) == 1


def test_a_public_empty_playlist_is_not_filled(go):
    s = Service()
    s.public.add(s.add("Mix", []))
    go(cli.match, s)
    go(cli.push, s)
    assert s.lists == {"p0": [], "p1": ["s1", "s2"]}


def test_songs_added_after_an_interruption_are_safe(go):
    s = Service()
    go(cli.match, s)
    fill = s.fill

    def half(pid, ids, partial=False):
        s.lists[pid] = ids[:1]
        raise RuntimeError("connection lost")

    s.fill = half
    with pytest.raises(SystemExit):
        go(cli.push, s)
    s.fill = fill
    s.lists["p0"].append("by hand")
    go(cli.push, s)
    assert s.lists["p0"] == ["s1", "by hand"]


def test_what_no_backup_can_restore_is_not_deleted(go, tmp_path, monkeypatch):
    s = Service()
    s.restorable = lambda i: i != "local file"
    pid = s.add("Mix", ["local file"])
    go(cli.match, s)
    with pytest.raises(SystemExit):
        go(cli.push, s, replace=True)
    with pytest.raises(SystemExit):
        _run(cli.clear, s, tmp_path, monkeypatch, yes=True, keep=None)
    assert s.lists[pid] == ["local file"]


def test_clear_can_spare_what_an_export_names(tmp_path, monkeypatch):
    s = Service()
    s.add("Mix", ["a"])
    s.add("Old", ["b"])
    export = tmp_path / "Mix.csv"
    export.write_text("title,artist\nOne,Who\n", encoding="utf-8")
    _run(cli.clear, s, tmp_path, monkeypatch, yes=True, keep=export)
    assert [s.names[p] for p in s.lists] == ["Mix"]


@pytest.mark.parametrize("name", ["all.json", "all.csv"])
def test_read_saves_what_match_can_use(tmp_path, monkeypatch, name, capsys):
    s = Service()
    s.add("A", ["1"])
    s.add("B", ["1", "2"])
    row = {"1": sources.track("One", "Who", "X", "123", 61000), "2": sources.track("二", "谁")}
    s.tracks = lambda pid: [row[i] for i in s.lists[pid]]
    _run(cli.read, s, tmp_path, monkeypatch, only=None, all=False, out=tmp_path / name)
    want = [{"name": "A", "tracks": [row["1"]]}, {"name": "B", "tracks": [row["1"], row["2"]]}]
    assert sources.read(tmp_path / name) == want
    _run(cli.read, s, tmp_path, monkeypatch, only=["B"], all=False, out=None)
    assert "One - Who  [X] 1:01" in capsys.readouterr().out
