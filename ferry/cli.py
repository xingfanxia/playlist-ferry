"""ferry: read playlists, match them on another service, look at the report, then push."""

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
                fits = r["status"] in GOOD and (r["playable"] or args.to != "apple")
                count["ok" if fits else "missing"] += 1
                if r["status"] in GOOD and not r["playable"]:
                    count["unplayable"] += 1
                if r["status"] != "high" or not r["playable"]:
                    guess = (
                        [r.get("title"), r.get("artist"), r.get("album")] if r["status"] in GOOD else [""] * 3
                    )
                    label = {"mid": "check"}.get(r["status"], "missing")
                    if r["status"] in GOOD and not r["playable"]:
                        label = "unplayable"
                    out.writerow([p["name"], label, t["name"], t["artist"], t["album"], *guess])
            print(
                f"{p['name'][:44]:<46}{count['ok']:>5}/{len(p['tracks']):<5} unplayable {count['unplayable']}"
            )
    print(f"details: {path}")


class Skip(Exception):
    def __init__(self, why, trouble=True):
        super().__init__(why)
        self.trouble = trouble


def choose(client, same, ids, begun, args):
    """Which of the playlists with this name to write to; None to create one."""
    held = {q["id"]: client.items(q["id"]) for q in same}
    # One that an interrupted push created, unless someone has added to it since.
    for q in same:
        if begun and q["id"] == begun["id"] and set(held[q["id"]]) <= set(begun["items"]):
            return q
    # Empty ones are no reason to stop, and can be filled if that shows the songs to nobody.
    full = [q for q in same if held[q["id"]]]
    if not full:
        return next((q for q in same if args.public or not q["public"]), None)
    if len(full) > 1:
        raise Skip(f"{len(full)} playlists have this name")
    [q] = full
    have = held[q["id"]]
    if not client.overwrites:
        if client.same(have, ids[: len(have)]):
            return q
        raise Skip("already there with other songs or order (delete it in Music first)")
    if not args.replace:
        raise Skip("already there (use --replace to overwrite)", trouble=False)
    if lost := sum(not client.restorable(i) for i in have):
        raise Skip(f"holds {lost} local or withdrawn songs that no backup could bring back")
    return q


def push(args):
    """Create the playlists; with --replace, overwrite your own playlists of the same name."""
    playlists, found = chosen(args), load(results(args), {})
    if not found:
        sys.exit("nothing matched yet: run `ferry match` first")
    client = connect(args)
    by_name = collections.defaultdict(list)
    followed = set()
    for p in client.library():
        if p["kind"] == "mine":
            by_name[p["name"]].append(p)
        else:
            followed.add(p["name"])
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
        try:
            target = choose(client, same, ids, ours.get(title), args)
        except Skip as why:
            print(f"{p['name']}: {why}, skipped")
            trouble |= why.trouble
            continue
        if not target and title in followed:
            print(f"{p['name']}: note, you already follow someone's playlist of this name")
        action = (
            "create with"
            if not target
            else f"replace {len(client.items(target['id']))} songs with"
            if client.overwrites
            else "fill up to"
        )
        print(f"{p['name']}: {action} {len(ids)}", end="", flush=True)
        if args.dry_run:
            print("  (dry run)")
            continue
        saved = (ours.get(title) or {}).get("before")
        if target:
            pid = target["id"]
            if client.overwrites and pid != (ours.get(title) or {}).get("id"):
                path, old = keep(args, client, target)
                saved = str(path)
                ours[title] = {"id": pid, "items": ids + old, "before": saved}
        else:
            pid = client.create(title, args.public)
            ours[title] = {"id": pid, "items": ids}
        save(begun, ours)
        try:
            refused = client.fill(pid, ids, partial=args.partial)
            want = [i for i in ids if i not in set(refused)]
            exact = settled(client, pid, want)
        except (QuotaExceeded, Throttled):
            raise
        except (OSError, RuntimeError) as e:
            print(f"  -> stopped, run the same command to go on: {e}")
            if saved:
                print(f"    what it held before: {saved}")
            trouble = True
            continue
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


def keep(args, client, playlist):
    """Save a playlist's songs to a file that ``ferry restore`` takes."""
    pid, items = playlist["id"], client.items(playlist["id"])
    path = args.work / "backups" / f"{args.to}-{pid}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, {"to": args.to, "id": pid, "name": playlist["name"], "items": items})
    return path, items


def read(args):
    """See what is in an account: its playlists, or the songs of those named with --only. --out saves them."""
    client = connect(args)
    lists = client.library() if args.all or args.only else client.playlists()
    if args.only:
        if missing := set(args.only) - {p["name"] for p in lists}:
            sys.exit(f"not in the account: {', '.join(sorted(missing))}")
        lists = [p for p in lists if p["name"] in args.only]
    out, trouble = [], False
    for p in lists:
        try:
            tracks = client.tracks(p["id"])
        except (QuotaExceeded, Throttled):
            raise
        except RuntimeError as e:  # Spotify keeps the songs of other people's playlists to itself
            print(f"{p['name']}: cannot be read ({e})")
            trouble = True
            continue
        out.append({"name": p["name"], "tracks": tracks})
        note = "" if p["kind"] == "mine" else f"  ({p['kind']})"
        print(f"{p['name']}: {len(tracks)} songs{note}", flush=True)
        if args.only and not args.out:
            for n, t in enumerate(tracks, 1):
                length = f"{t['ms'] // 60000}:{t['ms'] // 1000 % 60:02}" if t["ms"] else ""
                print(f"{n:>5}  {t['name']} - {t['artist']}  [{t['album']}] {length}")
    if args.out:
        sources.write(args.out, out)
        print(f"saved: {args.out}")
    if trouble:
        sys.exit("some playlists could not be read, see above")


