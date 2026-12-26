"""NetEase Cloud Music through the web player's own API, with your login cookie."""

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .service import Service
from .sources import track

ENJI = Path.home() / "Library/Application Support/Enji/cookie.txt"
_N = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e417629ec4ee341"
    "f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424d813cfe4875d3e82"
    "047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7",
    16,
)
_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131 Safari/537.36"

# How NetEase's desktop app introduces itself.
_DESKTOP = {
    "os": "pc",
    "appver": "3.1.17.204416",
    "osver": "Microsoft-Windows-10-Professional-build-19045-64bit",
    "channel": "netease",
    "versioncode": "140",
    "resolution": "1920x1080",
}
_DESKTOP_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Safari/537.36 Chrome/91.0.4472.164 NeteaseMusicDesktop/3.0.18.203152"
)

THROTTLED = (405, 406, -460, -462)  # "too often" and "your network looks risky, try again later"


class Throttled(RuntimeError):
    """NetEase asked us to come back later. Pressing on puts the account at risk."""


class NetEaseError(RuntimeError):
    def __init__(self, path, body):
        self.code = body.get("code")
        super().__init__(f"{path}: {self.code} {body.get('message') or body.get('msg') or ''}")


def _aes(text, k):
    raw = text if isinstance(text, bytes) else text.encode()
    pad = 16 - len(raw) % 16
    enc = Cipher(algorithms.AES(k.encode()), modes.CBC(b"0102030405060708")).encryptor()
    return base64.b64encode(enc.update(raw + bytes([pad]) * pad) + enc.finalize())


def _eapi(path, data):
    """The desktop app's format: signed, then AES-ECB in hex."""
    url, text = f"/api/{path}", json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    sign = hashlib.md5(f"nobody{url}use{text}md5forencrypt".encode()).hexdigest()
    raw = f"{url}-36cd479b6b5-{text}-36cd479b6b5-{sign}".encode()
    pad = 16 - len(raw) % 16
    enc = Cipher(algorithms.AES(b"e82ckenh8dichen8"), modes.ECB()).encryptor()
    return (enc.update(raw + bytes([pad]) * pad) + enc.finalize()).hex().upper()


