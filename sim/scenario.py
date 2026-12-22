#!/usr/bin/env python3
"""Two devices, one profile: a film finished offline on the first syncs after
the second saved newer progress. Every write goes through the public v2 API
(and the Audiobookshelf API for un-finishing a book); the database is only
read, to show the row behind each answer. Same steps on both builds.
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
from datetime import datetime, timedelta, timezone

API = "http://127.0.0.1:8080"
ABS = "http://127.0.0.1:13378"
TMP = os.environ["RUNNER_TEMP"]
DSN = os.environ["DATABASE_URL"]
DURATION = 7200
FILMS = ["Charade", "His Girl Friday", "Nosferatu", "The General", "Sherlock Jr", "Night of the Living Dead"]
NOW = datetime.now(timezone.utc)
YESTERDAY = (NOW - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
AT_14, AT_15 = YESTERDAY.replace(hour=14), YESTERDAY.replace(hour=15)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg):
    print(datetime.now(timezone.utc).strftime("%H:%M:%SZ"), msg, flush=True)


def http(method, url, body=None, headers=None):
    hdrs = {"Accept": "application/json", "User-Agent": "sim-offline-completion", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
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
    out = subprocess.run(["psql", DSN, "-X", "-tA", "-F", "|", "-c", sql], check=True, capture_output=True, text=True).stdout
    return [line.split("|") for line in out.splitlines() if line]


class Device:
    """One signed-in device: its own device ID and its own login."""

    def __init__(self, sim, name):
        self.sim, self.name, self.id = sim, name, str(uuid.uuid4())
        status, body = http("POST", API + "/api/v2/auth/login", sim.admin, {"X-Silo-Device-Id": self.id, "X-Silo-Device-Name": name})
        if status != 200:
            sys.exit(f"login on {name}: {status} {body}")
        self.token = body["access_token"]

    def call(self, method, path, body=None, ok=(200, 201, 202, 204)):
        h = {"Authorization": "Bearer " + self.token, "X-Silo-Device-Id": self.id, "X-Silo-Device-Name": self.name}
        if self.sim.profile:
            h["X-Profile-Id"] = self.sim.profile
        status, out = http(method, API + path, body, h)
        if status not in ok:
            raise RuntimeError(f"{method} {path} on {self.name}: {status} {json.dumps(out)[:1500]}")
        return out

    def sync(self, item, percent, at=None):
        write = {"media_item_id": item, "position_ms": DURATION * 10 * percent, "duration_ms": DURATION * 1000}
        if at:
            write["updated_at"] = iso(at)
        answer = self.call("POST", "/api/v2/sync/progress", {"items": [write]})
        return {"request": {"items": [write]}, "answer": answer}


class Sim:
    def __init__(self, args):
        self.args, self.profile, self.items = args, None, {}
        self.report = {"rev": args.rev, "sha": args.sha, "cases": []}

    def setup(self):
        deadline = time.monotonic() + 300
        while http("GET", API + "/api/v1/health")[0] != 200:
            if time.monotonic() > deadline:
                sys.exit("the server never became healthy")
            time.sleep(1)
        self.admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body = http("POST", API + "/api/v2/auth/setup", {
            **self.admin, "email": "admin@example.test", "create_default_profile": True, "default_profile_name": "Viewer",
        }, {"X-Silo-Device-Id": str(uuid.uuid4())})
        if not 200 <= status < 300:
            sys.exit(f"setup: {status} {body}")
        self.tablet, self.tv = Device(self, "Tablet"), Device(self, "Living room")
        self.profile = self.tv.call("GET", "/api/v2/profiles")["items"][0]["id"]
        self.library = {}
        for name, kind in (("Movies", "movies"), ("Audiobooks", "audiobooks")):
            out = self.tv.call("POST", "/api/v2/libraries", {"name": name, "type": kind, "paths": [f"{TMP}/media/{kind}"], "realtime_monitoring": False, "trailer_kinds": []})
            self.library[kind] = out["id"]
        started, scanned = time.monotonic(), False
        while True:
            found = {r[0]: r[1] for r in rows("SELECT f.file_path, f.content_id FROM media_files f JOIN media_items m ON m.content_id=f.content_id WHERE f.duration>0")}
            if len(found) >= len(FILMS) + 2:
                break
            if not scanned and time.monotonic() - started > 30:
                self.tv.call("POST", "/api/v2/admin/tasks/scan_libraries/run", ok=(200, 201, 202, 204, 409))
                scanned = True
            if time.monotonic() - started > 300:
                sys.exit(f"scan: {found}")
            time.sleep(2)
        time.sleep(8)
        for title in FILMS + ["The Paper Lighthouse", "The Glass Harbour"]:
            self.items[title] = next(c for p, c in found.items() if title in p)
        for r in rows("SELECT content_id, type, title FROM media_items ORDER BY 2,3"):
            log(f"item: {r}")

    def state(self, title):
        item = self.items[title]
        entries = [e for e in self.tv.call("GET", "/api/v2/progress?limit=200")["items"] if e["media_item_id"] == item]
        completed = [e["media_item_id"] for e in self.tv.call("GET", "/api/v2/progress?status=completed&limit=200")["items"]]
        history = [h for h in self.tv.call("GET", "/api/v2/history?limit=100")["items"] if item in json.dumps(h)]
        row = rows(f"SELECT completed, position_seconds, to_char(updated_at AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS'), to_char(event_at AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS'), synced_seq FROM user_watch_progress WHERE media_item_id='{item}'")
        return {
            "progress": entries[0] if entries else None,
            "listed_as_completed": item in completed,
            "on_watchlist": self.tv.call("GET", f"/api/v2/watchlist/{item}/membership")["is_member"],
            "history_entries": len(history),
            "row": dict(zip(("completed", "position", "updated_at", "event_at", "synced_seq"), row[0])) if row else None,
        }

    def case(self, name, title, note, steps):
        log(f"=== {name}: {note}")
        entry = {"case": name, "title": title, "note": note, "steps": []}
        self.report["cases"].append(entry)
        for label, action in steps:
            result = action()
            time.sleep(2)
            step = {"step": label, "result": result, "state": self.state(title)}
            entry["steps"].append(step)
            log(f"{label}")
            log(f"    answer {json.dumps(result.get('answer') if isinstance(result, dict) else result)}")
            log(f"    state  {json.dumps(step['state'])}")
        self.save()

    def play(self, title, upto):
        """A streamed play on the TV: start, one report, stop."""
        item = self.items[title]
        file_id = rows(f"SELECT id FROM media_files WHERE content_id='{item}'")[0][0]
        installation = self.tv.call("GET", "/api/v2/playback/capabilities")["installation_id"]
        out = self.tv.call("POST", "/api/v2/playback/start", {
            "protocol_version": 3, "installation_id": installation, "client_features": ["playback_plan_v3"],
            "file_id": file_id, "profile_id": self.profile, "playback_attempt_id": "sim-" + str(uuid.uuid4()),
            "quality_preference": "auto", "subtitle_fidelity_preference": "compatible", "start_position": 0,
            "client_capabilities": {
                "video_evidence": "exact", "audio_evidence": "exact", "codecs_video": ["h264"],
                "codecs_video_hardware": ["h264"], "codecs_audio": ["aac"], "containers": ["mp4"],
                "max_resolution": "1080p", "hdr": False,
                "video_decode": [{"codec": "h264", "profiles": ["high", "main", "baseline", "constrained baseline"], "levels": [41], "bit_depths": [8],
                                  "max_width": 1920, "max_height": 1080, "max_frame_rate": 60, "max_bitrate_kbps": 20000, "hardware": True}]},
            "client_playback_context": {
                "protocol_version": 3, "form_factor": "tv", "app_version": "3.0-sim",
                "device": {"platform": "android", "os_version": "15", "manufacturer": "Sim", "model": "Sim TV",
                           "platform_details": {"abis": "arm64-v8a", "sdk_int": "35"}},
                "output": {"output_context_id": "7"},
                "deliveries": {"original_http": {
                    "enabled": True, "supported_on_device": True, "containers": ["mp4"], "video_codecs": ["h264"],
                    "audio_decode_codecs": ["aac"], "audio_passthrough_codecs": [],
                    "subtitles": {k: False for k in ("embedded_text", "sidecar_text", "ass_styling", "embedded_bitmap", "sidecar_bitmap", "font_attachments")},
                    "features": [], "auth_header_refresh": True, "validated_claims": [], "transformations": []}}},
        })
        session = out.get("session_id")
        if not session:
            raise RuntimeError(f"no session for {title}: {json.dumps(out)[:1500]}")
        report = {"installation_id": installation, "position": upto, "is_paused": False}
        self.tv.call("POST", f"/api/v2/playback/{session}/progress", {**report, "sequence": 1})
        time.sleep(2)
        self.tv.call("DELETE", f"/api/v2/playback/{session}", {**report, "sequence": 2, "stop_id": str(uuid.uuid4())})
        return {"answer": {"streamed_to_seconds": upto, "outcome": out.get("outcome")}}

    def abs_finished(self, title, finished):
        status, body = http("POST", ABS + "/login", self.admin, {"x-return-tokens": "true"})
        if status != 200:
            raise RuntimeError(f"abs login: {status} {body}")
        token = body["user"].get("accessToken") or body["user"]["token"]
        status, out = http("PATCH", f"{ABS}/api/me/progress/{self.items[title]}", {"isFinished": finished, "duration": DURATION}, {"Authorization": "Bearer " + token})
        if status != 200:
            raise RuntimeError(f"abs progress: {status} {out}")
        return {"answer": {"audiobookshelf_api": status, "isFinished": finished}}

    def run(self):
        self.setup()
        tablet, tv, items = self.tablet, self.tv, self.items
        hour_ago = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)

        def watchlist(title):
            tv.call("PUT", f"/api/v2/watchlist/{items[title]}")
            return {"answer": "204"}

        def unmark(title):
            tv.call("DELETE", f"/api/v2/watched/{items[title]}")
            return {"answer": "204"}

        # A film nobody finishes stays on the watchlist on both builds.
        watchlist("Night of the Living Dead")

        t = "Charade"
        self.case("1-finished-offline", t, "The tablet finished the film offline at 14:00; the TV reached 10% at 15:00; the tablet syncs last", [
            ("The film is on the watchlist", lambda: watchlist(t)),
            ("TV: 10% at 15:00", lambda: tv.sync(items[t], 10, AT_15)),
            ("Tablet reconnects: finished at 14:00", lambda: tablet.sync(items[t], 100, AT_14)),
            ("Tablet sends the same report again", lambda: tablet.sync(items[t], 100, AT_14)),
        ])
        t = "His Girl Friday"
        self.case("2-finished-offline-streamed-since", t, "Finished offline an hour ago; the TV streamed the first 10% just now; the tablet syncs last", [
            ("TV: streams to 10% and stops", lambda: self.play(t, 720)),
            ("Tablet reconnects: finished an hour ago", lambda: tablet.sync(items[t], 100, hour_ago)),
        ])
        t = "Nosferatu"
        self.case("3-marked-unwatched-since", t, "Finished offline an hour ago; marked unwatched on the TV, then played to 10% there; the tablet syncs last", [
            ("TV: mark unwatched", lambda: unmark(t)),
            ("TV: 10% now", lambda: tv.sync(items[t], 10)),
            ("Tablet reconnects: finished an hour ago", lambda: tablet.sync(items[t], 100, hour_ago)),
        ])
        t = "The General"
        self.case("4-older-partial", t, "The tablet stopped at 50% at 14:00; the TV reached 10% at 15:00; the tablet syncs last", [
            ("TV: 10% at 15:00", lambda: tv.sync(items[t], 10, AT_15)),
            ("Tablet reconnects: 50% at 14:00", lambda: tablet.sync(items[t], 50, AT_14)),
        ])
        t = "Sherlock Jr"
        self.case("5-finish-is-newest", t, "The TV reached 10% at 14:00; the tablet finished at 15:00 and syncs", [
            ("TV: 10% at 14:00", lambda: tv.sync(items[t], 10, AT_14)),
            ("Tablet reconnects: finished at 15:00", lambda: tablet.sync(items[t], 100, AT_15)),
        ])
        t = "The Paper Lighthouse"
        self.case("6-audiobook-unfinished-since", t, "A book finished offline an hour ago; finished and then marked not finished in an Audiobookshelf app; the tablet syncs last", [
            ("Audiobookshelf app: finished", lambda: self.abs_finished(t, True)),
            ("Audiobookshelf app: not finished", lambda: self.abs_finished(t, False)),
            ("Tablet reconnects: finished an hour ago", lambda: tablet.sync(items[t], 100, hour_ago)),
        ])
        t = "The Glass Harbour"
        self.case("7-audiobook-finished-offline", t, "The case 1 steps on an audiobook", [
            ("TV: 10% at 15:00", lambda: tv.sync(items[t], 10, AT_15)),
            ("Tablet reconnects: finished at 14:00", lambda: tablet.sync(items[t], 100, AT_14)),
        ])
        with open(f"{TMP}/capture.json", "w") as f:
            json.dump({"base": API, "admin": self.admin, "library": self.library["movies"]}, f)

    def save(self):
        os.makedirs(self.args.out, exist_ok=True)
        with open(f"{self.args.out}/{self.args.rev}-results.json", "w") as f:
            json.dump(self.report, f, indent=1)

    def summary(self):
        md = [f"### {self.args.rev} ({self.args.sha})", ""]
        for c in self.report["cases"]:
            md += [f"**{c['case']}** ({c['title']}): {c['note']}", "", "| Step | Sync answer | Watched | Position | Updated | Watchlist | History | synced_seq |", "| - | - | - | - | - | - | - | - |"]
            for s in c["steps"]:
                p, r = s["state"]["progress"] or {}, s["state"]["row"] or {}
                answer = s["result"]["answer"]
                if isinstance(answer, dict) and "items" in answer:
                    answer = answer["items"][0]["status"]
                md.append(f"| {s['step']} | {answer} | {p.get('completed', 'no entry')} | {p.get('position_seconds', '')} | {p.get('updated_at', '')} | {s['state']['on_watchlist']} | {s['state']['history_entries']} | {r.get('synced_seq', '')} |")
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
        sim.summary()
