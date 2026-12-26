"""ferry: match an Apple Music export, look at the report, then push it."""

import argparse
import collections
import concurrent.futures as cf
import csv
import json
import os
import sys
import time
from pathlib import Path

from . import apple, applemusic, matching, sources, spotify
from .applemusic import AppleMusic
from .netease import NetEase, Throttled
from .spotify import QuotaExceeded, Spotify

GOOD = ("high", "mid")


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def results(args):
    """Where the matches are. Apple's song IDs differ by country, so each gets its own file."""
    return args.work / (f"apple-{applemusic.storefront()}.json" if args.to == "apple" else f"{args.to}.json")


def connect(args):
    if args.to == "netease":
        return NetEase(args.cookie_file)
    return AppleMusic() if args.to == "apple" else Spotify()


def chosen(args):
    playlists = sources.read(args.export)
    if args.only:
        missing = set(args.only) - {p["name"] for p in playlists}
        if missing:
            sys.exit(f"not in the export: {', '.join(sorted(missing))}")
        playlists = [p for p in playlists if p["name"] in args.only]
    return playlists


def match(args):
    """Search every distinct song once. Interrupt and rerun freely: finished songs are kept."""
    work, playlists = args.work, chosen(args)
    work.mkdir(parents=True, exist_ok=True)
    songs = {sources.key(t): t for p in playlists for t in p["tracks"] if t["name"]}
    names = apple.enrich([t["cid"] for t in songs.values() if t["cid"]], load(work / "names.json", {}))
    save(work / "names.json", names)
    aliases = matching.learn_aliases(names)
    store = results(args)
    done = load(store, {})
    todo = [k for k in songs if k not in done]
    print(f"{len(songs)} songs, {len(todo)} to look up on {args.to}", flush=True)
    client, failed, started = connect(args), 0, time.time()
    if args.to == "apple" and todo:  # Apple knows its own songs across countries: search only for the rest
        known = client.equivalents([songs[k]["cid"] for k in todo if songs[k]["cid"]])
        for k in todo:
            if c := known.get(songs[k]["cid"]):
                done[k] = matching.result("high", c)
        todo = [k for k in todo if k not in done]
        save(store, done)
        print(f"  {len(known)} paired by Apple, {len(todo)} left to search", flush=True)

    def one(k):
        return matching.find(matching.Song(songs[k], names.get(songs[k]["cid"]), aliases), client.search)

    try:
        with cf.ThreadPoolExecutor(args.jobs) as pool:
            jobs = {pool.submit(one, k): k for k in todo}
            try:
                for n, job in enumerate(cf.as_completed(jobs), 1):
                    try:
                        done[jobs[job]] = job.result()
                    except (QuotaExceeded, Throttled):
                        raise
                    except Exception as e:  # keep going: the song stays on the list for the next run
                        failed += 1
                        print(f"  {songs[jobs[job]]['name']}: {e}", flush=True)
                        if failed > 20:
                            raise RuntimeError("too many failures, stopping") from e
                    if n % 100 == 0:
                        save(store, done)
                        print(f"  {n}/{len(todo)}  {time.time() - started:.0f}s", flush=True)
            except BaseException:
                pool.shutdown(wait=False, cancel_futures=True)
                raise
    finally:
        save(store, done)
    report(args)
    if failed:
        sys.exit(f"{failed} songs could not be looked up; run the same command again")


def report(args):
    """Per-playlist counts, and a CSV of everything that is missing or worth a look."""
    playlists, found = chosen(args), load(results(args), {})
    path = args.work / f"{args.to}-review.csv"
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        out = csv.writer(f)
        out.writerow(
            ["playlist", "status", "title", "artist", "album", "found", "found artist", "found album"]
        )
        for p in playlists:
            count = collections.Counter()
            for t in p["tracks"]:
                r = found.get(sources.key(t), {"status": "none"})
                count["ok" if r["status"] in GOOD else "missing"] += 1
                if r["status"] in GOOD and not r["playable"]:
                    count["unplayable"] += 1
                if r["status"] != "high" or not r["playable"]:
                    guess = (
                        [r.get("title"), r.get("artist"), r.get("album")] if r["status"] in GOOD else [""] * 3
                    )
                    label = {"mid": "check"}.get(r["status"], "missing")
                    label = "unplayable" if r["status"] == "high" else label
                    out.writerow([p["name"], label, t["name"], t["artist"], t["album"], *guess])
            print(
                f"{p['name'][:44]:<46}{count['ok']:>5}/{len(p['tracks']):<5} unplayable {count['unplayable']}"
            )
    print(f"details: {path}")