class NetEase(Service):
    name = "netease"
    batch = 200

    def __init__(self, cookie_file=None, per_second=2):
        text = os.environ.get("NETEASE_COOKIE")
        if not text:
            file = Path(cookie_file or ENJI)
            if not file.exists():
                raise RuntimeError(
                    f"not signed in to NetEase ({file} is missing): pass --cookie-file or set NETEASE_COOKIE"
                )
            text = file.read_text()
        self.cookies = dict(re.findall(r"(MUSIC_U|__csrf|NMTID)=([^;\s]+)", text)) | {"os": "pc"}
        if "MUSIC_U" not in self.cookies:
            raise RuntimeError("no MUSIC_U cookie found: sign in first")
        self.gap, self.next, self.lock = 1 / per_second, 0.0, threading.Lock()
        self.device = hashlib.sha256(f"playlist-ferry {uuid.getnode()}".encode()).hexdigest()[:52].upper()
        account = self.call("w/nuser/account/get", {}).get("account")
        if not account:
            raise RuntimeError("the NetEase cookie has expired: sign in again")
        self.uid = account["id"]

    def _wait(self):
        with self.lock:
            now = time.time()
            self.next = max(self.next, now) + self.gap
            pause = self.next - self.gap - now
        time.sleep(max(0, pause))

    def _send(self, path, data):
        csrf = self.cookies.get("__csrf", "")
        secret = secrets.token_hex(8)
        params = _aes(_aes(json.dumps(data | {"csrf_token": csrf}), "0CoJUm6Qyw8W8jud"), secret).decode()
        key = f"{pow(int(secret[::-1].encode().hex(), 16), 0x10001, _N):0256x}"
        req = urllib.request.Request(
            f"https://music.163.com/weapi/{path}?csrf_token={csrf}",
            data=urllib.parse.urlencode({"params": params, "encSecKey": key}).encode(),
            headers={
                "User-Agent": _AGENT,
                "Referer": "https://music.163.com/",
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()),
            },
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def _send_desktop(self, path, data):
        """Changing a playlist's songs only works from the apps: the web player's format gets a -462."""
        now = time.time()
        header = _DESKTOP | {
            "deviceId": self.device,
            "buildver": str(int(now)),
            "requestId": f"{int(now * 1000)}_{secrets.randbelow(1000):04}",
            "__csrf": self.cookies.get("__csrf", ""),
            "MUSIC_U": self.cookies["MUSIC_U"],
        }
        req = urllib.request.Request(
            f"https://interface.music.163.com/eapi/{path}",
            data=urllib.parse.urlencode(
                {"params": _eapi(path, data | {"header": header, "e_r": False})}
            ).encode(),
            headers={
                "User-Agent": _DESKTOP_AGENT,
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": "; ".join(f"{k}={urllib.parse.quote(v, safe='')}" for k, v in header.items()),
            },
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def call(self, path, data, retry=True, desktop=False):
        """POST and expect code 200. Writes pass ``retry=False``: a lost reply may still have worked."""
        for attempt in range(6 if retry else 1):
            self._wait()
            try:
                body = (self._send_desktop if desktop else self._send)(path, data)
                if body.get("code") == 200:
                    return body
                error = NetEaseError(path, body)
                if error.code in THROTTLED:
                    raise Throttled(
                        f"NetEase says to try again later ({error}). Wait an hour or more, then rerun."
                    )
            except (OSError, json.JSONDecodeError) as e:
                error = e
            if retry and attempt < 5:
                with self.lock:  # slow everyone down, not only this thread
                    self.next = max(self.next, time.time() + 3 * (attempt + 1))
        raise error

    def search(self, query):
        body = self.call("cloudsearch/get/web", {"s": query, "type": 1, "limit": 20, "offset": 0})
        return [self._candidate(s) for s in (body.get("result") or {}).get("songs") or []]

    @staticmethod
    def _candidate(s):
        blocked = (s.get("privilege") or {}).get("st", 0) < 0 or s.get("noCopyrightRcmd") is not None
        return {
            "id": s["id"],
            "titles": [s["name"], *(s.get("tns") or []), *(s.get("alia") or [])],
            "artists": [[a["name"] or "", *(a.get("tns") or []), *(a.get("alias") or [])] for a in s["ar"]],
            "album": (s.get("al") or {}).get("name") or "",
            "ms": s.get("dt") or 0,
            "playable": not blocked,
        }

    def library(self):
        rows, more = [], True
        while more:
            body = self.call("user/playlist", {"uid": self.uid, "limit": 1000, "offset": len(rows)})
            rows += body["playlist"]
            more = body.get("more") and body["playlist"]
        return [
            {
                "id": p["id"],
                "name": p["name"],
                "public": p.get("privacy") == 0,
                "kind": "followed"
                if p["creator"]["userId"] != self.uid
                else "liked"
                if p.get("specialType") == 5
                else "mine",
            }
            for p in rows
        ]

    def items(self, pid):
        body = self.call("v6/playlist/detail", {"id": pid, "n": 0, "s": 0})
        return [t["id"] for t in body["playlist"]["trackIds"]]

    def tracks(self, pid):
        ids, songs = self.items(pid), {}
        for i in range(0, len(ids), 500):
            asked = json.dumps([{"id": s} for s in ids[i : i + 500]])
            for s in self.call("v3/song/detail", {"c": asked})["songs"]:
                artists = ", ".join(a["name"] or "" for a in s["ar"])
                songs[s["id"]] = track(s["name"], artists, (s.get("al") or {}).get("name"), ms=s.get("dt"))
        return [songs[i] for i in ids if i in songs]

    @staticmethod
    def title(name):
        """NetEase takes 40 characters and refuses emoji."""
        kept = "".join(
            c for c in name if unicodedata.category(c) not in ("So", "Sk", "Cs") and c not in "\ufe0f\u200d"
        )
        return " ".join(kept.split())[:40] or "Playlist"

    def create(self, name, public=False):
        body = self.call(
            "playlist/create",
            {"name": name, "privacy": "0" if public else "10"},
            retry=False,
        )
        return body.get("id") or body["playlist"]["id"]

    def delete(self, pid):
        self.call("playlist/remove", {"ids": f"[{pid}]"}, retry=False)

    def _edit(self, op, pid, ids):
        data = {"op": op, "pid": pid, "trackIds": json.dumps(ids), "imme": "true"}
        body = self.call("playlist/manipulate/tracks", data, retry=False, desktop=True)
        time.sleep(2)
        return body

    def _add(self, pid, ids, refused):
        """One bad song fails its whole batch, so halve the batch until it stands alone."""
        try:
            self._edit("add", pid, ids)
        except NetEaseError as e:
            if e.code == 301:  # signed out: not the song's fault
                raise
            if len(ids) == 1:
                refused.append(ids[0])
                return
            half = len(ids) // 2
            self._add(pid, ids[:half], refused)
            self._add(pid, ids[half:], refused)

    def fill(self, pid, ids, partial=False):
        """Make the playlist hold exactly ``ids`` in order. Returns the songs that did not get in.

        If any did not, the old songs stay too, unless ``partial`` says to go on without them.
        """
        have, want, refused = self.items(pid), set(ids), []
        add = [i for i in ids if i not in set(have)]
        for i in range(0, len(add), self.batch):
            self._add(pid, add[i : i + self.batch], refused)
        now = set(self.items(pid))
        refused = [i for i in ids if i not in now]
        drop = [i for i in have if i not in want]
        if drop and refused and not partial:
            return refused
        for i in range(0, len(drop), self.batch):
            self._edit("del", pid, drop[i : i + self.batch])
        order = [i for i in ids if i in now]
        if order and self.items(pid) != order:
            self._edit("update", pid, order)
        return refused
