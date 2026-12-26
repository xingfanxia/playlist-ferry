"""Cases that went wrong, or nearly did, on a real library."""

import pytest

from ferry.matching import Song, find, learn_aliases


def song(name, artist, album="", ms=0, **more):
    return Song({"name": name, "artist": artist, "album": album, "cid": "", "ms": ms}, **more)


def hit(title, artist, album="", ms=0, playable=True):
    return {
        "id": f"{title}|{artist}",
        "titles": [title],
        "artists": [[a] for a in artist.split("/")],
        "album": album,
        "ms": ms,
        "playable": playable,
    }


def pick(s, *hits):
    r = find(s, lambda _: list(hits))
    return r["id"] if r["status"] in ("high", "mid") else None


def test_traditional_and_simplified_are_the_same_title():
    assert pick(
        song("連名帶姓", "張惠妹", "偷故事的人", 333000), hit("连名带姓", "张惠妹", "偷故事的人", 333200)
    )


def test_artist_alias_is_learnt_from_the_library():
    names = {"1": {"us": ["Nocturne", "Jay Chou", "", 1], "cn": ["夜曲", "周杰伦", "", 1]}}
    aliases = learn_aliases(names)
    s = song("半島鐵盒", "Jay Chou", "八度空間", aliases=aliases)
    assert "半島鐵盒 周杰伦" in s.queries()
    assert pick(s, hit("半岛铁盒", "周杰伦", "八度空间", 317000))


@pytest.mark.parametrize("other", ["悟空 (Live版)", "悟空 (伴奏)", "悟空 (DJ版)", "悟空 (翻唱)"])
def test_another_version_is_not_the_song(other):
    assert pick(song("悟空", "戴荃", "悟空 - Single", 241000), hit(other, "戴荃", "悟空", 241000)) is None


def test_live_is_fine_when_the_album_is_live():
    s = song("Creep", "Radiohead", "Live at the Astoria", 239000)
    assert pick(s, hit("Creep (Live)", "Radiohead", "Live at the Astoria", 239000))


def test_same_title_by_someone_else():
    s = song("想自由", "林宥嘉", "美妙生活", 264000)
    assert pick(s, hit("想自由", "王翊恩", "想自由", 210000)) is None
    # a single named after the song does not vouch for the singer either
    assert pick(song("尽头", "照妖镜", "尽头 - Single"), hit("尽头", "千万千", "尽头", 200000)) is None


def test_same_artist_and_title_but_another_recording():
    s = song("Exact Details", "Aska Yang", "Pure", 250000)
    assert pick(s, hit("Exact Details", "Aska Yang", "Greatest", 300000)) is None


def test_playable_copy_wins():
    s = song("Thunder", "Imagine Dragons", "Evolve", 187000)
    grey, ok = (
        hit("Thunder", "Imagine Dragons", "Evolve", 187000, False),
        hit("Thunder ", "Imagine Dragons", "Hits", 187000),
    )
    assert pick(s, grey, ok) == ok["id"]


def test_nothing_found():
    assert find(song("x", "y"), lambda _: [])["status"] == "none"


def test_neighbouring_track_on_the_same_album():
    s = song("怒放的生命", "汪峰", "怒放的生命", 272000)
    assert pick(s, hit("碎梦", "汪峰", "怒放的生命", 272300)) is None
    s = song("Nutcracker Suite, Op. 71a: Russian Dance", "Berlin Philharmonic", "Christmas", 65000)
    assert (
        pick(s, hit("Nutcracker Suite, Op.71a: Chinese Dance", "Berlin Philharmonic", "Nutcracker", 69000))
        is None
    )


def test_translated_title():
    s = song("When I Look At You", "李荣浩", "嗯", 201000)
    assert pick(s, hit("我看着你的时候", "李荣浩", "嗯", 201000))


def test_nested_brackets():
    s = song("Shots (Acoustic / Live from Vegas)", "Imagine Dragons", "Shots - EP", 233000)
    assert pick(s, hit("Shots (Acoustic (Piano) / Live From Vegas)", "Imagine Dragons", "Shots", 233000))


def test_concert_album_gives_a_live_recording_away():
    s = song("起风了", "周深", "起风了", 0)
    assert pick(s, hit("起风了", "周深", "巡回演唱会 Live", 0)) is None


def test_other_singer_without_a_length_is_not_enough():
    s = song("Song", "Someone", "Shared Album", 0)
    assert pick(s, hit("Song", "Entirely Different", "Shared Album", 0)) is None
