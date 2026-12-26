"""Spotify Web API, signed in with your own client ID (Authorization Code + PKCE, no secret)."""

import base64
import hashlib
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

from .service import Service
from .sources import track

REDIRECT = "http://127.0.0.1:8899/callback"
SCOPES = "playlist-read-private playlist-modify-private playlist-modify-public"
TOKEN = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "playlist-ferry" / "spotify.json"


class QuotaExceeded(RuntimeError):
    pass


def _post_token(form):
    data = urllib.parse.urlencode(form).encode()
    with urllib.request.urlopen("https://accounts.spotify.com/api/token", data=data, timeout=30) as r:
        return json.loads(r.read())


def login(client_id, open_browser=True):
    """Ask in the browser once; keep the refresh token in a private file."""
    verifier, state, got = secrets.token_urlsafe(64), secrets.token_urlsafe(16), {}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            ok = url.path == "/callback" and query.get("state") == state
            if ok:
                got.update(query)
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. You can close this tab." if ok else b"")

        def log_message(self, *_):
            pass

    query = {"client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT, "scope": SCOPES}
    query |= {"state": state, "code_challenge_method": "S256", "code_challenge": challenge}
    url = "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode(query)
    with http.server.HTTPServer(("127.0.0.1", 8899), Handler) as server:
        server.timeout = 1
        print(f"Allow access in your browser:\n{url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        deadline = time.time() + 600
        while not got and time.time() < deadline:
            server.handle_request()
    if "code" not in got:
        raise RuntimeError(f"Spotify sign-in did not finish: {got.get('error', 'timed out')}")
    form = {"grant_type": "authorization_code", "code": got["code"], "redirect_uri": REDIRECT}
    _save(client_id, _post_token(form | {"client_id": client_id, "code_verifier": verifier}))


def _save(client_id, token, refresh=None):
    TOKEN.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    kept = {
        "client_id": client_id,
        "access": token["access_token"],
        "refresh": token.get("refresh_token") or refresh,
        "expires": time.time() + token["expires_in"] - 60,
    }
    fd = os.open(TOKEN, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(kept, f)
    return kept


class Spotify(Service):
    name = "spotify"
    batch = 100

    def __init__(self, per_second=3):
        if not TOKEN.exists():
            raise RuntimeError("run `ferry login spotify --client-id ID` first")
        self.token = json.loads(TOKEN.read_text())
        self.gap, self.next, self.lock = 1 / per_second, 0.0, threading.Lock()

    def _bearer(self):
        with self.lock:
            if time.time() > self.token["expires"]:
                form = {"grant_type": "refresh_token", "refresh_token": self.token["refresh"]}
                new = _post_token(form | {"client_id": self.token["client_id"]})
                self.token = _save(self.token["client_id"], new, self.token["refresh"])
            now = time.time()
            self.next = max(self.next, now) + self.gap
            pause = self.next - self.gap - now
        time.sleep(max(0, pause))
        return self.token["access"]

    def call(self, method, path, body=None, retry=True):
        url = path if path.startswith("https://") else "https://api.spotify.com/v1/" + path
        for attempt in range(6):
            headers = {"Authorization": "Bearer " + self._bearer(), "Content-Type": "application/json"}
            data = json.dumps(body).encode() if body is not None else None
            try:
                req = urllib.request.Request(url, data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")
                error = RuntimeError(f"{method} {path.split('?')[0]}: {e.code} {text[:200]}")
                wait = int(e.headers.get("Retry-After") or 0)
                if e.code == 429 and ("QUOTA_EXCEEDED" in text or wait > 120):
                    raise QuotaExceeded(
                        f"Spotify quota used up; run the same command later ({wait or '?'} s)"
                    ) from e
                if e.code != 429 and e.code < 500:
                    raise error from e
                if e.code != 429 and not retry:
                    raise error from e
            except OSError as e:
                if not retry:  # a write whose reply got lost may have worked
                    raise
                error, wait = e, 0
            if attempt < 5:  # a 429 did nothing, so even a write may be sent again
                with self.lock:
                    self.next = max(self.next, time.time() + (wait or 2 * (attempt + 1)))
        raise error

    def search(self, query):
        q = urllib.parse.urlencode({"q": query, "type": "track", "limit": 10})
        return [self._candidate(t) for t in self.call("GET", "search?" + q)["tracks"]["items"] if t]

    @staticmethod
    def _candidate(t):
        return {
            "id": t["uri"],
            "titles": [t["name"]],
            "artists": [[a["name"]] for a in t["artists"]],
            "album": t["album"]["name"],
            "ms": t["duration_ms"],
            "playable": t.get("is_playable", True),
        }

    def _pages(self, path):
        while path:
            page = self.call("GET", path)
            yield from page["items"]
            path = page.get("next")

    def library(self):
        me = self.call("GET", "me")["id"]
        return [
            {
                "id": p["id"],
                "name": p["name"],
                "public": bool(p.get("public")),
                "kind": "mine" if p["owner"]["id"] == me else "followed",
            }
            for p in self._pages("me/playlists?limit=50")
            if p
        ]

    def items(self, pid):
        rows = self._pages(f"playlists/{pid}/items?limit=50")
        # A song swapped for its local release still counts as the one that was added.
        return [(r["item"].get("linked_from") or r["item"])["uri"] if r.get("item") else "" for r in rows]

    def tracks(self, pid):
        rows = [r["item"] for r in self._pages(f"playlists/{pid}/items?limit=50") if r.get("item")]
        return [
            track(
                t["name"],
                ", ".join(a["name"] or "" for a in t.get("artists") or []),
                (t.get("album") or {}).get("name"),
                ms=t.get("duration_ms"),
            )
            for t in rows
        ]

    def restorable(self, item):
        """Not songs Spotify has dropped, nor files from someone's own disk."""
        return item.startswith(("spotify:track:", "spotify:episode:"))

    @staticmethod
    def title(name):
        return name[:100]

    def create(self, name, public=False):
        return self.call("POST", "me/playlists", {"name": name, "public": public}, retry=False)["id"]

    def delete(self, pid):
        """Take it out of the library, which is all Spotify offers; its site can recover it for 90 days."""
        self.call(
            "DELETE", "me/library?" + urllib.parse.urlencode({"uris": f"spotify:playlist:{pid}"}), retry=False
        )

    def fill(self, pid, ids, partial=False):
        """Make the playlist hold exactly ``ids`` in order. Spotify takes a batch whole or fails.

        The first batch replaces the old songs, so if a later one fails they are put back.
        """
        have = self.items(pid) if len(ids) > self.batch else []
        try:
            self._write(pid, ids)
        except (OSError, RuntimeError):
            if have:
                self._write(pid, have)
            raise
        return []

    def _write(self, pid, ids):
        self.call("PUT", f"playlists/{pid}/items", {"uris": ids[: self.batch]})
        for i in range(self.batch, len(ids), self.batch):
            self.call("POST", f"playlists/{pid}/items", {"uris": ids[i : i + self.batch]}, retry=False)
