#!/usr/bin/env python3
"""How often a watch provider receives each watched play when several API servers sync.

Up to three API servers (A, B and C) share one PostgreSQL and one Redis.
Profiles are connected to the published Simkl and MDBList plugins, which talk
to provider_stub.py. Every step runs the same way on the build before the fix
and on the build after it.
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
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STUB = "http://127.0.0.1:9911"
API = {"a": "http://127.0.0.1:8080", "b": "http://127.0.0.1:8081", "c": "http://127.0.0.1:8082"}
FILMS = 250
INTERVAL = 120  # seconds between scheduled syncs; Silo's default is an hour
TASK = "sync_watch_providers"
LOCK_CLASS = 0x57535745  # the fix's advisory lock class
TMP = os.environ["RUNNER_TEMP"]
DSN = os.environ["DATABASE_URL"]
FLOWS = ("import_watched_enabled", "import_progress_enabled", "export_watched_enabled", "import_favorites_enabled", "export_favorites_enabled",
         "import_watchlist_enabled", "export_watchlist_enabled", "import_ratings_enabled", "export_ratings_enabled", "sync_dropped_enabled", "scrobble_enabled")


def utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def log(msg):
    print(utc()[11:], msg, flush=True)


def http(method, url, body=None, headers=None, timeout=60):
    hdrs = {"Accept": "application/json", "User-Agent": "sim-provider-sync", **(headers or {})}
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


def server(action, *names):
    for name in names:
        log(f"server {name.upper()}: {action}")
        subprocess.run([os.path.join(HERE, "server.sh"), action, name], check=True)


def stub(path="/__state", body=None):
    return http("POST" if body is not None else "GET", STUB + path, body)[1]


def delay(read, write, **accounts):
    stub("/__delay", {"*": [read, write], **accounts})


def wait(what, check, timeout, every=0.5):
    deadline = time.monotonic() + timeout
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() > deadline:
            sys.exit(f"timed out after {timeout}s: {what}")
        time.sleep(every)


def export_locks():
    return int(rows(f"SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted AND classid={LOCK_CLASS}")[0][0])


class Sim:
    def __init__(self, args):
        self.args, self.starts, self.profiles = args, {"a": 0, "b": 0, "c": 0}, {}
        self.report = {"rev": args.rev, "sha": args.sha, "films": FILMS, "interval_seconds": INTERVAL, "steps": []}

    # -- API ------------------------------------------------------------

    def call(self, method, path, body=None, node="a", profile=None, headers=None, ok=(200, 201, 202, 204), etag=False):
        for attempt in range(2):
            h = {"Authorization": "Bearer " + self.token, "X-Silo-Device-Id": self.device, **(headers or {})}
            pid = self.profiles.get(profile or "viewer")
            if pid:
                h["X-Profile-Id"] = pid
            status, out, rh = http(method, API[node] + path, body, h)
            if status != 401 or attempt:
                break
            self.login(node)
        if status not in ok:
            raise RuntimeError(f"{method} {path} on {node}: {status} {json.dumps(out)[:1500]}")
        return (out, rh["ETag"]) if etag else out

    def login(self, node):
        status, body, _ = http("POST", API[node] + "/api/v2/auth/login", self.admin, {"X-Silo-Device-Id": self.device})
        if status != 200:
            sys.exit(f"login: {status} {body}")
        self.token = body["access_token"]

    def start(self, *names):
        for name in names:
            server("start", name)
            self.starts[name] += 1
        for name in names:
            path = f"{TMP}/silo-{name}.log"
            wait(f"server {name} ready", lambda: http("GET", API[name] + "/api/v1/health")[0] == 200
                 and open(path, errors="replace").read().count("deferred startup init completed") >= self.starts[name], 300, 1)
        log(f"up: {', '.join(n.upper() for n in names)}")

    def schedule(self, seconds, node="a"):
        """Saves the task's schedule and applies it on this server; the others read it when they start."""
        _, tag = self.call("GET", f"/api/v2/admin/tasks/{TASK}/triggers", node=node, etag=True)
        triggers = [{"type": "interval", "interval_ms": seconds * 1000}] if seconds else []
        self.call("PUT", f"/api/v2/admin/tasks/{TASK}/triggers", {"triggers": triggers}, node=node, headers={"If-Match": tag})

    def run_now(self, node):
        self.call("POST", f"/api/v2/admin/tasks/{TASK}/run", node=node)

    def rounds(self, since):
        return int(rows(f"SELECT count(*) FROM task_executions WHERE task_key='{TASK}' AND started_at>='{since}'")[0][0])

    def connect(self, service, profile, account=None, node="a", **flags):
        key = self.keys[service]
        if service == "mdblist":
            self.call("POST", f"/api/v2/watch-providers/{key}/auth/api-key", {"api_key": account or profile}, node=node, profile=profile)
        else:
            stub("/__signin", {"name": account or profile})
            auth = self.call("POST", f"/api/v2/watch-providers/{key}/auth/device-code", node=node, profile=profile)
            session = auth.get("id") or auth.get("auth_session_id")

            def poll():
                status, out, _ = http("POST", f"{API[node]}/api/v2/watch-providers/{key}/auth/poll", {"auth_session_id": session},
                                      {"Authorization": "Bearer " + self.token, "X-Profile-Id": self.profiles[profile]})
                return status == 200
            wait("simkl sign-in", poll, 60, 2)
        if flags:
            self.settings(service, profile, node=node, **{**{f: False for f in FLOWS}, **flags})

    def settings(self, service, profile, node="a", **flags):
        path = f"/api/v2/watch-providers/{self.keys[service]}/connection"
        _, tag = self.call("GET", path + "/settings", node=node, profile=profile, etag=True)
        self.call("PATCH", path, flags, node=node, profile=profile, headers={"If-Match": tag})

    def disconnect(self, service, profile, node="a"):
        self.call("DELETE", f"/api/v2/watch-providers/{self.keys[service]}/connection", node=node, profile=profile)

    def sync_now(self, service, profile, node="a"):
        self.call("POST", f"/api/v2/watch-providers/{self.keys[service]}/sync", node=node, profile=profile)

    # -- Recording ------------------------------------------------------

    def step(self, name, note, since, accounts, extra=None):
        state = stub()
        calls = [c for c in state["calls"] if c["at"] >= since and c["account"] in accounts and c["kind"] != "other"]
        entry = {"step": name, "note": note, "since": since, "until": utc(), "calls": calls, "received": {}, "runs": self.runs(since)}
        for account, plays in state["plays"].items():
            if account.split("/")[1] in accounts:
                counts = list(plays.values())
                entry["received"][account] = {"different plays": len(counts), "sends": sum(counts), "sent more than once": sum(n > 1 for n in counts),
                                              "most sends of one play": max(counts, default=0)}
        entry.update(extra or {})
        self.report["steps"].append(entry)
        log(f"--- {name}: {note}")
        for c in calls:
            log("    " + describe(c))
        log(f"    received: {json.dumps(entry['received'])}")
        for r in entry["runs"]:
            log(f"    run: {r}")
        self.save()
        return entry

    def runs(self, since):
        cols = ("profile", "provider", "trigger", "status", "started", "completed", "outbound_found", "outbound_sent", "inbound_watched_found", "warning", "error")
        clock = "to_char({} AT TIME ZONE 'UTC','HH24:MI:SS.MS')"
        found = rows(f"""SELECT p.name, r.provider, r.trigger, r.status, {clock.format('r.started_at')}, coalesce({clock.format('r.completed_at')},''),
            r.outbound_found, r.outbound_sent, r.inbound_watched_found, coalesce(r.warning,''), coalesce(r.error,'')
            FROM watch_provider_sync_runs r JOIN watch_provider_connections c ON c.id=r.connection_id JOIN user_profiles p ON p.id=c.profile_id AND p.user_id=c.user_id
            WHERE r.started_at>='{since}' ORDER BY r.started_at""")
        return [dict(zip(cols, r)) for r in found]

    def capture(self, label, profile):
        with open(f"{TMP}/capture.json", "w") as f:
            json.dump({"base": API["a"], "admin": self.admin}, f)
        subprocess.run(["node", "capture.mjs", "--state", f"{TMP}/capture.json", "--rev", self.args.rev, "--label", label, "--profile", profile,
                        "--out", self.args.out], cwd=HERE, check=False)

    def save(self):
        os.makedirs(self.args.out, exist_ok=True)
        with open(f"{self.args.out}/{self.args.rev}-results.json", "w") as f:
            json.dump(self.report, f, indent=1)
        with open(f"{self.args.out}/{self.args.rev}-summary.md", "w") as f:
            f.write(summary(self.report))

    # -- Setup ----------------------------------------------------------

    def setup(self):
        self.device = str(uuid.uuid4())
        self.admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body, _ = http("POST", API["a"] + "/api/v2/auth/setup", {
            **self.admin, "email": "admin@example.test", "create_default_profile": True, "default_profile_name": "viewer",
        }, {"X-Silo-Device-Id": self.device})
        if not 200 <= status < 300:
            sys.exit(f"setup: {status} {body}")
        self.token = body["access_token"]
        got = self.call("GET", "/api/v2/profiles")
        self.profiles["viewer"] = (got.get("items") or got.get("profiles"))[0]["id"]
        self.schedule(0)
        self.call("POST", "/api/v2/libraries", {"name": "Movies", "type": "movies", "paths": [f"{TMP}/media"], "realtime_monitoring": False, "trailer_kinds": []})
        self.call("POST", "/api/v2/admin/tasks/scan_libraries/run", ok=(200, 201, 202, 204, 409))
        wait("library scan", lambda: len(rows("SELECT 1 FROM media_files WHERE coalesce(content_id,'')<>'' AND duration>0")) >= FILMS, 600, 3)
        time.sleep(5)
        # No metadata provider is installed, so give each film the IMDb ID its file name carries.
        rows("""UPDATE media_items m SET imdb_id=substring(f.file_path from 'imdb-(tt[0-9]+)') FROM media_files f WHERE f.content_id=m.content_id""")
        self.films = [r[0] for r in rows("SELECT DISTINCT m.content_id FROM media_items m JOIN media_files f ON f.content_id=m.content_id WHERE m.imdb_id LIKE 'tt9%' ORDER BY 1")]
        log(f"{len(self.films)} films")
        rows("UPDATE users SET max_profiles=30")
        for name, count in (("viewer", FILMS), ("evening", FILMS), ("split", 100), ("killed", FILMS), *((f"holder{i}", 5) for i in range(1, 5)),
                            ("export-off", 5), ("disconnected", 5), ("switched", 5), ("unchanged", 5)):
            if name not in self.profiles:
                self.profiles[name] = self.call("POST", "/api/v2/profiles", {"name": name})["id"]
            for i in range(0, count, 100):
                self.call("PATCH", "/api/v2/watched", {"watched": self.films[i:min(i + 100, count)]}, profile=name)
        log(f"watched plays per profile: {rows('SELECT p.name, count(*) FROM user_watch_history h JOIN user_profiles p ON p.id=h.profile_id AND p.user_id=h.user_id WHERE h.completed GROUP BY 1 ORDER BY 1')}")
        named = rows("SELECT count(*) FROM user_watch_history WHERE completed AND watch_identity::text LIKE '%tt9%'")[0][0]
        log(f"plays that carry an IMDb ID: {named}")
        if named == "0":
            sys.exit(f"no play carries an IMDb ID: {rows('SELECT watch_identity FROM user_watch_history LIMIT 3')}")
        self.plugins()

    def plugins(self):
        repo = next(r["id"] for r in self.call("GET", "/api/v2/admin/plugins/repositories")["items"] if r["source_kind"] == "silo")
        self.report["plugins"], ids = {}, {}
        for name, version in (("simkl", "0.5.3"), ("mdblist", "0.4.1")):
            out = self.call("POST", "/api/v2/admin/plugins/installations", {"repository_id": repo, "plugin_id": f"silo.watchprovider.{name}", "version": version})
            ids[name] = out["id"]
            if not out["enabled"]:
                self.call("PUT", f"/api/v2/admin/plugins/installations/{out['id']}", {"enabled": True})
            self.report["plugins"][name] = out["version"]
        self.call("PUT", f"/api/v2/admin/plugins/installations/{ids['simkl']}/config", {"key": "app", "value": {"client_id": "sim-client"}})

        def keys():
            found = {p["display_name"].lower(): p["key"] for p in self.call("GET", "/api/v2/watch-providers")["items"]}
            return found if {"simkl", "mdblist"} <= set(found) else None
        self.keys = wait("providers", keys, 120, 2)
        log(f"providers: {self.keys}")

    # -- Steps ----------------------------------------------------------

    def one_server(self):
        delay(0.2, 0.5)
        since = utc()
        self.connect("mdblist", "viewer", export_watched_enabled=True)
        self.connect("simkl", "viewer", export_watched_enabled=True)
        self.schedule(INTERVAL)
        wait("two scheduled runs", lambda: self.rounds(since) >= 2, 4 * INTERVAL, 2)
        self.step("1-one-server", "Only server A runs. Two scheduled syncs", since, ("viewer",))
        self.disconnect("mdblist", "viewer")
        self.disconnect("simkl", "viewer")

    def three_servers(self):
        delay(1, 3)
        self.connect("mdblist", "evening", export_watched_enabled=True)
        self.connect("simkl", "evening", export_watched_enabled=True)
        server("stop", "a")
        time.sleep(INTERVAL + 5)  # long enough that each server's first sync is due at once
        since = utc()
        self.start("a", "b", "c")
        wait("the first scheduled run on each server", lambda: self.rounds(since) >= 3, 5 * INTERVAL, 1)
        self.capture("after-first-syncs", "evening")
        wait("three scheduled runs on each server", lambda: self.rounds(since) >= 9, 10 * INTERVAL, 2)
        self.step("2-three-servers", "Servers A, B and C were started together. Three scheduled syncs on each", since, ("evening",))

    def import_unchanged(self):
        self.disconnect("simkl", "evening")
        self.settings("mdblist", "evening", export_watched_enabled=False, import_watched_enabled=True)
        time.sleep(15)  # a run that started before the change ends first
        since, base = utc(), utc()
        wait("a scheduled run on each server", lambda: len({c["server"] for c in stub()["calls"] if c["at"] >= base and c["kind"] == "history read"}) == 3, 4 * INTERVAL, 2)
        time.sleep(10)
        self.step("3-import", "The same three servers, with watched import on and watched export off", since, ("evening",))
        self.disconnect("mdblist", "evening")
        self.schedule(0)
        server("stop", "a", "b", "c")

    def two_connections(self):
        """Server A's MDBList export is slow. Server B starts the same task and has a Simkl connection to serve as well."""
        self.start("a", "b")
        delay(0.2, 0.5, split_mdblist=[12, 12])
        self.connect("mdblist", "split", account="split_mdblist", export_watched_enabled=True)
        self.connect("simkl", "split", account="split_simkl", export_watched_enabled=True)
        since = utc()
        self.run_now("a")
        wait("A's MDBList export", lambda: any(c["account"] == "split_mdblist" and c["at"] >= since for c in stub()["calls"]), 30)
        time.sleep(2)
        self.run_now("b")
        wait("both runs", lambda: self.rounds(since) >= 2, 300, 1)
        self.step("4-two-connections", "MDBList answers slowly. Run now on server A, and two seconds later on server B", since, ("split_mdblist", "split_simkl"))
        self.disconnect("mdblist", "split")
        self.disconnect("simkl", "split")

    def changed_while_waiting(self):
        """Four slow exports use every lock session on server A, so later ones wait for a session."""
        server("stop", "b")
        holders = [f"holder{i}" for i in range(1, 5)]
        changes = {"export-off": "watched export turned off", "disconnected": "connection removed",
                   "switched": "connected to another account, switched_new", "unchanged": "nothing"}
        delay(0.2, 0.5, **{h: [10, 10] for h in holders})
        for name in (*holders, *changes):
            self.connect("mdblist", name, export_watched_enabled=True)
        since = utc()
        for name in holders:
            self.sync_now("mdblist", name)
        wait("four exports in progress", lambda: len({c["account"] for c in stub()["calls"] if c["at"] >= since and c["account"] in holders}) == 4, 30, 0.2)
        locks = export_locks()
        for name in changes:
            self.sync_now("mdblist", name)
        time.sleep(4)
        changed = utc()
        self.settings("mdblist", "export-off", export_watched_enabled=False)
        self.disconnect("mdblist", "disconnected")
        self.connect("mdblist", "switched", account="switched_new")
        done = utc()
        wait("every run to end", lambda: not any(r["status"] in ("queued", "running") for r in self.runs(since)), 180, 1)
        time.sleep(3)
        accounts = (*holders, *changes, "switched_new")
        self.step("5-changed-while-waiting", "Four slow exports run on server A. Four more syncs start, and three of those connections change", since, accounts,
                  {"changes": changes, "changes_started": changed, "changes_done": done, "export_locks_held": locks})
        delay(0.2, 0.5)
        since = utc()
        self.run_now("a")
        wait("the next run", lambda: self.rounds(since) >= 1, 120, 1)
        self.step("6-next-sync", "The next scheduled sync on server A", since, accounts)
        for name in (*holders, "export-off", "switched", "unchanged"):
            self.disconnect("mdblist", name)

    def killed(self):
        self.start("b")
        delay(0.2, 0.5, killed=[8, 0.5])
        self.connect("simkl", "killed", export_watched_enabled=True)
        since = utc()
        self.run_now("a")
        wait("A's export", lambda: any(c["account"] == "killed" and c["kind"] == "history read" for c in stub()["calls"]), 60, 0.1)
        time.sleep(1)
        before = export_locks()
        server("kill", "a")
        killed = utc()
        subprocess.run(["pkill", "-9", "-f", f"{TMP}/server-a/plugins"], check=False)
        time.sleep(1)
        after = export_locks()
        self.schedule(INTERVAL, node="b")
        delay(0.2, 0.5)
        wait("a scheduled run on B", lambda: self.rounds(killed) >= 1, 3 * INTERVAL, 1)
        self.step("7-killed", "Server A was killed during its export, before it had sent a play. Server B's next scheduled sync followed", since, ("killed",),
                  {"killed_at": killed, "export_locks_before_kill": before, "export_locks_one_second_after": after})

    def run(self):
        self.start("a")
        self.setup()
        self.one_server()
        self.three_servers()
        self.import_unchanged()
        self.two_connections()
        self.changed_while_waiting()
        self.killed()


