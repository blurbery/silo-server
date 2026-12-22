#!/usr/bin/env python3
"""What Silo tells watch providers about plays that have already ended.

Two API servers (A and B) share one database. One profile is connected to the
published Simkl, MDBList and Floppy plugins, which talk to provider_stub.py.
Every step runs the same way on the build before the fix and after it.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STUB = "http://127.0.0.1:9911"
API = {"a": "http://127.0.0.1:8080", "b": "http://127.0.0.1:8081"}
DURATION = 7200
FILMS = {
    "Sherlock Jr.": ("tt0015324", "992"),
    "His Girl Friday": ("tt0032599", "3085"),
    "Night of the Living Dead": ("tt0063350", "10331"),
    "Charade": ("tt0056923", "4808"),
    "Nosferatu": ("tt0013442", "653"),
    "The General": ("tt0017925", "961"),
}
TITLE = {imdb: title for title, (imdb, _) in FILMS.items()}
SERVICES = ("simkl", "mdblist", "floppy")
TMP = os.environ["RUNNER_TEMP"]
DSN = os.environ["DATABASE_URL"]


def log(msg):
    print(datetime.now(timezone.utc).strftime("%H:%M:%SZ"), msg, flush=True)


def http(method, url, body=None, headers=None, timeout=60):
    hdrs = {"Accept": "application/json", "User-Agent": "sim-scrobble", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw, status, rh = resp.read(), resp.status, resp.headers
    except urllib.error.HTTPError as e:
        raw, status, rh = e.read(), e.code, e.headers
    except OSError as e:
        return 0, str(e), {}
    try:
        return status, json.loads(raw) if raw else None, rh
    except ValueError:
        return status, raw.decode("utf-8", "replace"), rh


def rows(sql):
    out = subprocess.run(["psql", DSN, "-X", "-tA", "-F", "|", "-c", sql], check=True, capture_output=True, text=True).stdout
    return [line.split("|") for line in out.splitlines() if line]


def server(action, name):
    log(f"server {name.upper()}: {action}")
    subprocess.run([os.path.join(HERE, "server.sh"), action, name], check=True)


def stub():
    return http("GET", STUB + "/__state")[1]


class Play:
    def __init__(self, sim, title, node="a"):
        self.sim, self.title, self.node, self.seq = sim, title, node, 0
        body = {
            "protocol_version": 3, "installation_id": sim.installation, "client_features": ["playback_plan_v3"],
            "file_id": sim.files[title], "profile_id": sim.profile, "playback_attempt_id": "sim-" + str(uuid.uuid4()),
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
        }
        out = sim.call("POST", "/api/v2/playback/start", body, node=node)
        self.id = out.get("session_id")
        if not self.id:
            out.pop("server_features", None)
            sys.exit(f"no session for {title}: {json.dumps(out)[:3000]}")
        log(f"{title}: play started on server {node.upper()} ({out.get('outcome')})")

    def progress(self, position):
        self.seq += 1
        out = self.sim.call("POST", f"/api/v2/playback/{self.id}/progress",
                            {"installation_id": self.sim.installation, "sequence": self.seq, "position": position, "is_paused": False}, node=self.node)
        self.position = position
        return out

    def stop(self, position):
        self.seq += 1
        return self.sim.call("DELETE", f"/api/v2/playback/{self.id}",
                             {"installation_id": self.sim.installation, "stop_id": str(uuid.uuid4()), "sequence": self.seq,
                              "position": position, "is_paused": False}, node=self.node)

    def lifecycle(self):
        r = rows(f"SELECT state, coalesce(end_reason,''), extract(epoch FROM now()-updated_at)::int, to_char(updated_at AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"') FROM playback_session_lifecycle WHERE session_id='{self.id}'")
        return r[0] if r else ["", "", "0", ""]

    def wait_ended(self, timeout):
        deadline = time.monotonic() + timeout
        while self.lifecycle()[0] != "stopped":
            if time.monotonic() > deadline:
                sys.exit(f"{self.title}: play did not end in {timeout}s: {self.lifecycle()}")
            time.sleep(2)
        log(f"{self.title}: play ended at {self.lifecycle()[3]} ({self.lifecycle()[1]})")


class Sim:
    def __init__(self, args):
        self.args, self.report, self.mark = args, {"rev": args.rev, "sha": args.sha, "steps": []}, 0

    def call(self, method, path, body=None, node="a", headers=None, ok=(200, 201, 202, 204), raw=False):
        h = {"Authorization": "Bearer " + self.token, "X-Silo-Device-Id": self.device, **(headers or {})}
        if getattr(self, "profile", None):
            h["X-Profile-Id"] = self.profile
        status, out, rh = http(method, API[node] + path, body, h)
        if status == 401:
            self.login()
            h["Authorization"] = "Bearer " + self.token
            status, out, rh = http(method, API[node] + path, body, h)
        if status not in ok:
            raise RuntimeError(f"{method} {path} on {node}: {status} {json.dumps(out)[:1500]}")
        return (out, rh) if raw else out

    def login(self):
        status, body, _ = http("POST", API["a"] + "/api/v2/auth/login", self.admin, {"X-Silo-Device-Id": self.device})
        if status != 200:
            status, body, _ = http("POST", API["b"] + "/api/v2/auth/login", self.admin, {"X-Silo-Device-Id": self.device})
        if status != 200:
            sys.exit(f"login: {status} {body}")
        self.token = body["access_token"]

    def ready(self, name, starts):
        path = f"{TMP}/silo-{name}.log"
        deadline = time.monotonic() + 300
        while True:
            text = open(path, errors="replace").read()
            if http("GET", API[name] + "/api/v1/health")[0] == 200 and text.count("deferred startup init completed") >= starts:
                break
            if time.monotonic() > deadline:
                sys.exit(f"server {name} not ready:\n" + text[-3000:])
            time.sleep(1)
        log(f"server {name.upper()}: up, startup work done")

    def step(self, name, note, extra=None, quiet=10):
        """Waits until the stub has been quiet, then records what it received."""
        count, since = len(stub()["calls"]), time.monotonic()
        while time.monotonic() - since < quiet:
            time.sleep(1)
            n = len(stub()["calls"])
            if n != count:
                count, since = n, time.monotonic()
        state = stub()
        calls = [dict(c, title=TITLE.get(c["imdb"], c["imdb"])) for c in state["calls"][self.mark:]]
        self.mark = len(state["calls"])
        accounts = {s: {k: {TITLE.get(i, i): v for i, v in vals.items()} for k, vals in a.items()} for s, a in state["accounts"].items()}
        entry = {"step": name, "note": note, "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "calls": calls, "accounts": accounts, "dashboard_open_scrobbles": self.open_scrobbles(), "sessions": self.sessions()}
        entry.update(extra or {})
        self.report["steps"].append(entry)
        log(f"--- {name}: {note}")
        for c in calls:
            log("    " + describe(c))
        if not calls:
            log("    no calls")
        log(f"    open scrobbles on the dashboard: {entry['dashboard_open_scrobbles']}")
        self.save()
        return entry

    def save(self):
        os.makedirs(self.args.out, exist_ok=True)
        with open(f"{self.args.out}/{self.args.rev}-results.json", "w") as f:
            json.dump(self.report, f, indent=1)

    def open_scrobbles(self):
        for node in ("a", "b"):
            if http("GET", API[node] + "/api/v1/health")[0] == 200:
                stats = self.call("GET", "/api/v2/admin/stats?refresh=true", node=node)
                return {p["display_name"]: p["open_scrobbles"] for p in stats["watch_providers"] if p["connected_profiles"]}

    def sessions(self):
        return [dict(zip(("title", "provider", "last_action", "stop_sent", "play"), r)) for r in rows("""
            SELECT m.title, split_part(c.provider,':',1) || CASE WHEN c.provider LIKE 'plugin:%' THEN ' (Floppy)' ELSE '' END,
                   s.last_action, s.stop_sent_at IS NOT NULL, coalesce(l.state,'')
            FROM watch_provider_scrobble_sessions s JOIN watch_provider_connections c ON c.id=s.connection_id
            LEFT JOIN media_items m ON m.content_id=s.media_item_id
            LEFT JOIN playback_session_lifecycle l ON l.session_id::text=s.playback_session_id
            ORDER BY s.started_at, 2""")]

    def capture(self, label):
        state = {"base": API["a"], "admin": self.admin}
        with open(f"{TMP}/capture.json", "w") as f:
            json.dump(state, f)
        subprocess.run(["node", "capture.mjs", "--state", f"{TMP}/capture.json", "--rev", self.args.rev, "--label", label, "--out", self.args.out], cwd=HERE, check=False)

    # ------------------------------------------------------------------

    def setup(self):
        self.device = str(uuid.uuid4())
        self.admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body, _ = http("POST", API["a"] + "/api/v2/auth/setup", {
            **self.admin, "email": "admin@example.test", "create_default_profile": True, "default_profile_name": "Viewer",
        }, {"X-Silo-Device-Id": self.device})
        if not 200 <= status < 300:
            sys.exit(f"setup: {status} {body}")
        self.token = body["access_token"]
        profiles = self.call("GET", "/api/v2/profiles")
        self.profile = (profiles.get("items") or profiles.get("profiles"))[0]["id"]
        self.call("POST", "/api/v2/libraries", {"name": "Movies", "type": "movies", "paths": [f"{TMP}/media"], "realtime_monitoring": False, "trailer_kinds": []})
        deadline = time.monotonic() + 300
        scanned = False
        while len(rows("SELECT 1 FROM media_files WHERE content_id IS NOT NULL AND content_id<>'' AND duration>0")) < len(FILMS):
            if not scanned and time.monotonic() > deadline - 280:
                self.call("POST", "/api/v2/admin/tasks/scan_libraries/run", ok=(200, 201, 202, 204, 409))
                scanned = True
            if time.monotonic() > deadline:
                sys.exit(f"scan: {rows('SELECT id, file_path, content_id, duration FROM media_files')}")
            time.sleep(2)
        time.sleep(5)
        self.files = {}
        for title, (imdb, tmdb) in FILMS.items():
            r = rows(f"SELECT f.id, f.content_id, m.title, coalesce(m.imdb_id,''), f.duration FROM media_files f JOIN media_items m ON m.content_id=f.content_id WHERE f.file_path LIKE '%{title}%'")
            log(f"film: {r[0][2]} imdb={r[0][3]} duration={r[0][4]}")
            self.files[title] = r[0][0]
            if r[0][3] != imdb:  # no metadata provider is installed; give the item its public IDs
                rows(f"UPDATE media_items SET imdb_id='{imdb}', tmdb_id='{tmdb}' WHERE content_id='{r[0][1]}'")
        self.installation = self.call("GET", "/api/v2/playback/capabilities")["installation_id"]
        self.plugins()
        # The dashboard's Watch providers widget is one an administrator adds.
        _, rh = self.call("GET", "/api/v2/admin/dashboard/layout", raw=True)
        self.call("PUT", "/api/v2/admin/dashboard/layout", {"layout": {"version": 1, "entries": [
            {"id": "watch-providers", "span": 12, "rows": 3}, {"id": "now-playing", "span": 12, "rows": 3}]}}, headers={"If-Match": rh["ETag"]})

    def plugins(self):
        repos = self.call("GET", "/api/v2/admin/plugins/repositories")["items"]
        repo = next(r["id"] for r in repos if r["source_kind"] == "silo")
        self.report["plugins"] = {}
        ids = {}
        for name, version in (("simkl", "0.5.3"), ("mdblist", "0.4.1"), ("floppy", "0.3.4")):
            out = self.call("POST", "/api/v2/admin/plugins/installations", {"repository_id": repo, "plugin_id": f"silo.watchprovider.{name}", "version": version})
            ids[name] = out["id"]
            if not out["enabled"]:
                self.call("PUT", f"/api/v2/admin/plugins/installations/{out['id']}", {"enabled": True})
            self.report["plugins"][name] = out["version"]
        self.call("PUT", f"/api/v2/admin/plugins/installations/{ids['simkl']}/config", {"key": "app", "value": {"client_id": "sim-client"}})
        deadline = time.monotonic() + 120
        while True:
            keys = {p["display_name"]: p["key"] for p in self.call("GET", "/api/v2/watch-providers")["items"]}
            if {"Simkl", "MDBList", "Floppy"} <= set(keys):
                break
            if time.monotonic() > deadline:
                sys.exit(f"providers: {keys}")
            time.sleep(2)
        log(f"providers: {keys}")
        self.report["provider_keys"] = keys
        self.call("POST", f"/api/v2/watch-providers/{keys['MDBList']}/auth/api-key", {"api_key": "sim-key"})
        self.call("POST", f"/api/v2/watch-providers/{keys['Floppy']}/auth/api-key", {"api_key": "sim-key", "connection_config": {"floppy": {"base_url": STUB}}})
        auth = self.call("POST", f"/api/v2/watch-providers/{keys['Simkl']}/auth/device-code")
        session = auth.get("id") or auth.get("auth_session_id")
        for _ in range(20):
            time.sleep(2)
            status, out, _ = http("POST", f"{API['a']}/api/v2/watch-providers/{keys['Simkl']}/auth/poll", {"auth_session_id": session},
                                  {"Authorization": "Bearer " + self.token, "X-Profile-Id": self.profile})
            if status == 200:
                break
        else:
            sys.exit(f"simkl sign-in: {status} {out}")
        # Only live scrobbling matters here, so list, history and rating sync are off.
        off = {k: False for k in ("import_watched_enabled", "import_progress_enabled", "export_watched_enabled", "import_favorites_enabled", "export_favorites_enabled",
                                  "import_watchlist_enabled", "export_watchlist_enabled", "import_ratings_enabled", "export_ratings_enabled", "sync_dropped_enabled")}
        for key in keys.values():
            _, rh = self.call("GET", f"/api/v2/watch-providers/{key}/connection/settings", raw=True)
            self.call("PATCH", f"/api/v2/watch-providers/{key}/connection", {**off, "scrobble_enabled": True}, headers={"If-Match": rh["ETag"]})

    def run(self):
        server("start", "a")
        self.ready("a", 1)
        self.setup()
        server("start", "b")
        self.ready("b", 1)
        self.mark = len(stub()["calls"])

        film = Play(self, "Sherlock Jr.")
        film.progress(3000)
        time.sleep(3)
        film.stop(7050)
        self.step("1-finished", "A film played to 98% and stopped by the viewer (must not change)")

        http("POST", STUB + "/__fail", {"service": "floppy", "imdb": FILMS["Charade"][0], "action": "stop"})
        abandoned = Play(self, "His Girl Friday")
        resumed = Play(self, "Night of the Living Dead")
        missed = Play(self, "Charade")
        abandoned.progress(0.85 * DURATION)
        resumed.progress(0.30 * DURATION)
        missed.progress(0.55 * DURATION)
        log("the app goes away: no more reports for these three")
        for play in (abandoned, resumed, missed):
            play.wait_ended(400)
        self.step("2-expired", "Three plays left at 85%, 30% and 55% ran out; Floppy answered 503 to the stop of Charade")
        self.capture("nothing-playing")

        http("POST", STUB + "/__fail", {})
        for service in ("simkl", "mdblist"):
            http("POST", STUB + "/__resume", {"service": service, "imdb": FILMS["Night of the Living Dead"][0], "progress": 70.0})
        live = Play(self, "Nosferatu", node="b")
        halt, position = threading.Event(), [0.5 * DURATION]

        def watch():
            while not halt.is_set():
                position[0] += 10
                try:
                    live.progress(position[0])
                except Exception:
                    traceback.print_exc()
                halt.wait(10)
        viewer = threading.Thread(target=watch)
        viewer.start()
        wait = 200 - min(int(p.lifecycle()[2]) for p in (abandoned, resumed, missed))
        time.sleep(max(wait, 15))
        self.step("3-before-restart", "Another app moved the resume point of Night of the Living Dead to 70%; Nosferatu is playing on server B")
        ended = {p.title: p.lifecycle()[3] for p in (abandoned, resumed, missed)}
        restart = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        server("stop", "a")
        server("start", "a")
        self.ready("a", 2)
        self.step("4-restart", "Server A restarted; Nosferatu kept playing on server B", {"plays_ended": ended, "restarted_at": restart, "nosferatu_play": live.lifecycle()[0]}, quiet=15)
        self.capture("one-playing")

        halt.set()
        viewer.join()
        out = live.stop(position[0] + 5)
        log(f"Nosferatu stopped by the viewer: {out}")
        self.step("5-live-ends", "The viewer stopped Nosferatu on server B")
        server("stop", "b")

        cut = Play(self, "The General")
        cut.progress(0.40 * DURATION)
        time.sleep(3)
        self.step("6-playing", "The General is playing at 40% on server A")
        server("kill", "a")
        subprocess.run(["pkill", "-9", "-f", f"{TMP}/server-a/plugins"], check=False)
        server("start", "a")
        self.ready("a", 3)
        started = time.monotonic()
        self.step("7-killed", "Server A was killed while The General played, and started again", {"the_general_play": cut.lifecycle()[0]}, quiet=15)
        cut.wait_ended(900)
        self.step("8-cut-off-play-ended", "Silo ended the play the kill cut off", {"the_general_ended": cut.lifecycle()[3]})
        if self.args.resweep:
            log("waiting for 37 minutes after the start")
            while time.monotonic() - started < 37 * 60:
                time.sleep(30)
                stub()
            self.step("9-37-minutes-later", "37 minutes after server A started again", {"the_general_ended": cut.lifecycle()[3]})
        server("stop", "a")
        server("start", "a")
        self.ready("a", 4)
        self.step("10-restart-again", "Server A restarted once more", quiet=15)


def describe(c):
    text = f"{c['at']} {c['service']:<7} {c['action']:<5} {c['title']} at {c['progress']}%"
    if c.get("played_at"):
        text += f", played_at {c['played_at'][:19]}Z"
    return text + ("" if c["answer"] == 200 else f" -> {c['answer']}")


def summary(report):
    md = [f"### {report['rev']} ({report['sha']})", "", f"Plugins: {report.get('plugins')}, keys {report.get('provider_keys')}", ""]
    for s in report["steps"]:
        md += [f"**{s['step']}**: {s['note']} ({s['at']})", "", "```"]
        md += [describe(c) for c in s["calls"]] or ["no calls"]
        md += ["```", "", f"Open scrobbles: {s['dashboard_open_scrobbles']}"]
        for k in ("plays_ended", "restarted_at", "nosferatu_play", "the_general_play", "the_general_ended"):
            if k in s:
                md.append(f"- {k}: {s[k]}")
        md.append("")
    last = report["steps"][-1] if report["steps"] else None
    if last:
        md += ["Account state at the end:", "", "```", json.dumps(last["accounts"], indent=1), "```"]
    return "\n".join(md) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rev", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--resweep", action="store_true")
    sim = Sim(ap.parse_args())
    try:
        sim.run()
    finally:
        sim.save()
        with open(f"{sim.args.out}/{sim.args.rev}-summary.md", "w") as f:
            f.write(summary(sim.report))


if __name__ == "__main__":
    main()
