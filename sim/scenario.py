#!/usr/bin/env python3
"""Drives the "path added while a full scan runs" simulation (stdlib only).

One movie library, two folders on a FUSE share: Archive (60 movies) and New
Arrivals (2 movies). Archive's movie folders list slowly on request, so a full
scan of it is still running while the library's paths are edited. Every step
goes through the server's API; the database is read only to compare rows.

  added     The library has only Archive. During a full scan, add New Arrivals
            and scan its two movie folders, then save an intro marker and upload
            a subtitle for each movie. Compare the rows when the full scan ends
            and again after the scan the path edit queued.
  restored  Both folders are in the library. Take New Arrivals out, then put it
            back while the scan that edit queued is running.
  removed   Take New Arrivals out and leave it out. Its rows must be cleaned up.
"""

import argparse
import hashlib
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
ARCHIVE = f"{MOUNT}/Archive"
ARRIVALS = f"{MOUNT}/New Arrivals"
MOVIES = ["Harbor Lanterns (2021)", "Granite Orchard (2019)"]
SRT = "1\n00:00:02,000 --> 00:00:05,000\nThe harbor lights are on tonight.\n\n2\n00:00:07,000 --> 00:00:10,000\nThen we should leave before the morning.\n"


def http(method, url, body=None, headers=None, timeout=120, raw=None):
    hdrs = {"Accept": "application/json", "User-Agent": "sim-scan-added-path"}
    hdrs.update(headers or {})
    data = raw
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        out, status = e.read(), e.code
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
        return 0, str(e)
    try:
        return status, json.loads(out) if out else None
    except ValueError:
        return status, out.decode("utf-8", "replace")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


