"""Apple Music as a destination, for moving playlists to another Apple account or country.

Needs a MusicKit key from your own Apple developer account. The person signs in on Apple's
page; this tool only ever sees the music user token Apple hands back.
"""

import base64
import gzip
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from .service import Service
from .sources import track

API = "https://api.music.apple.com"
PORT = 8898
CONFIG = (
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "playlist-ferry" / "applemusic.json"
)
PAGE = """<!doctype html><meta charset="utf-8"><title>playlist-ferry</title>
<style>body{font:17px/1.6 -apple-system,sans-serif;max-width:32em;margin:15vh auto;padding:0 1em}
button{font:inherit;padding:.6em 1.4em;border:0;border-radius:.6em;background:#fa233b;color:#fff}</style>
<h1>Apple Music</h1>
<p>请用<b>要导入到的那个账号</b>登录。<br>Sign in with the account the playlists should go <b>to</b>.</p>
<button id="go" disabled>登录 / Sign in</button><p id="said"></p>
<script>
const go = document.getElementById("go"), said = document.getElementById("said");
document.addEventListener("musickitloaded", async () => {
  try {
    await MusicKit.configure({developerToken: "%(token)s", app: {name: "playlist-ferry", build: "1"}});
    const music = MusicKit.getInstance();
    if (music.isAuthorized) await music.unauthorize();
    go.disabled = false;
    go.onclick = async () => {
      try {
        const token = await music.authorize();
        const r = await fetch("/token?state=%(state)s", {method: "POST", body: token});
        said.textContent = r.ok ? "好了，可以关掉这个页面。Done, you can close this tab." : "没收到，请重试。";
      } catch (e) { said.textContent = String(e); }
    };
  } catch (e) { said.textContent = String(e); }
});
</script>
<script src="https://js-cdn.music.apple.com/musickit/v3/musickit.js" async></script>
"""