def push(args):
    """Create the playlists; with --replace, overwrite your own playlists of the same name."""
    playlists, found = chosen(args), load(results(args), {})
    if not found:
        sys.exit("nothing matched yet: run `ferry match` first")
    client = connect(args)
    by_name = collections.defaultdict(list)
    for p in client.playlists():
        by_name[p["name"]].append(p)
    trouble, used = False, set()
    begun = args.work / f"{args.to}-unfinished.json"  # playlists we created and have not verified yet
    ours = load(begun, {})
    for p in playlists:
        tracks = {sources.key(t): t for t in p["tracks"] if t["name"]}
        if unasked := sum(k not in found for k in tracks):
            print(f"{p['name']}: {unasked} songs not looked up yet, skipped (run `ferry match` again)")
            trouble = True
            continue
        names = {}
        for k, t in tracks.items():
            r = found[k]
            if r["status"] in GOOD and (r["playable"] or client.takes_unplayable):
                names.setdefault(r["id"], t["name"])
        ids = list(names)
        title = client.title(p["name"])
        same = by_name[title]
        if not ids:
            print(f"{p['name']}: nothing matched, skipped")
            continue
        if title in used:
            print(f'{p["name"]}: another playlist here also becomes "{title}", skipped')
            trouble = True
            continue
        used.add(title)
        # Go on with one that an interrupted push left empty or half full.
        resume = bool(same) and (same[0]["id"] == ours.get(title) or not client.items(same[0]["id"]))
        if same and client.overwrites and not resume and not args.replace:
            print(f"{p['name']}: already there, skipped (use --replace to overwrite)")
            continue
        if len(same) > 1:
            print(f"{p['name']}: {len(same)} playlists have this name, skipped")
            trouble = True
            continue
        if same and not client.overwrites:
            have = client.items(same[0]["id"])
            if have != ids[: len(have)]:
                print(
                    f"{p['name']}: already there with other songs or order, skipped (delete it in Music first)"
                )
                trouble = True
                continue
        action = (
            f"replace {len(client.items(same[0]['id']))} songs with"
            if same and client.overwrites
            else "fill up to"
            if same
            else "create with"
        )
        print(f"{p['name']}: {action} {len(ids)}", end="", flush=True)
        if args.dry_run:
            print("  (dry run)")
            continue
        if same:
            pid = same[0]["id"]
            backup = args.work / "backups" / f"{args.to}-{pid}-{time.strftime('%Y%m%d-%H%M%S')}.json"
            backup.parent.mkdir(parents=True, exist_ok=True)
            save(backup, {"id": pid, "name": p["name"], "items": client.items(pid)})
        else:
            pid = client.create(title, args.public)
            ours[title] = pid
            save(begun, ours)
        refused = client.fill(pid, ids, partial=args.partial)
        want = [i for i in ids if i not in set(refused)]
        exact = settled(client, pid, want)
        trouble |= not exact or bool(refused)
        print(f"  -> {len(want)} in, {len(refused)} refused, {'verified' if exact else 'DOES NOT MATCH'}")
        if refused:
            print("    refused: " + ", ".join(names[i] for i in refused))
        if refused and not exact:
            print("    the old songs are still there; --partial replaces them without the refused ones")
        if exact and ours.pop(title, None):
            save(begun, ours)
    if trouble:
        sys.exit("some playlists need a look, see above")


def settled(client, pid, want):
    """Read the playlist back; a fresh change can take a moment to show."""
    for wait in (0, 2, 4):
        time.sleep(wait)
        if client.items(pid) == want:
            return True
    return False


def restore(args):
    """Put a playlist back to what a backup file says."""
    data = json.loads(args.backup.read_text())
    client = connect(args)
    if not client.overwrites:
        sys.exit("Apple Music playlists cannot be overwritten, so there is nothing to restore")
    refused = client.fill(data["id"], data["items"], partial=True)
    want = [i for i in data["items"] if i not in set(refused)]
    exact = settled(client, data["id"], want)
    print(f"{data['name']}: {len(want)} songs restored, {len(refused)} refused")
    if refused or not exact:
        sys.exit("the playlist does not match the backup")


def main():
    parser = argparse.ArgumentParser(prog="ferry", description=__doc__)
    commands = parser.add_subparsers(required=True)

    def command(name, run, takes_export=True):
        c = commands.add_parser(name, help=run.__doc__.splitlines()[0], description=run.__doc__)
        c.set_defaults(run=run)
        c.add_argument("--to", choices=["netease", "spotify", "apple"], required=True)
        c.add_argument(
            "--cookie-file", help="NetEase cookie file (default: $NETEASE_COOKIE, then Enji's login)"
        )
        if takes_export:
            c.add_argument("export", type=Path, help=".hezel, Music.app .xml, or .csv")
            c.add_argument("--only", action="append", metavar="NAME", help="just this playlist (repeatable)")
            c.add_argument(
                "--work", type=Path, default=Path("ferry-work"), help="where matches and backups go"
            )
        return c

    command("match", match).add_argument("--jobs", type=int, default=4)
    command("report", report)
    c = command("push", push)
    c.add_argument("--replace", action="store_true", help="overwrite your playlists of the same name")
    c.add_argument("--partial", action="store_true", help="overwrite even if some new songs are refused")
    c.add_argument("--public", action="store_true", help="create public playlists (default: private)")
    c.add_argument("--dry-run", action="store_true")
    command("restore", restore, takes_export=False).add_argument("backup", type=Path)

    c = commands.add_parser("login", help="sign in to Spotify or Apple Music")
    services = c.add_subparsers(required=True)
    c = services.add_parser("spotify", help="with the client ID of your own Spotify app")
    c.add_argument("--client-id", required=True)
    c.add_argument("--no-browser", action="store_true")
    c.set_defaults(run=lambda a: spotify.login(a.client_id, not a.no_browser))
    c = services.add_parser("apple", help="with a MusicKit key of your own Apple developer account")
    c.add_argument("--key", required=True, help="the AuthKey_XXXXXXXXXX.p8 file")
    c.add_argument("--key-id", required=True)
    c.add_argument("--team-id", required=True)
    c.add_argument("--no-browser", action="store_true")
    c.set_defaults(run=lambda a: applemusic.login(a.key, a.key_id, a.team_id, not a.no_browser))

    args = parser.parse_args()
    try:
        args.run(args)
    except KeyboardInterrupt:
        sys.exit("stopped; run the same command to go on")
    except (RuntimeError, ValueError, OSError) as e:
        sys.exit(f"ferry: {e}")