def backup(args):
    """Save every playlist you own to files. Liked songs and playlists you only follow are not included."""
    client = connect(args)
    for p in client.playlists():
        path, items = keep(args, client, p)
        print(f"{p['name']}: {len(items)} songs -> {path}")
        if lost := sum(not client.restorable(i) for i in items):
            print(f"    {lost} of them are local or withdrawn songs, which cannot be put back")


def clear(args):
    """Back up, then delete every playlist you own. Liked songs and playlists you only follow stay."""
    client = connect(args)
    if not client.overwrites:
        sys.exit("Apple's API cannot delete playlists: do it in the Music app")
    kept, spared = [], set()
    if args.keep:
        spared = {client.title(p["name"]) for p in sources.read(args.keep)}
    for p in client.playlists():
        if p["name"] in spared:
            print(f"{p['name']}: stays, it is in {args.keep}")
            continue
        path, items = keep(args, client, p)
        print(f"{p['name']}: {len(items)} songs -> {path}")
        if lost := sum(not client.restorable(i) for i in items):
            print(f"    stays: {lost} local or withdrawn songs could not be put back")
        else:
            kept.append((p, items))
    if not kept:
        sys.exit("nothing to delete")
    if not args.yes and input(f'Type "{args.to}" to delete these {len(kept)} playlists: ') != args.to:
        sys.exit("nothing deleted")
    for p, items in kept:
        if client.items(p["id"]) != items:
            sys.exit(f"{p['name']} changed since the backup, stopping")
        client.delete(p["id"])
        print(f"{p['name']}: deleted")


def settled(client, pid, want):
    """Read the playlist back; a fresh change can take a moment to show."""
    for wait in (0, 2, 4):
        time.sleep(wait)
        if client.same(client.items(pid), want):
            return True
    return False


def restore(args):
    """Put playlists back to what backup files say; create them again if they were deleted."""
    client = connect(args)
    if not client.overwrites:
        sys.exit("Apple Music playlists cannot be overwritten, so there is nothing to restore")
    fine = [restore_one(args, client, path) for path in args.backup]  # every one, whatever the first says
    if not all(fine):
        sys.exit("not everything matches its backup; --partial drops a playlist's present songs all the same")


def restore_one(args, client, path):
    data = json.loads(path.read_text())
    if data.get("to", args.to) != args.to:
        sys.exit(f"{path}: this backup is from {data['to']}")
    there = {p["id"]: p for p in client.playlists()}
    pid = next((i for i in (data.get("restored_as"), data["id"]) if i in there), None)
    if pid:
        now, _ = keep(args, client, there[pid])
        print(f"{data['name']}: what it holds now is in {now}")
    else:
        pid = client.create(client.title(data["name"]))
        save(path, data | {"restored_as": pid})  # so that a second run does not create another
    want = [i for i in data["items"] if client.restorable(i)]
    refused = client.fill(pid, want, partial=args.partial)
    exact = settled(client, pid, [i for i in want if i not in set(refused)])
    lost = len(refused) + len(data["items"]) - len(want)
    print(f"{data['name']}: {len(data['items']) - lost} songs restored, {lost} could not be")
    return exact and not lost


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
        c.add_argument("--work", type=Path, default=Path("ferry-work"), help="where matches and backups go")
        if takes_export:
            c.add_argument(
                "export", type=Path, help=".hezel, Music.app .xml, .csv, or what `ferry read` saved"
            )
            c.add_argument("--only", action="append", metavar="NAME", help="just this playlist (repeatable)")
        return c

    command("match", match).add_argument("--jobs", type=int, default=4)
    command("report", report)
    c = command("push", push)
    c.add_argument("--replace", action="store_true", help="overwrite your playlists of the same name")
    c.add_argument("--partial", action="store_true", help="overwrite even if some new songs are refused")
    c.add_argument("--public", action="store_true", help="create public playlists (default: private)")
    c.add_argument("--dry-run", action="store_true")
    command("backup", backup, takes_export=False)
    c = command("clear", clear, takes_export=False)
    c.add_argument("--yes", action="store_true", help="do not ask before deleting")
    c.add_argument("--keep", type=Path, metavar="EXPORT", help="spare the playlists named in this export")
    c = command("restore", restore, takes_export=False)
    c.add_argument("backup", type=Path, nargs="+")
    c.add_argument("--partial", action="store_true", help="even if some songs are refused")

    c = commands.add_parser("read", help="See an account's playlists and songs, or save them.")
    c.description = read.__doc__
    c.set_defaults(run=read)
    c.add_argument("--from", dest="to", choices=["netease", "spotify", "apple"], required=True)
    c.add_argument("--only", action="append", metavar="NAME", help="show this playlist's songs (repeatable)")
    c.add_argument("--all", action="store_true", help="also liked songs (NetEase) and playlists you follow")
    c.add_argument("--out", type=Path, help="save to this .json or .csv, which match and push can read")
    c.add_argument("--cookie-file", help="NetEase cookie file")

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
