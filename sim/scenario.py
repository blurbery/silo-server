#!/usr/bin/env python3
"""Drives the edit-during-refresh simulation (stdlib only).

An unmodified Silo server reads a movie library from a share whose folder
listings can be slowed down (slowfs). The titles take their metadata from the
built-in NFO provider. Each title's banner.jpg is deleted before its refresh,
so the refresh lists the title's folder once more, to confirm the banner is
gone, after it has read the item and before it writes it.

Phases, each its own command so web captures can run in between:

  setup      Administrator, library, first scan, artwork settled.
  calibrate  Refresh one title on the slow share with nobody editing, and find
             which folder listing falls between the item read and the item write.
  race       Refresh three titles on the slow share. While that listing is
             pending, save an edit through the admin API: a new title and
             overview and a cleared IMDb rating, with their locks, as the
             Edit Metadata dialog sends them.
  controls   Fast share. A later refresh of an edited title after its NFO
             changed, an edit saved before a refresh, and an unlocked title.
  natural    Fast share, nothing deleted. Time the read-to-write gap of
             ordinary refreshes, then save edits at random moments of them.
  reset      Fast share. Reset to Provider on an edited title.
"""

import argparse
import json
import os
import random
import re
import secrets
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

MOUNT = "/mnt/media"
LISTING_MS = 3000
NAME, OVERVIEW, RATING = 0, 1, 6  # MetadataField lock numbers
RACE = ["Harbour Lights", "Paper Kites", "Winter Orchard"]
CALIBRATE, SAVED_FIRST, UNLOCKED = "Copper Hill", "Salt Road", "Glass Meadow"
NATURAL = [f"Quiet Street {i:02d}" for i in range(1, 21)]
TITLES = RACE + [CALIBRATE, SAVED_FIRST, UNLOCKED] + NATURAL
YEAR = 2021


def edited(title):
    return f"{title}: Restored Cut"


EDIT_OVERVIEW = "An overview an administrator wrote by hand."


def nfo(title, number, overview):
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <title>{title}</title>
  <year>{YEAR}</year>
  <plot>{overview}</plot>
  <genre>Drama</genre>
  <uniqueid type="tmdb" default="true">{number}</uniqueid>
  <ratings><rating name="imdb" max="10"><value>8.4</value><votes>1200</votes></rating></ratings>
