#!/usr/bin/env python3
"""Drives a Silo server that keeps dying while it runs one background job.

Every scenario has its own database and its own server container, started with
`--restart unless-stopped`, and they run side by side:

  oom         A catalog import that needs more memory than the container has.
              Nothing is injected: the kernel kills the server, Docker restarts
              it, and the server claims the job again.
  ordinary    A smaller import whose server process is killed (SIGKILL) during
              its first two claims, then left alone.
  transition  A storage transition (local folder to local folder) whose server
              is killed during each of its first six claims.
  cleanup     An image cleanup killed the same way. The job row is inserted by
              hand; deleting a library with cached artwork queues the same row.
  clock       Two healthy servers whose database clock runs three minutes behind
              theirs. An import is held up by a table lock while its server
              keeps sending heartbeats, then the second server starts.
"""

import argparse
import gzip
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

KILLED_CLAIMS = 6      # transition and cleanup lose their server this often
BEFORE_CLAIMS = 8      # stop watching the unfixed build after this many claims
SMALL_ITEMS = 30000
LARGE_ITEMS = 400000


def run(*cmd, check=True, **kw):
    return subprocess.run(cmd, check=check, capture_output=True, text=True, **kw).stdout.strip()


def http(method, url, body=None, headers=None, timeout=60):
    hdrs = {"Accept": "application/json", "User-Agent": "sim", **(headers or {})}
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


def write_seed(path, items, overview_words):
    """A synthetic catalog seed: one movie library and made-up titles."""
    now = "2026-12-01T00:00:00Z"
    words = "a quiet harbour town waits for the last ferry while the lamps burn low ".split()
    with gzip.open(path, "wt", compresslevel=1) as f:
        f.write(json.dumps({"format_version": 2, "exported_at": now, "schema_version": 1}).join(['{"manifest":', ","]))
        f.write('"libraries":[' + json.dumps({"exported_id": 1, "paths": ["/mnt/media/movies"], "type": "movies", "name": "Sim Movies", "enabled": True}) + '],"items":[')
        for i in range(items):
            overview = f"Title {i}. " + " ".join(words[(i + n) % len(words)] for n in range(overview_words))
            f.write(("," if i else "") + json.dumps({
                "content_id": str(700000000000000 + i), "type": "movie", "title": f"Sim Movie {i}",
                "sort_title": f"sim movie {i}", "original_title": f"Sim Movie {i}", "year": 1950 + i % 70,
                "genres": ["Drama"], "overview": overview, "studios": [], "networks": [], "countries": [],
                "keywords": [], "locked_fields": [], "status": "matched", "created_at": now, "updated_at": now,
            }))
        f.write('],"people":[],"embeddings":[],"seasons":[],"episodes":[],"files":[],"library_links":[')
        for i in range(items):
            f.write(("," if i else "") + json.dumps({"content_id": str(700000000000000 + i), "media_folder_id": 1, "first_seen_at": now}))
        f.write("]}")