class Sim:
    def __init__(self, args):
        self.args = args
        self.api = args.api.rstrip("/")
        self.results = {"rev": args.rev, "commit": args.sha, "cases": {}}
        self.token = self.profile = self.library = None
        os.makedirs(args.out, exist_ok=True)

    # Server access ----------------------------------------------------------

    def alive(self):
        try:
            os.kill(int(open(self.args.pid_file).read().strip()), 0)
            return True
        except (OSError, ValueError):
            return False

    def db(self, sql):
        out = subprocess.run(["psql", self.args.dsn, "-X", "-tAc", f"SELECT coalesce(json_agg(q), '[]') FROM ({sql}) q"],
                             check=True, capture_output=True, text=True)
        return json.loads(out.stdout)

    def call(self, method, path, body=None, ok=(200, 201, 202, 204), **kw):
        for attempt in range(2):
            headers = {"Authorization": "Bearer " + self.token, **kw.get("headers", {})}
            if self.profile:
                headers["X-Profile-Id"] = self.profile
            status, resp = http(method, self.api + path, body, headers=headers, raw=kw.get("raw"))
            if status == 401 and attempt == 0:
                self.login()
                continue
            break
        if ok and status not in ok:
            sys.exit(f"{method} {path} failed: {status} {resp}")
        return resp if ok else (status, resp)

    def login(self):
        status, body = http("POST", self.api + "/api/v2/auth/login", self.admin,
                            headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"})
        if status != 200:
            sys.exit(f"login failed: {status} {body}")
        self.token = body["access_token"]

    def share(self, ms):
        for name, value in (("slow_under", "Archive"), ("ms_per_dir", str(ms))):
            with open(os.path.join(self.args.control, name), "w") as f:
                f.write(value)

    def set_paths(self, paths):
        self.call("PATCH", f"/api/v2/libraries/{self.library}", {"paths": paths})
        log(f"library paths set to {paths}")

    # Scan runs --------------------------------------------------------------

    def runs(self, after=""):
        return self.db(f"""SELECT id, mode, path, trigger, status, followup_trigger,
            to_char(requested_at AT TIME ZONE 'UTC', 'HH24:MI:SS.MS') AS requested,
            to_char(started_at AT TIME ZONE 'UTC', 'HH24:MI:SS.MS') AS started,
            to_char(completed_at AT TIME ZONE 'UTC', 'HH24:MI:SS.MS') AS completed,
            result_payload->'files_deleted' AS files_deleted, result_payload->'new' AS new,
            result_payload->'memberships_removed' AS memberships_removed, result_payload->'items_deleted' AS items_deleted, error_message
            FROM scan_runs WHERE media_folder_id = {self.library} AND id > '{after}' ORDER BY id""")

    def wait(self, what, cond, timeout=600, every=0.5):
        deadline = time.monotonic() + timeout
        while True:
            value = cond()
            if value:
                return value
            if not self.alive():
                sys.exit(f"server exited while waiting for {what}")
            if time.monotonic() > deadline:
                sys.exit(f"timed out waiting for {what}: {json.dumps(self.runs()[-4:])}")
            time.sleep(every)

    def wait_idle(self):
        self.wait("scans to finish", lambda: not [r for r in self.runs() if r["status"] in ("accepted", "running")])

    def last_run_id(self):
        runs = self.runs()
        return runs[-1]["id"] if runs else ""

    def running_full_scan(self, after):
        found = [r for r in self.runs(after) if r["mode"] == "library" and r["status"] == "running"]
        return found[0] if found else None

    def finished(self, run_id):
        run = [r for r in self.runs() if r["id"] == run_id][0]
        return run if run["status"] in ("completed", "failed", "cancelled") else None

    def require_running(self, run_id, when):
        if self.finished(run_id):
            sys.exit(f"invalid run: the full scan had already finished {when}; the share is not slow enough")

    # What the comparison looks at -------------------------------------------

    def files(self, root):
        return self.db(f"""SELECT id, file_path, content_id, to_char(created_at AT TIME ZONE 'UTC', 'HH24:MI:SS') AS created
            FROM media_files WHERE media_folder_id = {self.library}
            AND starts_with(file_path, '{root}/') ORDER BY file_path""")

    def snapshot(self, label):
        rows = self.files(ARRIVALS)
        out = {"label": label, "new_arrivals": [], "archive_file_ids_sha256": hashlib.sha256(
            json.dumps([r["id"] for r in self.files(ARCHIVE)]).encode()).hexdigest()[:16],
            "archive_files": len(self.files(ARCHIVE))}
        for row in rows:
            _, markers = self.call("GET", f"/api/v2/markers/files/{row['id']}", ok=None)
            _, subs = self.call("GET", f"/api/v2/subtitles/{row['id']}", ok=None)
            intro = (markers or {}).get("intro", {}) if isinstance(markers, dict) else {}
            subs = (subs or {}).get("subtitles", []) if isinstance(subs, dict) else []
            out["new_arrivals"].append({
                "file_id": row["id"], "file": os.path.basename(row["file_path"]), "content_id": row["content_id"],
                "intro_marker": f"{intro.get('start_seconds')}-{intro.get('end_seconds')} s ({intro.get('source')})" if intro.get("end_seconds") else None,
                "uploaded_subtitles": [f"{s['language']} {s['provider']}" for s in subs],
            })
        listing = self.call("GET", f"/api/v2/catalog?library_id={self.library}&limit=100")
        titles = [i.get("title") for i in listing["items"]]
        out["library_listing"] = {"titles": len(titles), "new_arrivals": [t for t in titles if any(m.startswith(t) for m in MOVIES)]}
        items = {}
        for name, cid in self.results.get("content_ids", {}).items():
            status, _ = self.call("GET", f"/api/v2/catalog/items/{cid}", ok=None)
            items[name] = status
        out["item_page_status"] = items
        fav = self.db("SELECT count(*) AS n FROM user_favorites") if self.has_table("user_favorites") else None
        out["stored_rows"] = {
            "downloaded_subtitles": self.db("SELECT count(*) AS n FROM downloaded_subtitles")[0]["n"],
            "marker_edit_audit": self.db("SELECT count(*) AS n FROM marker_edit_audit")[0]["n"],
            "favorites": fav[0]["n"] if fav else None,
        }
        log(f"{label}: {json.dumps(out)}")
        return out

    def has_table(self, name):
        return bool(self.db(f"SELECT 1 AS x WHERE to_regclass('public.{name}') IS NOT NULL"))

    def disk(self):
        """Every file on the backing disk with its size and modification time."""
        out = []
        for base, _, names in os.walk(self.args.backing):
            for name in names:
                p = os.path.join(base, name)
                st = os.stat(p)
                out.append((os.path.relpath(p, self.args.backing), st.st_size, st.st_mtime_ns))
        out.sort()
        return {"files": len(out), "sha256": hashlib.sha256(json.dumps(out).encode()).hexdigest()[:16]}

    def shot(self, name, path):
        """Asks capture.mjs, already signed in, for a desktop and a phone screenshot."""
        done = os.path.join(self.args.shots, name + ".done")
        with open(os.path.join(self.args.shots, name + ".tmp"), "w") as f:
            json.dump({"name": f"{self.args.rev}-{name}", "path": path}, f)
        os.rename(os.path.join(self.args.shots, name + ".tmp"), os.path.join(self.args.shots, name + ".json"))
        deadline = time.monotonic() + 60
        while not os.path.exists(done):
            if time.monotonic() > deadline:
                log(f"screenshot {name} timed out")
                return
            time.sleep(0.2)
        log(f"screenshot {name}: {open(done).read()}")

    # User data --------------------------------------------------------------

    def add_user_data(self):
        """An intro marker, an uploaded subtitle and a favorite for each New Arrivals movie."""
        for row in self.files(ARRIVALS):
            self.call("PUT", f"/api/v2/markers/files/{row['id']}", {"intro": {"start_seconds": 5, "end_seconds": 20}})
            boundary = uuid.uuid4().hex
            parts = b""
            for name, value in (("media_file_id", str(row["id"])), ("language", "en"), ("language_override", "true"), ("release_name", "Uploaded by the admin")):
                parts += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            parts += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="upload.en.srt"\r\n'
                      f"Content-Type: application/octet-stream\r\n\r\n{SRT}\r\n--{boundary}--\r\n").encode()
            self.call("POST", "/api/v2/subtitles/upload", raw=parts,
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
            self.call("PUT", f"/api/v2/favorites/{row['content_id']}")

    # Cases ------------------------------------------------------------------

    def setup(self):
        deadline = time.monotonic() + 300
        while http("GET", self.api + "/api/v1/health")[0] != 200:
            if not self.alive() or time.monotonic() > deadline:
                sys.exit("server did not become healthy; see silo.log")
            time.sleep(1)
        self.admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body = http("POST", self.api + "/api/v2/auth/setup", {
            **self.admin, "email": "admin@example.test", "create_default_profile": True, "default_profile_name": "admin",
        }, headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"})
        if not 200 <= status < 300:
            sys.exit(f"setup failed: {status} {body}")
        self.token = body["access_token"]
        self.profile = str(self.call("GET", "/api/v2/profiles")["items"][0]["id"])
        self.share(0)
        lib = self.call("POST", "/api/v2/libraries", {
            "name": "Movies", "type": "movies", "paths": [ARCHIVE], "realtime_monitoring": False, "trailer_kinds": [],
        })
        self.library = int(lib["id"])
        log(f"providers: {json.dumps(self.call('GET', f'/api/v2/libraries/{self.library}/providers', ok=None))}")
        time.sleep(3)
        if not self.runs():
            self.call("POST", "/api/v2/scan", {"library_id": str(self.library)})
        self.wait_idle()
        self.wait("Archive movies to match", lambda: len([r for r in self.files(ARCHIVE) if r["content_id"]]) == 60, timeout=180, every=2)
        with open(os.path.join(self.args.shots, "login.json"), "w") as f:
            json.dump({"base": self.api, "admin": self.admin, "library": self.library, "out": self.args.out}, f)
        self.wait("the browser to sign in", lambda: os.path.exists(os.path.join(self.args.shots, "ready")), timeout=180)

    def finish_case(self, name, scan, before, shots):
        self.require_running(scan["id"], "before the comparison")
        done = self.wait("the running full scan to end", lambda: self.finished(scan["id"]), every=0.1)
        ended = self.snapshot("full scan ended")
        follow = [r for r in self.runs(scan["id"]) if r["mode"] == "library"]
        in_window = bool(follow) and follow[-1]["status"] in ("accepted", "running")
        if shots:
            self.shot(f"{name}-scan-ended-library", f"/library/{self.library}?tab=library")
            self.shot(f"{name}-scan-ended-item", f"/item/{self.results['content_ids'][MOVIES[0]]}")
        shots_in_window = bool([r for r in self.runs(scan["id"]) if r["mode"] == "library" and r["status"] in ("accepted", "running")])
        self.wait_idle()
        time.sleep(5)
        after = self.snapshot("queued scan ended")
        if shots:
            self.shot(f"{name}-queued-scan-ended-item", f"/item/{self.results['content_ids'][MOVIES[0]]}")
            self.shot(f"{name}-queued-scan-ended-subtitles", "/admin/subtitles")
        self.results["cases"][name] = {
            "before_scan_ended": before, "scan_ended": ended, "queued_scan_ended": after, "scan": done,
            "queued_scan_was_pending_at_comparison": in_window, "queued_scan_still_running_after_screenshots": shots_in_window,
            "runs": self.runs(self.case_start),
        }

    def added(self):
        self.case_start = self.last_run_id()
        self.share(self.args.ms)
        self.call("POST", "/api/v2/scan", {"library_id": str(self.library)})
        scan = self.wait("the full scan to start", lambda: self.running_full_scan(self.case_start))
        time.sleep(3)
        self.set_paths([ARCHIVE, ARRIVALS])
        for movie in MOVIES:
            self.call("POST", "/api/v2/scan", {"library_id": str(self.library), "path": f"{ARRIVALS}/{movie}"})
        self.wait("the New Arrivals movies to be scanned and matched", lambda: len([r for r in self.files(ARRIVALS) if r["content_id"]]) == 2, timeout=120)
        self.results["content_ids"] = {m: r["content_id"] for m in MOVIES for r in self.files(ARRIVALS) if m in r["file_path"]}
        self.add_user_data()
        before = self.snapshot("added, full scan still running")
        self.shot("added-scan-running-library", f"/library/{self.library}?tab=library")
        self.shot("added-scan-running-item", f"/item/{self.results['content_ids'][MOVIES[0]]}")
        self.finish_case("added", scan, before, True)

    def restored(self):
        self.share(0)
        self.results["content_ids"] = {m: r["content_id"] for m in MOVIES for r in self.files(ARRIVALS) if m in r["file_path"]}
        self.add_user_data()
        self.case_start = self.last_run_id()
        self.share(self.args.ms)
        self.set_paths([ARCHIVE])
        scan = self.wait("the queued full scan to start", lambda: self.running_full_scan(self.case_start))
        time.sleep(3)
        before = self.snapshot("removed, full scan running")
        self.set_paths([ARCHIVE, ARRIVALS])
        self.finish_case("restored", scan, before, False)

    def removed(self):
        self.share(0)
        self.case_start = self.last_run_id()
        before = self.snapshot("both folders in the library")
        self.set_paths([ARCHIVE])
        self.wait("the queued scan", lambda: self.runs(self.case_start))
        self.wait_idle()
        time.sleep(3)
        self.results["cases"]["removed"] = {"before": before, "after": self.snapshot("removed and scanned"), "runs": self.runs(self.case_start)}

    def run(self):
        self.setup()
        self.results["disk_before"] = self.disk()
        try:
            self.added()
            self.restored()
            self.removed()
        finally:
            self.results["disk_after"] = self.disk()
            with open(os.path.join(self.args.shots, "quit"), "w"):
                pass
            with open(os.path.join(self.args.out, f"{self.args.rev}-results.json"), "w") as f:
                json.dump(self.results, f, indent=2)
            with open(os.path.join(self.args.out, f"{self.args.rev}-summary.md"), "w") as f:
                f.write(self.markdown())

    def markdown(self):
        md = [f"### {self.args.rev} ({self.args.sha})", ""]

        def table(snaps):
            md.extend(["| When | New Arrivals file rows | Intro markers | Uploaded subtitles | Listed in the library | Archive rows |", "|---|---|---|---|---|---|"])
            for s in snaps:
                rows = s["new_arrivals"]
                md.append(f"| {s['label']} | {', '.join('#' + str(r['file_id']) for r in rows) or 'none'} | {len([r for r in rows if r['intro_marker']])} | "
                          f"{sum(len(r['uploaded_subtitles']) for r in rows)} | {', '.join(s['library_listing']['new_arrivals']) or 'none'} | {s['archive_files']} |")
            md.append("")

        for name, case in self.results["cases"].items():
            md += [f"**{name}**", ""]
            table([case[k] for k in ("before_scan_ended", "scan_ended", "queued_scan_ended", "before", "after") if k in case])
            md += ["| Scan | Trigger | Started | Ended | Files deleted | New |", "|---|---|---|---|---|---|"]
            for r in case["runs"]:
                md.append(f"| {r['mode']} {os.path.basename(r['path'])} {r['status']} | {r['trigger']} | {r['started']} | {r['completed']} | {r['files_deleted']} | {r['new']} |")
            md.append("")
        md += [f"Files on disk before: {self.results.get('disk_before')}, after: {self.results.get('disk_after')}", ""]
        return "\n".join(md)


def main():
    ap = argparse.ArgumentParser()
    for name in ("api", "pid-file", "dsn", "control", "shots", "backing", "out", "rev", "sha"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--ms", type=int, default=6000)
    Sim(ap.parse_args()).run()


if __name__ == "__main__":
    main()