</movie>
"""


def folder_of(title):
    return f"{title} ({YEAR})"


def make_media(backing, sample, art):
    """Writes the synthetic library. Run before the share is mounted."""
    for i, title in enumerate(TITLES):
        d = os.path.join(backing, "MOVIES", folder_of(title))
        os.makedirs(d, exist_ok=True)
        for src, name in ((sample, folder_of(title) + ".mkv"), (f"{art}/poster.jpg", "poster.jpg"),
                          (f"{art}/fanart.jpg", "fanart.jpg"), (f"{art}/banner.jpg", "banner.jpg")):
            with open(src, "rb") as r, open(os.path.join(d, name), "wb") as w:
                w.write(r.read())
        with open(os.path.join(d, "movie.nfo"), "w") as f:
            f.write(nfo(title, 99900001 + i, f"The provider's overview of {title}."))


def http(method, url, body=None, headers=None, timeout=120):
    hdrs = {"Accept": "application/json", "User-Agent": "sim-edit-race"}
    hdrs.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
        return 0, str(e)
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, raw.decode("utf-8", "replace")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def ms():
    return int(time.time() * 1000)


class Sim:
    def __init__(self, args):
        self.args = args
        self.api = args.api.rstrip("/")
        self.state = {"results": {}}
        if os.path.exists(args.state):
            with open(args.state) as f:
                self.state = json.load(f)

    def save(self):
        with open(self.args.state, "w") as f:
            json.dump(self.state, f, indent=2)

    def result(self, key, value):
        self.state["results"][key] = value
        self.save()
        log(f"{key}: {json.dumps(value, indent=1)}")

    # Access ------------------------------------------------------------------

    def psql(self, sql):
        out = subprocess.run(["psql", self.args.dsn, "-tAc", sql], check=True, capture_output=True, text=True)
        return out.stdout.strip()

    def rows(self, sql):
        text = self.psql(f"SELECT coalesce(json_agg(t), '[]') FROM ({sql}) t")
        return json.loads(text)

    def login(self):
        status, body = http("POST", self.api + "/api/v2/auth/login", self.state["admin"],
                            headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"})
        if status != 200:
            sys.exit(f"login failed: {status} {body}")
        self.state["token"] = body["access_token"]
        self.save()

    def call(self, method, path, body=None):
        for attempt in range(2):
            headers = {"Authorization": "Bearer " + self.state["token"]}
            if self.state.get("profile"):
                headers["X-Profile-Id"] = self.state["profile"]
            status, resp = http(method, self.api + path, body, headers=headers)
            if status != 401 or attempt:
                break
            self.login()
        if not 200 <= status < 300:
            sys.exit(f"{method} {path} failed: {status} {resp}")
        return resp

    def share(self, listing_ms):
        with open(os.path.join(self.args.control, "ms_per_listing"), "w") as f:
            f.write(str(listing_ms))

    def media(self, title, name):
        return os.path.join(self.args.backing, "MOVIES", folder_of(title), name)

    def listings(self, title, since):
        """The openings of the title's folder that began at or after since."""
        path, out = "MOVIES/" + folder_of(title), []
        with open(self.args.share_log) as f:
            for line in f:
                m = re.match(r"(\d+) (start|end) (.*)$", line.rstrip("\n"))
                if not m or m[3] != path:
                    continue
                if m[2] == "start" and int(m[1]) >= since:
                    out.append([int(m[1]), None])
                elif m[2] == "end":
                    pending = next((o for o in out if o[1] is None), None)
                    if pending:
                        pending[1] = int(m[1])
        return out

    def statements(self, content_id, since):
        """The item reads, edits and writes of content_id in the database's log.

        Each entry is [completion time in ms, kind]. PostgreSQL logs a
        statement when it completes, with its duration.
        """
        stamp = datetime.fromtimestamp(since / 1000 - 1, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        raw = subprocess.run(["docker", "logs", "--since", stamp, self.args.postgres], check=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace").stdout
        entries, current = [], None
        for line in raw.splitlines():
            m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) UTC\|(\d+)\|(LOG|DETAIL):\s+(.*)$", line)
            if m:
                at = int(datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc).timestamp() * 1000)
                current = {"at": at, "pid": m[2], "level": m[3], "text": m[4]}
                entries.append(current)
            elif current is not None:
                current["text"] += "\n" + line
        out, last = [], {}
        for e in entries:
            if e["level"] == "LOG":
                last[e["pid"]] = e
                continue
            stmt = last.pop(e["pid"], None)
            if stmt is None or stmt["at"] < since or f"'{content_id}'" not in e["text"]:
                continue
            text = " ".join(stmt["text"].split())
            if " bind " in text[:60] or " parse " in text[:60]:
                continue
            if "SELECT content_id, type, title" in text and "FROM media_items WHERE content_id = $1" in text:
                out.append([stmt["at"], "read"])
            elif "INSERT INTO media_items (" in text:
                out.append([stmt["at"], "write"])
            elif "UPDATE media_items SET title" in text and "locked_fields" in text:
                out.append([stmt["at"], "edit"])
        return out

    def item(self, title):
        return self.state["ids"][title]

    def stored(self, title):
        cid = self.item(title)
        row = self.rows(f"SELECT title, overview, rating_imdb, locked_fields FROM media_items WHERE content_id = '{cid}'")[0]
        row["rating_sources"] = [r["source"] for r in self.rows(
            f"SELECT source FROM media_item_rating_sources WHERE content_id = '{cid}' ORDER BY source")]
        row["locked_fields"] = sorted(row["locked_fields"] or [])
        return row

    def served(self, title):
        """The same fields as the title page and Edit Metadata read them."""
        d = self.call("GET", f"/api/v2/catalog/items/{self.item(title)}")
        return {k: d.get(k) for k in ("title", "overview", "rating_imdb", "locked_fields")}

    def refresh(self, title, mode="quick"):
        return self.call("POST", f"/api/v2/admin/items/{self.item(title)}/refresh-metadata", {"mode": mode})["id"]

    def wait_job(self, job_id, timeout=300, poll=0.25):
        deadline = time.monotonic() + timeout
        while True:
            row = self.rows(f"SELECT status, error_message FROM admin_jobs WHERE id = '{job_id}'")[0]
            if row["status"] == "completed":
                return
            if row["status"] in ("failed", "cancelled"):
                sys.exit(f"refresh job {job_id} {row['status']}: {row['error_message']}")
            if time.monotonic() > deadline:
                sys.exit(f"refresh job {job_id} did not finish")
            time.sleep(poll)

    def edit(self, title, new_title=None):
        self.call("PATCH", f"/api/v2/admin/items/{self.item(title)}/metadata", {
            "title": new_title or edited(title), "overview": EDIT_OVERVIEW, "rating_imdb": None,
            "locked_fields": [NAME, OVERVIEW, RATING],
        })

    # Phases ------------------------------------------------------------------

    def setup(self):
        deadline = time.monotonic() + 300
        while http("GET", self.api + "/api/v1/health")[0] != 200:
            if time.monotonic() > deadline:
                sys.exit("timed out waiting for health")
            time.sleep(1)
        admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body = http("POST", self.api + "/api/v2/auth/setup", {
            "username": admin["username"], "email": "admin@example.test", "password": admin["password"],
            "create_default_profile": True, "default_profile_name": admin["username"],
        }, headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"})
        if not 200 <= status < 300:
            sys.exit(f"setup failed: {status} {body}")
        self.state.update(admin=admin, token=body["access_token"], results={})
        self.save()
        profiles = self.call("GET", "/api/v2/profiles")
        self.state["profile"] = str((profiles["items"] if isinstance(profiles, dict) else profiles)[0]["id"])
        self.save()
        self.share(0)
        self.call("POST", "/api/v2/libraries", {
            "name": "Movies", "type": "movies", "paths": [f"{MOUNT}/MOVIES"],
            "realtime_monitoring": False, "trailer_kinds": [],
        })
        time.sleep(3)
        if int(self.psql("SELECT count(*) FROM scan_runs")) == 0:
            self.call("POST", "/api/v2/admin/tasks/scan_libraries/run")
        # Settled: every title matched, with its banner copied to artwork storage.
        deadline = time.monotonic() + 420
        while True:
            rows = self.rows("SELECT content_id, title, status, banner_path, banner_source_path, rating_imdb FROM media_items ORDER BY title")
            ready = [r for r in rows if r["status"] == "matched" and r["banner_path"] and r["banner_source_path"]]
            if len(ready) == len(TITLES):
                break
            if time.monotonic() > deadline:
                sys.exit(f"setup: {len(ready)}/{len(TITLES)} titles ready: {json.dumps(rows[:4])}")
            time.sleep(3)
        self.state["ids"] = {r["title"]: r["content_id"] for r in rows}
        self.save()
        time.sleep(20)
        chain = self.rows("SELECT DISTINCT capability_id, content_level, enabled FROM library_provider_chains ORDER BY 1, 2")
        self.result("setup", {"titles": len(rows), "provider_chain": chain, "example": self.stored(RACE[0])})

    def calibrate(self):
        title = CALIBRATE
        os.remove(self.media(title, "banner.jpg"))
        self.share(LISTING_MS)
        since = ms()
        self.wait_job(self.refresh(title))
        done = ms()
        self.share(0)
        time.sleep(1)
        listings, statements = self.listings(title, since), self.statements(self.item(title), since)
        writes = [t for t, kind in statements if kind == "write"]
        found = None
        for w in writes:
            for index, (start, end) in enumerate(listings):
                reads = [t for t, kind in statements if kind == "read" and t <= start]
                if end and end <= w <= end + 1000 and reads and start - reads[-1] <= 1000:
                    found = {"listing_index": index, "read": reads[-1] - since, "listing": [start - since, end - since], "write": w - since}
                    break
            if found:
                break
        self.result("calibrate", {
            "listing_ms": LISTING_MS, "refresh_ms": done - since,
            "listings": [[a - since, (b or 0) - since] for a, b in listings],
            "statements": [[t - since, k] for t, k in statements], "window": found,
        })
        if not found:
            sys.exit("calibrate: no folder listing falls between an item read and the write that follows it")

    def race(self):
        index = self.state["results"]["calibrate"]["window"]["listing_index"]
        trials = []
        for title in RACE:
            before = self.stored(title)
            os.remove(self.media(title, "banner.jpg"))
            self.share(LISTING_MS)
            since = ms()
            job = self.refresh(title)
            deadline = time.monotonic() + 120
            while len(self.listings(title, since)) <= index:
                if time.monotonic() > deadline:
                    sys.exit(f"race: listing {index} of {title} never started")
                time.sleep(0.05)
            time.sleep(0.4)
            sent = ms()
            self.edit(title)
            replied = ms()
            saved = self.stored(title)
            self.wait_job(job)
            self.share(0)
            time.sleep(1)
            start, end = self.listings(title, since)[index]
            statements = self.statements(self.item(title), since)
            reads = [t for t, k in statements if k == "read" and t <= start]
            writes = [t for t, k in statements if k == "write" and t >= end]
            edits = [t for t, k in statements if k == "edit"]
            inside = bool(reads and writes and edits) and reads[-1] < sent and replied < end <= writes[0]
            after = self.stored(title)
            trials.append({
                "title": title, "edit_landed_inside_window": inside,
                "timeline_ms": {"refresh requested": 0, "refresh reads the item": reads[-1] - since if reads else None,
                                "folder listing starts": start - since, "edit sent": sent - since, "edit answered": replied - since,
                                "folder listing ends": end - since, "refresh writes the item": writes[0] - since if writes else None},
                "before_edit": before, "right_after_the_save": saved, "after_the_refresh": after, "served": self.served(title),
                "edit_kept": (after["title"], after["overview"], after["rating_imdb"], after["rating_sources"])
                             == (edited(title), EDIT_OVERVIEW, None, []),
            })
        self.result("race", trials)
        if not all(t["edit_landed_inside_window"] for t in trials):
            sys.exit("race: an edit missed the window; the trial proves nothing")

    def controls(self):
        self.share(0)
        out = {}

        # A later refresh, after the provider's own title and overview changed.
        title = RACE[1]
        with open(self.media(title, "movie.nfo"), "w") as f:
            f.write(nfo("Paper Kites (2021 Remaster)", 99900001 + TITLES.index(title), "The provider's corrected overview."))
        self.wait_job(self.refresh(title))
        out["later refresh of an edited title"] = self.stored(title)

        # An edit saved before the refresh starts was always kept.
        title = SAVED_FIRST
        self.edit(title)
        self.wait_job(self.refresh(title))
        out["edit saved before the refresh"] = self.stored(title)

        # An unlocked title still takes the provider's new values.
        title = UNLOCKED
        with open(self.media(title, "movie.nfo"), "w") as f:
            f.write(nfo("Glass Meadow Redux", 99900001 + TITLES.index(title), "The provider's corrected overview."))
        self.wait_job(self.refresh(title))
        out["unlocked title"] = self.stored(title)
        self.result("controls", out)

    def natural(self):
        self.share(0)
        gaps, spans = [], []
        for title in NATURAL:
            since = ms()
            self.wait_job(self.refresh(title), poll=0.05)
            spans.append(ms() - since)
            time.sleep(0.2)
            statements = self.statements(self.item(title), since)
            writes = [t for t, k in statements if k == "write"]
            if writes:
                reads = [t for t, k in statements if k == "read" and t <= writes[-1]]
                if reads:
                    gaps.append(writes[-1] - reads[-1])
        typical = statistics.median(spans)
        rng, lost, attempts = random.Random(6453), 0, 0
        for n in range(self.args.attempts):
            title = NATURAL[n % len(NATURAL)]
            self.call("PATCH", f"/api/v2/admin/items/{self.item(title)}/metadata", {"title": title, "locked_fields": []})
            job = self.refresh(title)
            time.sleep(rng.uniform(0, typical) / 1000)
            want = f"{title} edit {n}"
            self.edit(title, want)
            self.wait_job(job, poll=0.05)
            attempts += 1
            lost += self.stored(title)["title"] != want
        self.result("natural", {
            "refreshes_timed": len(gaps), "read_to_write_ms": {"median": statistics.median(gaps), "max": max(gaps), "all": gaps},
            "refresh_ms_median": typical, "random_edits": attempts, "random_edits_lost": lost,
        })

    def reset(self):
        title = RACE[0]
        before = self.stored(title)
        self.wait_job(self.refresh(title, "reset"))
        self.result("reset", {"title": title, "before": before, "after": self.stored(title), "served": self.served(title)})

    def summary(self):
        r, md = self.state["results"], [f"### {self.args.rev} ({self.args.sha})", ""]
        if "race" in r:
            md += ["| Title | Edit inside the window | Title after | IMDb rating after | Rating sources | Locks |", "|---|---|---|---|---|---|"]
            for t in r["race"]:
                a = t["after_the_refresh"]
                md.append(f"| {t['title']} | {t['edit_landed_inside_window']} | {a['title']} | {a['rating_imdb']} | {a['rating_sources']} | {a['locked_fields']} |")
            md += ["", "```json", json.dumps(r["race"][0], indent=1), "```"]
        for key in ("calibrate", "controls", "natural", "reset"):
            if key in r:
                md += ["", f"**{key}**", "", "```json", json.dumps(r[key], indent=1), "```"]
        os.makedirs(self.args.out, exist_ok=True)
        with open(os.path.join(self.args.out, "summary.md"), "w") as f:
            f.write("\n".join(md) + "\n")
        with open(os.path.join(self.args.out, f"{self.args.rev}-results.json"), "w") as f:
            json.dump(r, f, indent=2)


def main():
    if sys.argv[1:2] == ["media"]:
        return make_media(*sys.argv[2:5])
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["setup", "calibrate", "race", "controls", "natural", "reset", "summary"])
    for name in ("api", "state", "dsn", "control", "backing", "share-log", "postgres", "out", "rev", "sha"):
        ap.add_argument("--" + name, default=os.environ.get("SIM_" + name.upper().replace("-", "_"), ""))
    ap.add_argument("--attempts", type=int, default=20)
    args = ap.parse_args()
    getattr(Sim(args), args.phase)()


if __name__ == "__main__":
    main()