class Stack:
    """One database and the server containers that share it."""

    def __init__(self, sim, name, port, pg="pg", memory="3g"):
        self.sim, self.name, self.port, self.pg, self.memory = sim, name, port, pg, memory
        self.dsn = f"postgres://silo:silo@127.0.0.1:{sim.pg_ports[pg]}/{name}?sslmode=disable"
        self.key = secrets.token_urlsafe(48)
        self.data = os.path.join(sim.work, name)
        os.makedirs(self.data, exist_ok=True)
        self.lines = []
        self.t0 = None
        self.result = {}
        run("docker", "exec", pg, "createdb", "-U", "silo", name)
        run("docker", "run", "-d", "--name", f"redis-{name}", "--network", "sim", "redis:alpine")

    def log(self, msg):
        at = f"+{int(time.monotonic() - self.t0) // 60:02d}:{int(time.monotonic() - self.t0) % 60:02d}" if self.t0 else "setup "
        self.lines.append(f"{at}  {msg}")
        print(f"[{self.name}] {at}  {msg}", flush=True)

    def sql(self, query):
        return run("psql", self.dsn, "-tAc", query)

    def start_server(self, suffix="", port=None):
        name = f"silo-{self.name}{suffix}"
        run("docker", "run", "-d", "--name", name, "--hostname", name, "--network", "sim",
            "--restart", "unless-stopped", "--memory", self.memory, "--memory-swap", self.memory,
            "-p", f"127.0.0.1:{port or self.port}:8080",
            "-v", f"{self.sim.seeds}:/catalog-seeds:ro", "-v", f"{self.data}:/var/lib/silo",
            "-e", f"DATABASE_URL=postgres://silo:silo@{self.pg}:5432/{self.name}?sslmode=disable",
            "-e", f"REDIS_URL=redis://redis-{self.name}:6379", "-e", f"SECRET_KEY={self.key}",
            "-e", "MODE=integrated", "-e", "PORT=8080", "-e", "POSTGRES_TUNE=off", "-e", "SILO_SHUTDOWN_DELAY=0",
            "-e", "SILO_BACKUP_ENABLED=false", "-e", "SILO_SCANNER_REALTIME_MONITORING=false",
            "-e", "SILO_PLUGIN_CACHE_DIR=/var/lib/silo/plugins" + suffix, "silo-sim")
        self.wait_health(port, 420)
        return name

    def wait_health(self, port=None, timeout=300):
        deadline = time.monotonic() + timeout
        while http("GET", f"http://127.0.0.1:{port or self.port}/api/v1/health", timeout=3)[0] != 200:
            if time.monotonic() > deadline:
                raise RuntimeError(f"{self.name}: server not healthy")
            time.sleep(1)

    def setup(self):
        self.admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
        status, body = http("POST", f"http://127.0.0.1:{self.port}/api/v2/auth/setup", {
            **self.admin, "email": "admin@example.test", "create_default_profile": True, "default_profile_name": "admin",
        }, headers=self.device())
        if not 200 <= status < 300:
            raise RuntimeError(f"{self.name}: setup {status} {body}")
        self.token = body["access_token"]

    @staticmethod
    def device():
        return {"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"}

    def call(self, method, path, body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        status, resp = http(method, url, body, {"Authorization": "Bearer " + self.token})
        if status == 401:
            _, login = http("POST", f"http://127.0.0.1:{self.port}/api/v2/auth/login", self.admin, self.device())
            self.token = login["access_token"]
            status, resp = http(method, url, body, {"Authorization": "Bearer " + self.token})
        if not 200 <= status < 300:
            raise RuntimeError(f"{self.name}: {method} {path} {status} {resp}")
        return resp

    def queue_import(self, seed):
        job = self.call("POST", "/api/v2/admin/catalog/import-jobs", {
            "local_path": f"/catalog-seeds/{seed}", "conflict_mode": "skip_existing", "path_rewrites": []})
        return job["id"]

    def job(self, job_id):
        row = self.sql(f"SELECT json_build_object('status',status,'claims',claim_generation,'message',message,'error',error_message,'current',progress_current,'total',progress_total) FROM admin_jobs WHERE id='{job_id}'")
        return json.loads(row)

    def kill(self, container):
        pid = run("docker", "inspect", "-f", "{{.State.Pid}}", container)
        if pid != "0":
            run("sudo", "kill", "-9", pid, check=False)

    def watch(self, job_id, container, kill_claims=0, stop_claims=None, timeout=2700):
        """Logs every status and claim change until the job ends (or reaches
        stop_claims), killing the server during the first kill_claims claims."""
        seen, killed = None, 0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.job(job_id)
            state = (job["status"], job["claims"])
            if state != seen:
                self.log(f"job {job['status']}, claim {job['claims']}" + (f": {job['message']}" if job["message"] else "") + (f" / {job['error']}" if job["error"] else ""))
                seen = state
            if job["status"] == "running" and killed < job["claims"] <= kill_claims:
                self.kill(container)
                killed = job["claims"]
                self.log(f"killed the server during claim {killed}")
            if job["status"] in ("completed", "failed", "cancelled") or (stop_claims and job["claims"] >= stop_claims):
                return job
            time.sleep(0.2)
        raise RuntimeError(f"{self.name}: timed out, last state {seen}")

    def finish(self, containers):
        out = os.path.join(self.sim.out, self.name)
        os.makedirs(out, exist_ok=True)
        for c in containers:
            events = run("docker", "events", "--since", str(self.sim.started), "--until", str(int(time.time())),
                         "--filter", f"container={c}", "--filter", "event=oom", "--filter", "event=die", "--filter", "event=start",
                         "--format", "{{.Time}} {{.Action}} exit={{.Actor.Attributes.exitCode}}")
            with open(os.path.join(out, f"{c}-events.txt"), "w") as f:
                f.write(events.replace("exit=<no value>", "") + "\n")
            self.result.setdefault("container", {})[c] = {
                "restarts": int(run("docker", "inspect", "-f", "{{.RestartCount}}", c)),
                "oom_events": events.count(" oom "), "exits": events.count(" die ")}
            logs = subprocess.run(["docker", "logs", "--timestamps", c], capture_output=True, text=True)
            text = logs.stdout + logs.stderr
            with open(os.path.join(out, f"{c}.log"), "w") as f:
                f.write(text)
            with open(os.path.join(out, f"{c}-job-lines.txt"), "w") as f:
                f.write("\n".join(line for line in text.splitlines() if "admin jobs:" in line) + "\n")
        with open(os.path.join(out, "timeline.txt"), "w") as f:
            f.write("\n".join(self.lines) + "\n")


class Sim:
    def __init__(self, args):
        self.args = args
        self.work, self.out = args.work, args.out
        self.seeds = os.path.join(self.work, "seeds")
        os.makedirs(self.seeds, exist_ok=True)
        os.makedirs(self.out, exist_ok=True)
        self.pg_ports = {"pg": 5432, "pgskew": 5433}
        self.started = int(time.time())
        self.fixed = args.rev == "after"
        self.results = {}

    def infra(self):
        run("docker", "network", "create", "sim")
        common = ["--network", "sim", "--shm-size", "512m", "-e", "POSTGRES_USER=silo", "-e", "POSTGRES_PASSWORD=silo"]
        run("docker", "run", "-d", "--name", "pg", *common, "-p", "127.0.0.1:5432:5432", "pgvector/pgvector:pg18", "-c", "max_connections=500")
        self.wait_pg("pg")
        write_seed(os.path.join(self.seeds, "small.json.gz"), SMALL_ITEMS, 40)
        write_seed(os.path.join(self.seeds, "large.json.gz"), LARGE_ITEMS, 600)
        for f in sorted(os.listdir(self.seeds)):
            print(f, os.path.getsize(os.path.join(self.seeds, f)), "bytes", flush=True)

    def wait_pg(self, name):
        dsn = f"postgres://silo:silo@127.0.0.1:{self.pg_ports[name]}/silo?sslmode=disable"
        for _ in range(60):
            if subprocess.run(["psql", dsn, "-c", "SELECT 1"], capture_output=True).returncode == 0:
                return
            time.sleep(1)
        p = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        raise RuntimeError(f"{name} did not start: {p.stdout[-3000:]} {p.stderr[-3000:]}")

    def skewed_postgres(self):
        """A PostgreSQL whose clock is three minutes behind. The data directory
        is created first with the real clock."""
        common = ["-d", "--name", "pgskew", "--network", "sim", "--shm-size", "512m", "-e", "POSTGRES_USER=silo", "-e", "POSTGRES_PASSWORD=silo",
                  "-v", "pgskew:/var/lib/postgresql", "-p", "127.0.0.1:5433:5432"]
        run("docker", "run", *common, "pg-skewed")
        self.wait_pg("pgskew")
        time.sleep(3)
        self.wait_pg("pgskew")
        run("docker", "stop", "pgskew")
        run("docker", "rm", "pgskew")
        # Skip the image's entrypoint, which does not start under libfaketime.
        run("docker", "run", *common, "--user", "postgres", "--entrypoint", "env", "pg-skewed",
            "LD_PRELOAD=/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1", "FAKETIME=-180s", "FAKETIME_DONT_FAKE_MONOTONIC=1",
            "/usr/lib/postgresql/18/bin/postgres", "-D", "/var/lib/postgresql/18/docker", "-c", "max_connections=300", "-c", "io_method=sync")
        self.wait_pg("pgskew")
        now = float(run("psql", "postgres://silo:silo@127.0.0.1:5433/silo", "-tAc", "SELECT extract(epoch FROM clock_timestamp())"))
        self.skew = round(now - time.time())
        print(f"skewed database clock is {self.skew} s from the servers' clock", flush=True)

    # Scenarios ---------------------------------------------------------------

    def capture(self, s, label):
        creds = os.path.join(self.work, f"{s.name}-creds.json")
        with open(creds, "w") as f:
            json.dump(s.admin, f)
        p = subprocess.run(["node", "capture.mjs", "--base", f"http://127.0.0.1:{s.port}", "--creds", creds,
                            "--label", label, "--out", os.path.join(self.out, "captures")], capture_output=True, text=True)
        s.log(f"captured the admin pages (exit {p.returncode}) {p.stderr.strip()[:300]}")

    def oom(self):
        s = Stack(self, "oom", 8101, memory="768m")
        c = s.start_server()
        s.setup()
        s.result["memory_before_import"] = run("docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", c)
        s.log(f"container memory before the import: {s.result['memory_before_import']}")
        s.t0 = time.monotonic()
        job = s.queue_import("large.json.gz")
        s.log("queued the import")
        state = s.watch(job, c, stop_claims=6)
        if state["status"] != "failed":
            # Capture the page while the server is back up, before the next claim.
            restarts = int(run("docker", "inspect", "-f", "{{.RestartCount}}", c))
            while int(run("docker", "inspect", "-f", "{{.RestartCount}}", c)) == restarts:
                time.sleep(0.5)
        s.wait_health()
        s.result["api_job"] = s.call("GET", f"/api/v2/admin/jobs/{job}")
        self.capture(s, f"{self.args.rev}-oom")
        if state["status"] != "failed":
            state = s.watch(job, c, stop_claims=BEFORE_CLAIMS)
            s.log("stopped watching; the job is still being retried" if state["status"] != "failed" else "the job failed")
        else:
            restarts = run("docker", "inspect", "-f", "{{.RestartCount}}", c)
            time.sleep(300)
            s.result["restarts_in_5_min_after_failure"] = int(run("docker", "inspect", "-f", "{{.RestartCount}}", c)) - int(restarts)
            s.log(f"restarts in the 5 minutes after the job failed: {s.result['restarts_in_5_min_after_failure']}")
            nxt = s.queue_import("small.json.gz")
            s.log("queued a small import on the same server")
            s.result["next_job"] = s.watch(nxt, c)
        s.result["job"] = state
        s.finish([c])
        return s

    def ordinary(self):
        s = Stack(self, "ordinary", 8102)
        c = s.start_server()
        s.setup()
        s.t0 = time.monotonic()
        job = s.queue_import("small.json.gz")
        s.log("queued the import")
        s.result["job"] = s.watch(job, c, kill_claims=2)
        s.result["items_in_catalog"] = int(s.sql("SELECT count(*) FROM media_items"))
        s.log(f"titles in the catalog: {s.result['items_in_catalog']} of {SMALL_ITEMS}")
        s.finish([c])
        return s

    def transition(self):
        s = Stack(self, "transition", 8103)
        c = s.start_server()
        s.setup()
        run("docker", "exec", c, "bash", "-c",
            "cd /var/lib/silo/artwork && head -c 4096 /dev/urandom > /tmp/a.jpg && for i in $(seq 1 200); do mkdir -p tmdb/movies/$i; for j in $(seq 1 100); do cp /tmp/a.jpg tmdb/movies/$i/$j.jpg; done; done")
        s.t0 = time.monotonic()
        body = s.call("POST", "/api/v2/admin/storage-transitions", {"policy": "migrate_all", "values": {
            "artwork.storage_backend": "local", "artwork.local_path": "/var/lib/silo/artwork-new"}})
        s.log("queued the storage transition")
        s.result["job"] = s.watch(body["job"]["id"], c, kill_claims=KILLED_CLAIMS)
        time.sleep(15)
        s.wait_health()
        s.result["files_in_new_folder"] = int(run("docker", "exec", c, "bash", "-c", "find /var/lib/silo/artwork-new -name '*.jpg' | wc -l"))
        s.log(f"files in the new folder: {s.result['files_in_new_folder']} of 20000")
        s.finish([c])
        return s

    def cleanup(self):
        s = Stack(self, "cleanup", 8104)
        c = s.start_server()
        s.setup()
        prefixes = 30000
        run("docker", "exec", c, "bash", "-c",
            f"cd /var/lib/silo/artwork && for i in $(seq 1 {prefixes}); do echo sim/$i; done | xargs mkdir -p && for i in $(seq 1 {prefixes}); do echo x > sim/$i/poster.jpg; echo x > sim/$i/backdrop.jpg; done")
        s.t0 = time.monotonic()
        job = "990000000000001"
        s.sql("INSERT INTO admin_jobs (id, job_type, status, created_by_user_id, request_payload, message) "
              f"SELECT '{job}', 'image_cache_cleanup', 'queued', (SELECT min(id) FROM users), json_build_object('library_id', 1, 'library_name', 'Sim Movies', 'prefixes', (SELECT json_agg('sim/' || n || '/') FROM generate_series(1, {prefixes}) n)), 'Queued cached image cleanup'")
        s.log("queued the image cleanup")
        s.result["job"] = s.watch(job, c, kill_claims=KILLED_CLAIMS)
        s.result["files_left"] = int(run("docker", "exec", c, "bash", "-c", "find /var/lib/silo/artwork/sim -type f 2>/dev/null | wc -l"))
        s.log(f"cached files left: {s.result['files_left']} of {prefixes * 2}")
        s.finish([c])
        return s

    def clock(self):
        self.skewed_postgres()
        s = Stack(self, "clock", 8105, pg="pgskew")
        s.result["database_clock_minus_server_clock_seconds"] = self.skew
        a = s.start_server("-a")
        s.setup()
        lock = subprocess.Popen(["psql", s.dsn, "-q"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        lock.stdin.write("BEGIN;\nLOCK TABLE media_items IN SHARE MODE;\n\\echo locked\n")
        lock.stdin.flush()
        lock.stdout.readline()
        s.t0 = time.monotonic()
        job = s.queue_import("small.json.gz")
        s.log("queued the import on server A")
        s.watch(job, a, stop_claims=1)
        time.sleep(20)
        b = f"silo-{s.name}-b"
        s.log("starting server B")
        s.start_server("-b", 8106)
        s.log("server B is up")
        seen = None
        end = time.monotonic() + 240
        while time.monotonic() < end:
            # Import sessions waiting for the lock: one per server running the job.
            row = s.sql("SELECT status || ', claim ' || claim_generation || ', heartbeat ' || CASE WHEN heartbeat_at IS NULL THEN 'none' WHEN clock_timestamp() - heartbeat_at < interval '30 seconds' THEN 'fresh' ELSE 'old' END FROM admin_jobs WHERE id='%s'" % job)
            importers = int(s.sql("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock' AND query ILIKE '%media_items%'"))
            state = f"job {row}; servers running the import: {importers}"
            if state != seen:
                s.log(state)
                seen = state
            s.result["max_servers_running_the_import"] = max(importers, s.result.get("max_servers_running_the_import", 0))
            time.sleep(1)
        s.result["claims_while_healthy"] = s.job(job)["claims"]
        s.log("released the table lock")
        lock.stdin.write("COMMIT;\n\\q\n")
        lock.stdin.flush()
        lock.wait(30)
        s.result["job"] = s.watch(job, a)
        s.finish([a, b])
        return s

    def main(self):
        self.infra()
        errors = {}

        def go(name):
            try:
                stack = getattr(self, name)()
                self.results[name] = {**stack.result, "timeline": stack.lines}
            except Exception as e:  # noqa: BLE001 - reported below
                errors[name] = f"{e} {getattr(e, 'stderr', '') or ''}"
                print(f"[{name}] ERROR {errors[name]}", flush=True)
                for c in run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines():
                    if c.startswith(f"silo-{name}"):
                        p = subprocess.run(["docker", "logs", "--tail", "60", c], capture_output=True, text=True)
                        print(p.stdout + p.stderr, flush=True)

        names = ["oom", "ordinary", "transition", "cleanup", "clock"]
        threads = [threading.Thread(target=go, args=(n,)) for n in names]
        for t in threads:
            t.start()
            time.sleep(10)
        for t in threads:
            t.join()
        with open(os.path.join(self.out, "results.json"), "w") as f:
            json.dump({"rev": self.args.rev, "sha": self.args.sha, "errors": errors, **self.results}, f, indent=1)
        with open(os.path.join(self.out, "summary.md"), "w") as f:
            f.write(f"## {self.args.rev} ({self.args.sha})\n\n")
            for n in names:
                r = self.results.get(n)
                f.write(f"### {n}\n\n")
                if r is None:
                    f.write(f"FAILED: {errors.get(n)}\n\n")
                    continue
                f.write("```\n" + "\n".join(r["timeline"]) + "\n```\n\n")
                f.write("```json\n" + json.dumps({k: v for k, v in r.items() if k != "timeline"}, indent=1) + "\n```\n\n")
        sys.exit(1 if errors else 0)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for a in ("rev", "sha", "work", "out"):
        p.add_argument("--" + a, required=True)
    Sim(p.parse_args()).main()
