"""Localised titles and lengths from Apple's public lookup API.

An export made in the US store says "Joker Xue"; the Chinese store says 薛之谦.
Knowing both, and how long the recording is, is most of what makes matching work.
"""

import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

STORES = {"us": "", "cn": "&lang=zh_cn", "tw": ""}
BATCH = 150


def _lookup(ids, store):
    url = f"https://itunes.apple.com/lookup?id={','.join(ids)}&country={store}&entity=song&limit=200{STORES[store]}"
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "playlist-ferry"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())["results"]
        except OSError as e:
            error = e
            time.sleep(2 + 4 * attempt)
    raise RuntimeError(f"Apple lookup failed: {error}")


def enrich(ids, known=None):
    """``{cid: {store: [title, artist, album, ms]}}``; asks only for IDs not in ``known``."""
    found = dict(known or {})
    todo = sorted(set(ids) - found.keys())
    jobs = [(todo[i : i + BATCH], store) for store in STORES for i in range(0, len(todo), BATCH)]
    with ThreadPoolExecutor(4) as pool:
        for (_, store), results in zip(jobs, pool.map(lambda job: _lookup(*job), jobs), strict=True):
            for r in results:
                if r.get("kind") == "song":
                    row = [
                        r["trackName"],
                        r["artistName"],
                        r.get("collectionName", ""),
                        r.get("trackTimeMillis", 0),
                    ]
                    found.setdefault(str(r["trackId"]), {})[store] = row
    for cid in todo:
        found.setdefault(cid, {})  # gone from every store: do not ask again
    return found