def _plain(raw):
    """Apple gzips some answers without being asked to."""
    return gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def developer_token(key_file, key_id, team_id, hours=12):
    """An ES256 JWT signed with the MusicKit key."""
    now = int(time.time())
    parts = [{"alg": "ES256", "kid": key_id}, {"iss": team_id, "iat": now, "exp": now + hours * 3600}]
    text = ".".join(_b64(json.dumps(p).encode()) for p in parts)
    key = serialization.load_pem_private_key(Path(key_file).expanduser().read_bytes(), None)
    r, s = utils.decode_dss_signature(key.sign(text.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{text}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def login(key_file, key_id, team_id, open_browser=True):
    token, state, got = developer_token(key_file, key_id, team_id), secrets.token_urlsafe(16), []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self, code, body=b"", kind="text/plain"):
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != f"/?state={state}":  # nobody else gets the developer token
                return self._answer(404)
            self._answer(200, (PAGE % {"token": token, "state": state}).encode(), "text/html")

        def do_POST(self):
            size = int(self.headers.get("Content-Length") or 0)
            if self.path != f"/token?state={state}" or not 0 < size < 10_000:
                return self._answer(404)
            got.append(self.rfile.read(size).decode().strip())
            self._answer(200)

        def log_message(self, *_):
            pass

    url = f"http://127.0.0.1:{PORT}/?state={state}"
    with http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as server:
        server.timeout = 1
        print(f"Sign in with the account to import into:\n{url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        deadline = time.time() + 900
        while not got and time.time() < deadline:
            server.handle_request()
        time.sleep(1)  # let the page hear that it worked
    if not got:
        raise RuntimeError("Apple Music sign-in did not finish: timed out")
    CONFIG.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    kept = {
        "key_file": str(Path(key_file).expanduser().resolve()),
        "key_id": key_id,
        "team_id": team_id,
        "user_token": got[0],
    }
    fd = os.open(CONFIG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(kept, f)
    kept["store"] = AppleMusic().store
    with open(CONFIG, "w") as f:  # keeps the private mode set above
        json.dump(kept, f)
    print(f"signed in, store: {kept['store']}")


def storefront():
    """The country of the account signed in to, such as "cn"."""
    if not CONFIG.exists():
        raise RuntimeError("run `ferry login apple` first")
    return json.loads(CONFIG.read_text())["store"]


class AppleMusic(Service):
    name = "apple"
    batch = 100
    takes_unplayable = False  # not addable
    overwrites = False  # Apple's API can create and append, not remove or reorder

    def __init__(self, per_second=5):
        if not CONFIG.exists():
            raise RuntimeError("run `ferry login apple` first")
        c = json.loads(CONFIG.read_text())
        self.headers = {
            "Authorization": "Bearer " + developer_token(c["key_file"], c["key_id"], c["team_id"]),
            "Music-User-Token": c["user_token"],
            "Content-Type": "application/json",
        }
        self.gap, self.next, self.lock = 1 / per_second, 0.0, threading.Lock()
        self.store = self.call("GET", "/v1/me/storefront")["data"][0]["id"]

    def _wait(self):
        with self.lock:
            now = time.time()
            self.next = max(self.next, now) + self.gap
            pause = self.next - self.gap - now
        time.sleep(max(0, pause))

    def call(self, method, path, body=None, retry=True):
        for attempt in range(5):
            self._wait()
            try:
                data = json.dumps(body).encode() if body is not None else None
                req = urllib.request.Request(API + path, data=data, headers=self.headers, method=method)
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(_plain(r.read()) or b"{}")
            except urllib.error.HTTPError as e:
                text = _plain(e.read()).decode(errors="replace")
                error = RuntimeError(f"{method} {path.split('?')[0]}: {e.code} {text[:200]}")
                error.code = e.code
                # A key made minutes ago is not known to all of Apple's servers, so a 401 can pass. Neither
                # that nor a 429 did anything, so even a write may be sent again.
                if e.code not in (401, 429) and (e.code < 500 or not retry):
                    raise error from e
            except OSError as e:
                if not retry:  # a write whose reply got lost may have worked
                    raise
                error = e
            if attempt < 4:
                with self.lock:
                    self.next = max(self.next, time.time() + 3 * (attempt + 1))
        raise error

    @staticmethod
    def _candidate(s):
        a = s["attributes"]
        return {
            "id": s["id"],
            "titles": [a["name"]],
            "artists": [[a["artistName"]]],
            "album": a.get("albumName") or "",
            "ms": a.get("durationInMillis") or 0,
            "playable": "playParams" in a,
        }

    def equivalents(self, cids):
        """The same recordings in this account's store, as Apple itself pairs them: ``{cid: candidate}``."""
        found, cids = {}, list(cids)
        for i in range(0, len(cids), self.batch):
            q = urllib.parse.urlencode({"filter[equivalents]": ",".join(cids[i : i + self.batch])})
            body = self.call("GET", f"/v1/catalog/{self.store}/songs?{q}")
            songs = {s["id"]: self._candidate(s) for s in body.get("data") or []}
            pairs = ((body.get("meta") or {}).get("filters") or {}).get("equivalents") or {}
            for cid, same in pairs.items():
                hits = [songs[s["id"]] for s in same if s["id"] in songs]
                if hits:
                    found[cid] = max(hits, key=lambda c: c["playable"])
        return found

    def search(self, query):
        q = urllib.parse.urlencode({"term": query, "types": "songs", "limit": 20})
        body = self.call("GET", f"/v1/catalog/{self.store}/search?{q}")
        return [self._candidate(s) for s in body["results"].get("songs", {}).get("data", [])]

    def _pages(self, path):
        while path:
            body = self.call("GET", path)
            yield from body.get("data") or []
            path = body.get("next")
            if path and "limit=" not in path:
                path += "&limit=100"

    def library(self):
        rows = self._pages("/v1/me/library/playlists?limit=100")
        return [
            {
                "id": p["id"],
                "name": p["attributes"].get("name", ""),
                "public": bool(p["attributes"].get("isPublic")),
                "kind": "mine" if p["attributes"].get("canEdit") else "followed",
            }
            for p in rows
        ]

    def items(self, pid):
        params = [a.get("playParams") or {} for a in self._rows(pid)]
        return [p.get("catalogId") or p.get("id") for p in params]

    def tracks(self, pid):
        return [
            track(
                a.get("name"),
                a.get("artistName"),
                a.get("albumName"),
                (a.get("playParams") or {}).get("catalogId"),
                a.get("durationInMillis"),
            )
            for a in self._rows(pid)
        ]

    def _rows(self, pid):
        path = f"/v1/me/library/playlists/{pid}/tracks?limit=100"
        try:
            return [r["attributes"] for r in self._pages(path)]
        except RuntimeError as e:
            if getattr(e, "code", 0) == 404:  # how Apple says "empty"
                return []
            raise

    @staticmethod
    def title(name):
        return name

    def create(self, name, public=False):
        body = {"attributes": {"name": name, "isPublic": public}}
        return self.call("POST", "/v1/me/library/playlists", body, retry=False)["data"][0]["id"]

    def fill(self, pid, ids, partial=False):
        """Append the rest of ``ids``; the playlist must hold the start of it. Returns what never showed up."""
        have = self.items(pid)
        if not self.same(have, ids[: len(have)]):
            raise RuntimeError("the playlist holds other songs, or the same ones in another order")
        add = ids[len(have) :]
        for i in range(0, len(add), self.batch):
            rows = [{"id": s, "type": "songs"} for s in add[i : i + self.batch]]
            try:
                self.call("POST", f"/v1/me/library/playlists/{pid}/tracks", {"data": rows}, retry=False)
            except (OSError, RuntimeError) as e:
                # Apple also says 500 when the songs did get in. Look before sending anything twice.
                if getattr(e, "code", 500) < 500 or self._missing(pid, ids[: len(have) + i + len(rows)]):
                    raise
        return self._missing(pid, ids)

    def same(self, there, ids):
        """Apple files some songs under another ID of the same recording, so differing IDs are looked up."""
        if len(there) != len(ids):
            return False
        odd = [(t, i) for t, i in zip(there, ids, strict=True) if t != i]
        if not odd or not all(t for t, _ in odd):
            return not odd
        codes = self._isrc(sorted({x for pair in odd for x in pair}))
        return all(codes.get(t) and codes.get(t) == codes.get(i) for t, i in odd)

    def _isrc(self, ids):
        """The international code of each recording: ``{id: isrc}``."""
        found = {}
        for i in range(0, len(ids), self.batch):
            body = self.call("GET", f"/v1/catalog/{self.store}/songs?ids={','.join(ids[i : i + self.batch])}")
            found |= {s["id"]: s["attributes"].get("isrc") for s in body.get("data") or []}
        return found

    def _missing(self, pid, ids):
        """What is not in the playlist after giving new songs time to appear."""
        for wait in (0, *[3] * 9):
            time.sleep(wait)
            there = self.items(pid)
            if self.same(there[: len(ids)], ids):
                return []
        return [i for i in ids if i not in there]