def describe(c):
    took = "no answer: the caller was gone" if c["delivered"] is False else "answered " + str(c["delivered"])[11:]
    plays = f" {c['plays']} plays" if c["plays"] else ""
    return f"{c['at'][11:]} server {c['server']} {c['service']:<7} {c['account']:<13} {c['kind']}{plays} ({took})"


def summary(report):
    md = [f"### {report['rev']} ({report['sha']})", "", f"Plugins: {report.get('plugins')}", ""]
    for s in report["steps"]:
        md += [f"**{s['step']}**: {s['note']}", "", "| Account | Different plays | Sends | Plays sent more than once | Most sends of one play |", "|---|---|---|---|---|"]
        md += ["| " + " | ".join(str(v) for v in (k, *r.values())) + " |" for k, r in sorted(s["received"].items())]
        md += ["", "Calls:", "", "```"] + ([describe(c) for c in s["calls"]] or ["none"]) + ["```", "", "Sync runs:", "", "```"]
        for r in s["runs"]:
            text = f"{r['started']} to {r['completed'] or 'not finished'} {r['profile']} {r['provider']} {r['trigger']} {r['status']}, found {r['outbound_found']}, sent {r['outbound_sent']}, import found {r['inbound_watched_found']}"
            md.append(text + (f", warning: {r['warning']}" if r["warning"] else "") + (f", error: {r['error']}" if r["error"] else ""))
        md += ["```", ""]
        md += [f"- {k}: {s[k]}" for k in ("changes", "changes_started", "changes_done", "export_locks_held", "killed_at", "export_locks_before_kill", "export_locks_one_second_after") if k in s]
        md.append("")
    return "\n".join(md) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rev", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--out", required=True)
    sim = Sim(ap.parse_args())
    try:
        sim.run()
    finally:
        sim.save()


if __name__ == "__main__":
    main()
