#!/usr/bin/env python3
"""Drives the slow-share simulation for Silo-Server/silo-server#6341 (stdlib only).

Phases, each run as its own command so the web capture can run in between:

  setup  Create the administrator and two movie libraries on the slowfs mount
         (Movies: 400 folders, Christmas Movies: 20), with the share fast, and
         wait for their first scans.
  slow   Make the share list folders slowly (ms per entry, so Movies takes
         about 10 s and Christmas Movies about 0.5 s; stat stays fast), time a
         stat and a full listing like the reporter did, run Scan All Libraries,
         and record each library's warning, live and missing file counts, and
         a Check Mount of Movies.
  hung   Make stat of the Movies root block entirely, as a mount that stopped
         answering would, then Check Mount and scan Movies. The root must still
         be reported unreachable within the stat bound and its files left
         untouched.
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

MOUNT = "/mnt/media"
LIBRARIES = [("Movies", "MOVIES"), ("Christmas Movies", "CHRISTMAS")]


def http(method, url, body=None, headers=None, timeout=120):
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "sim-6341"}
    hdrs.update(headers or {})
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


def psql(dsn, sql):
    out = subprocess.run(["psql", dsn, "-tAc", sql], check=True, capture_output=True, text=True)
    return out.stdout.strip()


def alive(pid_file):
    try:
        os.kill(int(open(pid_file).read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def set_control(control, name, value):
    with open(os.path.join(control, name), "w") as f:
        f.write(value)


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


class Sim:
    def __init__(self, args):
        self.args = args
        self.api = args.api.rstrip("/")
        self.state = {}
        if os.path.exists(args.state):
            with open(args.state) as f:
                self.state = json.load(f)

    def save(self):
        with open(self.args.state, "w") as f:
            json.dump(self.state, f, indent=2)

    @property
    def bearer(self):
        return {"Authorization": "Bearer " + self.state["token"]}

    def login(self):
        status, body = http("POST", self.api + "/api/v2/auth/login", self.state["admin"],
                            headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim-6341"})
        if status != 200 or "access_token" not in body:
            sys.exit(f"login failed: {status} {body}")
        self.state["token"] = body["access_token"]
        self.save()

    def call(self, method, path, body=None, ok=(200, 201, 202, 204), **kw):
        headers = kw.pop("headers", {})
        status, resp = http(method, self.api + path, body, headers={**self.bearer, **headers}, **kw)
        if status == 401:
            self.login()
            status, resp = http(method, self.api + path, body, headers={**self.bearer, **headers}, **kw)
        if status not in ok:
            sys.exit(f"{method} {path} failed: {status} {resp}")
        return resp

    def libraries(self):
        body = self.call("GET", "/api/v2/libraries")
        items = body.get("items", body) if isinstance(body, dict) else body
        return {lib["name"]: lib for lib in items}

    def folder_ids(self):
        return {name: int(lib["id"]) for name, lib in self.libraries().items()}

    def wait_idle(self, since, folders, timeout=900):
        """Waits until every folder has a scan run finished after since and none is active."""
        ids = ",".join(str(i) for i in folders)
        deadline = time.monotonic() + timeout
        while True:
            active = int(psql(self.args.dsn, f"SELECT count(*) FROM scan_runs WHERE media_folder_id IN ({ids}) AND status IN ('accepted','running')"))
            done = int(psql(self.args.dsn, f"SELECT count(DISTINCT media_folder_id) FROM scan_runs WHERE media_folder_id IN ({ids}) AND status IN ('completed','failed','cancelled') AND completed_at >= to_timestamp({since})"))
            if active == 0 and done == len(folders):
                return
            if not alive(self.args.pid_file):
                sys.exit("server exited; see silo.log")
            if time.monotonic() > deadline:
                sys.exit(f"timed out waiting for scans: active={active} done={done}/{len(folders)}")
            time.sleep(2)

    def counts(self, folder_id):
        row = psql(self.args.dsn, f"SELECT count(*) FILTER (WHERE missing_since IS NULL), count(*) FILTER (WHERE missing_since IS NOT NULL) FROM media_files WHERE media_folder_id = {folder_id}")
        live, missing = (int(x) for x in row.split("|"))
        return {"live_files": live, "missing_files": missing}

    def runs(self, since, folder_id):
        rows = psql(self.args.dsn, f"SELECT status, round(extract(epoch FROM completed_at - started_at)::numeric, 1), result_payload::text FROM scan_runs WHERE media_folder_id = {folder_id} AND completed_at >= to_timestamp({since}) ORDER BY completed_at")
        out = []
        for line in rows.splitlines():
            status, secs, payload = line.split("|", 2)
            try:
                payload = json.loads(payload)
            except ValueError:
                pass
            unreachable = None
            if isinstance(payload, dict):
                unreachable = payload.get("unreachable_roots", payload.get("UnreachableRoots"))
            out.append({"status": status, "seconds": float(secs or 0), "unreachable_roots": unreachable})
        return out

    def snapshot(self, since):
        libs = self.libraries()
        snap = {}
        for name, _ in LIBRARIES:
            lib = libs[name]
            fid = int(lib["id"])
            snap[name] = {
                "scan_warning_code": lib.get("scan_warning_code"),
                "scan_warning_message": lib.get("scan_warning_message"),
                **self.counts(fid),
                "scan_runs": self.runs(since, fid),
            }
        return snap

    def check_mount(self, name):
        fid = self.folder_ids()[name]
        start = time.monotonic()
        body = self.call("POST", f"/api/v2/libraries/{fid}/check-mount")
        elapsed = round(time.monotonic() - start, 1)
        return {
            "seconds": elapsed,
            "healthy": body.get("healthy"),
            "summary": body.get("summary"),
            "roots": [{k: r.get(k) for k in ("path", "reachable", "error_code", "error_message")} for r in body.get("roots", [])],
        }

    def log_lines(self, offset, needles):
        with open(self.args.silo_log, errors="replace") as f:
            f.seek(offset)
            return [line.rstrip() for line in f if any(n in line for n in needles)]

    def log_offset(self):
        return os.path.getsize(self.args.silo_log)

    # Phases -----------------------------------------------------------------

    def setup(self):
        deadline = time.monotonic() + 300
        while http("GET", self.api + "/api/v1/health")[0] != 200:
            if not alive(self.args.pid_file):
                sys.exit("server exited before it was healthy; see silo.log")
            if time.monotonic() > deadline:
                sys.exit("timed out waiting for health")
            time.sleep(1)
        admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body = http("POST", self.api + "/api/v2/auth/setup", {
            "username": admin["username"],
            "email": "admin@example.test",
            "password": admin["password"],
            "create_default_profile": True,
            "default_profile_name": admin["username"],
        }, headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim-6341"})
        if not 200 <= status < 300 or "access_token" not in body:
            sys.exit(f"setup failed: {status} {body}")
        self.state.update(admin=admin, token=body["access_token"], results={})
        self.save()

        set_control(self.args.control, "ms_per_entry", "0")
        since = time.time()
        for name, folder in LIBRARIES:
            self.call("POST", "/api/v2/libraries", {
                "name": name, "type": "movies", "paths": [f"{MOUNT}/{folder}"],
                "realtime_monitoring": False, "trailer_kinds": [],
            })
        ids = list(self.folder_ids().values())
        # Creating a library may or may not queue its first scan; make sure.
        time.sleep(3)
        if int(psql(self.args.dsn, "SELECT count(*) FROM scan_runs")) == 0:
            self.call("POST", "/api/v2/admin/tasks/scan_libraries/run")
        self.wait_idle(since, ids)
        snap = self.snapshot(since)
        log(f"setup: {json.dumps(snap)}")
        for name, _ in LIBRARIES:
            if snap[name]["live_files"] == 0:
                sys.exit(f"setup: {name} has no cataloged files; the scenario needs some")
        self.state["results"]["setup"] = snap
        self.save()

    def slow(self):
        set_control(self.args.control, "ms_per_entry", str(self.args.ms_per_entry))
        movies = f"{MOUNT}/MOVIES"
        t = time.monotonic()
        os.stat(movies)
        stat_s = round(time.monotonic() - t, 3)
        t = time.monotonic()
        entries = len(os.listdir(movies))
        list_s = round(time.monotonic() - t, 1)
        log(f"slow: stat {stat_s}s, listing {entries} entries {list_s}s")

        offset = self.log_offset()
        since = time.time()
        self.call("POST", "/api/v2/admin/tasks/scan_libraries/run")
        self.wait_idle(since, list(self.folder_ids().values()))
        snap = self.snapshot(since)
        mount = self.check_mount("Movies")
        lines = self.log_lines(offset, ["library root unreachable", "left files untouched", "dead root"])
        result = {
            "share": {"ms_per_entry": self.args.ms_per_entry, "stat_seconds": stat_s, "listing_seconds": list_s, "entries": entries},
            "after_scan_all": snap,
            "check_mount_movies": mount,
            "log": lines,
        }
        log(f"slow: {json.dumps(result, indent=1)}")
        self.state["results"]["slow"] = result
        self.save()

    def hung(self):
        set_control(self.args.control, "ms_per_entry", "0")
        set_control(self.args.control, "hang", "MOVIES")
        time.sleep(2)  # let the kernel's half-second attribute cache expire
        offset = self.log_offset()
        mount = self.check_mount("Movies")
        since = time.time()
        fid = self.folder_ids()["Movies"]
        self.call("POST", "/api/v2/scan", {"library_id": str(fid)})
        # The scan stays running while the share is hung (on every build), so
        # wait for the protection decision in the log instead of the scan's end.
        deadline = time.monotonic() + 120
        while not self.log_lines(offset, ["left files untouched"]):
            if time.monotonic() > deadline:
                sys.exit("hung: no protection decision within 120 s")
            time.sleep(1)
        protected_at = time.monotonic()
        # Does the scan then finish while the share is still hung?
        finished = None
        while time.monotonic() - protected_at < 90:
            status = psql(self.args.dsn, f"SELECT status FROM scan_runs WHERE media_folder_id = {fid} AND requested_at >= to_timestamp({since}) ORDER BY requested_at DESC LIMIT 1")
            if status in ("completed", "failed", "cancelled"):
                finished = {"status": status, "seconds_after_protection": round(time.monotonic() - protected_at, 1)}
                break
            time.sleep(1)
        snap = self.snapshot(since)["Movies"]
        snap["scan_finished_while_hung"] = finished
        lines = self.log_lines(offset, ["library root unreachable", "left files untouched"])
        if os.environ.get("SIM_DUMP_STUCK_SCAN"):
            # Leave the scan hung for a while, then have Go print every
            # goroutine's stack to the server log to see where it waits.
            time.sleep(30)
            pid = int(open(self.args.pid_file).read().strip())
            os.kill(pid, 3)  # SIGQUIT
            time.sleep(5)
        set_control(self.args.control, "hang", "")
        result = {"check_mount_movies": mount, "after_scan": snap, "log": lines}
        log(f"hung: {json.dumps(result, indent=1)}")
        self.state["results"]["hung"] = result
        self.save()

    def summary(self):
        r = self.state.get("results", {})
        md = [f"### {self.args.rev} ({self.args.sha})", ""]
        if "slow" in r:
            s = r["slow"]
            share = s["share"]
            md += [
                f"**Slow share** ({share['ms_per_entry']} ms per entry): stat of the Movies root took {share['stat_seconds']} s, listing its {share['entries']} entries took {share['listing_seconds']} s.",
                "",
                "After Scan All Libraries:",
                "",
                "| Library | Warning | Live files | Missing files | Unreachable roots in the scan |",
                "|---|---|---|---|---|",
            ]
            for name, lib in s["after_scan_all"].items():
                roots = sorted({root for run in lib["scan_runs"] for root in (run["unreachable_roots"] or [])})
                md.append(f"| {name} | {lib['scan_warning_code'] or 'none'} | {lib['live_files']} | {lib['missing_files']} | {', '.join(roots) or 'none'} |")
            m = s["check_mount_movies"]
            md += ["", f"Check Mount on Movies: healthy={m['healthy']} after {m['seconds']} s. {m['summary']}"]
            for root in m["roots"]:
                if not root["reachable"]:
                    md.append(f"- `{root['path']}`: `{root['error_code']}`: {root['error_message']}")
            md += ["", "```", *(s["log"] or ["(no unreachable-root log lines)"]), "```", ""]
        if "hung" in r:
            h = r["hung"]
            m = h["check_mount_movies"]
            a = h["after_scan"]
            md += [
                "**Hung share** (stat of the Movies root blocks):",
                "",
                f"Check Mount on Movies: healthy={m['healthy']} after {m['seconds']} s.",
            ]
            for root in m["roots"]:
                if not root["reachable"]:
                    md.append(f"- `{root['path']}`: `{root['error_code']}`: {root['error_message']}")
            md += [
                f"Scan of Movies: live files {a['live_files']}, missing files {a['missing_files']}. Finished while the share was still hung: {a.get('scan_finished_while_hung') or 'no, still running 90 s after protecting the root'}.",
                "", "```", *(h["log"] or ["(no unreachable-root log lines)"]), "```", "",
            ]
        os.makedirs(self.args.out, exist_ok=True)
        with open(os.path.join(self.args.out, "summary.md"), "w") as f:
            f.write("\n".join(md) + "\n")
        with open(os.path.join(self.args.out, f"{self.args.rev}-results.json"), "w") as f:
            json.dump(r, f, indent=2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["setup", "slow", "hung", "summary"])
    ap.add_argument("--api", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--pid-file", required=True)
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--control", required=True)
    ap.add_argument("--silo-log", required=True)
    ap.add_argument("--ms-per-entry", type=int, default=25)
    ap.add_argument("--out", default="out")
    ap.add_argument("--rev", default="")
    ap.add_argument("--sha", default="")
    args = ap.parse_args()
    getattr(Sim(args), args.phase)()


if __name__ == "__main__":
    main()
