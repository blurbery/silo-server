#!/usr/bin/env python3
"""Seeds the same plays and progress on both builds and reads the five places
that judge a show by them, for four profiles. Plays and resume points are made
through the public v2 API. Two things are set in the database, because no API
sets them: the TMDB score and vote count a provider would supply, and the date
of the plays that are meant to be two years old.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

API = "http://127.0.0.1:8080"
DSN = os.environ["DATABASE_URL"]
MEDIA = os.environ["SIM_MEDIA"]
SHOWS = ["Northwind", "Harbour Lights", "Paper Moons", "Glass Orchard", "Old Compass", "Quiet Engine", "Salt Road", "Winter Atlas"]
FILMS = ["Lantern Street", "The Long Ferry", "Copper Valley", "Second Orbit", "Blue Static"]
PROFILES = ["Viewer", "Second", "Films only", "Newcomer"]
DURATION = 2_400_000


def log(msg):
    print(time.strftime("%H:%M:%SZ", time.gmtime()), msg, flush=True)


def http(method, path, body=None, headers=None):
    hdrs = {"Accept": "application/json", "User-Agent": "sim-series-rollups", **(headers or {})}
    data = None
    if body is not None:
        data, hdrs["Content-Type"] = json.dumps(body).encode(), "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(API + path, data=data, method=method, headers=hdrs), timeout=60) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except OSError as e:
        return 0, str(e)
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw.decode("utf-8", "replace")


def rows(sql):
    out = subprocess.run(["psql", DSN, "-X", "-v", "ON_ERROR_STOP=1", "-tA", "-F", "|", "-c", sql], check=True, capture_output=True, text=True).stdout
    return [line.split("|") for line in out.splitlines() if line]


class Sim:
    def __init__(self, args):
        self.args, self.token, self.profiles, self.libraries = args, "", {}, {}
        self.device = {"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"}
        self.report = {"rev": args.rev, "sha": args.sha, "profiles": {}}

    def call(self, method, path, body=None, profile="Viewer"):
        headers = {**self.device, "Authorization": "Bearer " + self.token}
        if profile in self.profiles:
            headers["X-Profile-Id"] = self.profiles[profile]
        status, out = http(method, path, body, headers)
        if not 200 <= status < 300:
            raise RuntimeError(f"{method} {path} as {profile}: {status} {json.dumps(out)[:1500]}")
        return out

    def setup(self):
        deadline = time.monotonic() + 300
        while http("GET", "/api/v1/health")[0] != 200:
            if time.monotonic() > deadline:
                sys.exit("the server never became healthy")
            time.sleep(1)
        self.admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body = http("POST", "/api/v2/auth/setup", {
            **self.admin, "email": "admin@example.test", "create_default_profile": True, "default_profile_name": "Viewer"}, self.device)
        if not 200 <= status < 300:
            sys.exit(f"setup: {status} {body}")
        self.token = body["access_token"]
        self.profiles["Viewer"] = self.call("GET", "/api/v2/profiles")["items"][0]["id"]
        for name in PROFILES[1:]:
            self.profiles[name] = self.call("POST", "/api/v2/profiles", {"name": name})["id"]
        # The titles are made up, so only the built-in local provider reads
        # them. The folders are empty until that is saved.
        for name, kind in (("TV Shows", "series"), ("Movies", "movies")):
            folder = f"{MEDIA}/live/{'TV' if kind == 'series' else 'Movies'}"
            os.makedirs(folder)
            library = self.call("POST", "/api/v2/libraries", {"name": name, "type": kind, "paths": [folder], "realtime_monitoring": False, "trailer_kinds": []})["id"]
            self.libraries[kind] = library
            chain = self.call("GET", f"/api/v2/libraries/{library}/providers")
            levels = [{"content_level": level["content_level"], "entries": [
                {k: v for k, v in e.items() if k not in ("local", "provider_slug")} for e in level["entries"] if e["local"]]} for level in chain["levels"]]
            self.call("PUT", f"/api/v2/libraries/{library}/providers", {"levels": levels})
        time.sleep(5)
        for d in ("TV", "Movies"):
            os.rmdir(f"{MEDIA}/live/{d}")
            os.rename(f"{MEDIA}/ready/{d}", f"{MEDIA}/live/{d}")
        for library in self.libraries.values():
            self.call("POST", "/api/v2/scan", {"library_id": library})
        deadline = time.monotonic() + 300
        while True:
            count = rows("SELECT (SELECT count(*) FROM media_items WHERE status='matched' AND coalesce(poster_path,'')<>''), (SELECT count(*) FROM episode_libraries)")[0]
            if count == [str(len(SHOWS) + len(FILMS)), str(4 * len(SHOWS))]:
                break
            if time.monotonic() > deadline:
                sys.exit(f"scan settled at {count}: {rows('SELECT content_id, type, title, status, poster_path FROM media_items')}")
            time.sleep(3)
        time.sleep(5)
        # Every title is rated highly enough for both rows, in list order.
        for n, title in enumerate(SHOWS + FILMS):
            rows(f"UPDATE media_items SET tmdb_vote_average={9.0 - n * 0.1:.1f}, rating_tmdb={9.0 - n * 0.1:.1f}, tmdb_vote_count=5000 WHERE title='{title}'")
        self.items = {t: c for c, t in rows("SELECT content_id, title FROM media_items")}
        self.titles = {c: t for t, c in self.items.items()}
        for c, t, n in rows("SELECT e.content_id, m.title, e.episode_number FROM episodes e JOIN media_items m ON m.content_id=e.series_id"):
            self.items[f"{t} {n}"] = c
        log(f"ids: {self.items['Northwind']} {self.items['Northwind 1']} {self.items['Lantern Street']}")
        # Home holds only the two rows, so that nothing pushes them off screen.
        for section in self.call("GET", "/api/v2/admin/sections?scope=home")["items"]:
            status, out = http("DELETE", f"/api/v2/admin/sections/{section['id']}", None, {**self.device, "Authorization": "Bearer " + self.token, "X-Profile-Id": self.profiles["Viewer"], "If-Match": "*"})
            if not 200 <= status < 300:
                raise RuntimeError(f"delete section {section['title']}: {status} {out}")
        for position, (kind, title, config) in enumerate((
                ("hidden_gems", "Hidden Gems", {"min_rating": 7.5, "max_play_count": 2}),
                ("forgotten_favorites", "Forgotten Favorites", {"lookback_days": 365}))):
            self.call("POST", "/api/v2/admin/sections", {"scope": "home", "section_type": kind, "title": title, "item_limit": 20, "enabled": True, "position": position, "config": config})

    # The plays -----------------------------------------------------------------

    def finish(self, profile, *names, times=1):
        """Marks watched. A further play needs a new position first."""
        for name in names:
            for n in range(times):
                if n:
                    self.partway(profile, name, 10)
                self.call("POST", f"/api/v2/watched/{self.items[name]}", profile=profile)

    def partway(self, profile, name, percent):
        out = self.call("POST", "/api/v2/sync/progress", {"items": [{
            "media_item_id": self.items[name], "position_ms": DURATION * percent // 100, "duration_ms": DURATION, "force_overwrite": True}]}, profile)
        if "error" in json.dumps(out).lower():
            log(f"sync answer for {name}: {out}")

    def years_ago(self, profile, name):
        for table, column in (("user_watch_history", "watched_at"), ("user_watch_progress", "updated_at")):
            rows(f"UPDATE {table} SET {column} = now() - interval '2 years' WHERE profile_id='{self.profiles[profile]}' AND media_item_id='{self.items[name]}'")

    def seed(self):
        v = "Viewer"
        self.finish(v, *[f"Northwind {n}" for n in range(1, 5)])
        self.finish(v, *[f"Harbour Lights {n}" for n in range(1, 4)])
        self.partway(v, "Harbour Lights 4", 40)
        self.finish(v, "Paper Moons 1")
        self.partway(v, "Glass Orchard 1", 50)
        self.finish(v, "Old Compass 1", "Old Compass 2")
        self.finish(v, "Quiet Engine 1", times=2)
        self.finish(v, "Quiet Engine 2")
        self.finish(v, *[f"Salt Road {n}" for n in range(1, 5)])
        self.finish(v, "Lantern Street", times=3)
        self.partway(v, "The Long Ferry", 30)
        self.finish(v, "Copper Valley", "Second Orbit")
        for name in ("Old Compass 1", "Old Compass 2", "Second Orbit"):
            self.years_ago(v, name)
        time.sleep(2)
        self.call("DELETE", f"/api/v2/watched/{self.items['Salt Road']}")
        self.finish("Second", *[f"Winter Atlas {n}" for n in range(1, 4)])
        self.partway("Second", "Northwind 1", 50)
        self.finish("Second", "Blue Static")
        self.finish("Films only", "Lantern Street")
        self.partway("Films only", "Copper Valley", 60)
        names = {c: n for n, c in self.items.items()}
        who = {i: n for n, i in self.profiles.items()}
        self.report["seeded"] = {
            "finished_plays": [[who[p], names[m], int(n), old] for p, m, n, old in rows(
                "SELECT profile_id, media_item_id, count(*), CASE WHEN max(watched_at) < now() - interval '1 year' THEN 'two years ago' ELSE 'today' END FROM user_watch_history GROUP BY 1,2 ORDER BY 1,2")],
            "resume_points": [[who[p], names[m], f"{float(s) * 1000 / DURATION:.0%}"] for p, m, s in rows(
                "SELECT profile_id, media_item_id, position_seconds FROM user_watch_progress WHERE position_seconds > 0 ORDER BY 1,2")],
            "marked_unwatched": [[who[p], names[m]] for p, m in rows("SELECT profile_id, media_item_id FROM user_history_hidden_items ORDER BY 1,2")]}

    # What each profile sees ----------------------------------------------------

    def query(self, profile, **body):
        out = self.call("POST", "/api/v2/catalog/query", {"limit": 50, **body}, profile)
        listed = []
        for item in out["items"]:
            metrics = item.get("sort_metrics") or {}
            number = metrics.get("play_count", metrics.get("progress_ratio"))
            listed.append([item["title"], number])
        return listed

    def look(self):
        layout = {s["title"]: s["id"] for s in self.call("GET", "/api/v2/home/layout")["sections"]}
        log(f"home rows: {list(layout)}")
        tv, movies = self.libraries["series"], self.libraries["movies"]
        started = [{"match": "all", "rules": [{"field": "in_progress", "op": "is", "value": True}]}]
        not_started = [{"match": "all", "rules": [{"field": "in_progress", "op": "is", "value": False}]}]
        for profile in PROFILES:
            seen = {}
            for title in ("Hidden Gems", "Forgotten Favorites"):
                seen[title] = [i["title"] for i in self.call("GET", f"/api/v2/home/sections/{layout[title]}/items", profile=profile)["items"]]
            by_title = {"sort": "title", "order": "asc"}
            for label, library in (("TV", tv), ("Movies", movies)):
                kind = "series" if label == "TV" else "movie"
                scope = {"library_id": library, "type": kind}
                seen[f"{label}: in progress"] = [t for t, _ in self.query(profile, **scope, groups=started, **by_title)]
                seen[f"{label}: not in progress"] = [t for t, _ in self.query(profile, **scope, groups=not_started, **by_title)]
                for sort in ("plays", "progress"):
                    for order in ("desc", "asc"):
                        seen[f"{label}: {sort} {order}"] = self.query(profile, **scope, sort=sort, order=order)
            for sort in ("plays", "progress"):
                seen[f"All titles: {sort} desc"] = self.query(profile, type="video", sort=sort, order="desc")
            collection = self.call("POST", "/api/v2/collections", {"name": "Started", "collection_type": "smart", "query_definition": {
                "match": "all", "groups": started, "sort": {"field": "title", "order": "asc"}}}, profile)["id"]
            seen["Smart collection, in progress"] = [t for t, _ in self.query(profile, source="user_collection", collection_id=collection)]
            self.report["profiles"][profile] = seen
        self.rows = layout

    def run(self):
        self.setup()
        self.seed()
        self.look()
        with open(os.environ["RUNNER_TEMP"] + "/capture.json", "w") as f:
            json.dump({"base": API, "admin": self.admin, "tv": self.libraries["series"], "movies": self.libraries["movies"], "gems": self.rows["Hidden Gems"], "forgotten": self.rows["Forgotten Favorites"]}, f)

    def save(self):
        os.makedirs(self.args.out, exist_ok=True)
        with open(f"{self.args.out}/{self.args.rev}-results.json", "w") as f:
            json.dump(self.report, f, indent=1)
        md = [f"### {self.args.rev} ({self.args.sha})", ""]
        for profile, seen in self.report["profiles"].items():
            md += [f"**{profile}**", "", "| Place | Result |", "| - | - |"]
            for place, items in seen.items():
                cells = [i if isinstance(i, str) else i[0] + ("" if i[1] is None else f" ({i[1]})") for i in items]
                md.append(f"| {place} | {', '.join(cells) or 'nothing'} |")
            md.append("")
        with open(f"{self.args.out}/{self.args.rev}-summary.md", "w") as f:
            f.write("\n".join(md) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for flag in ("--rev", "--sha", "--out"):
        ap.add_argument(flag, required=True)
    sim = Sim(ap.parse_args())
    try:
        sim.run()
    finally:
        sim.save()
