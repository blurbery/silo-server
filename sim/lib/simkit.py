"""What a scenario's setup.py gets as `sim` (stdlib only)."""
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

WORK = os.environ["SIM_WORK"]
STATE = os.path.join(WORK, "state.json")
SERVER_LOG = os.path.join(WORK, "silo.log")
SILO, JELLYFIN, ABS = "http://127.0.0.1:18500", "http://127.0.0.1:18501", "http://127.0.0.1:18502"


class SimError(Exception):
    pass


class Response:
    """status (0 when nothing answered), headers, body (bytes), seconds, json()."""

    def __init__(self, status, headers, body, seconds):
        self.status, self.headers, self.body, self.seconds = status, headers, body, seconds

    @property
    def text(self):
        return self.body.decode("utf-8", "replace")

    def json(self):
        try:
            return json.loads(self.body) if self.body else None
        except ValueError:
            return None


class Sim:
    def __init__(self):
        self.side, self.sha = os.environ["SIM_SIDE"], os.environ["SIM_SHA"]
        self.media, self.out, self.work = os.environ["SIM_MEDIA"], os.environ["SIM_OUT"], WORK
        self.dsn = os.environ["DATABASE_URL"]
        self.server_log = SERVER_LOG
        self.silo_url, self.jellyfin_url, self.abs_url = SILO, JELLYFIN, ABS
        self.state = {"accounts": {}, "env": {}, "data": {}, "timing": {}}
        self._bearer, self._jf, self._abs = {}, {}, {}
        if os.path.exists(STATE):
            with open(STATE) as f:
                self.state = json.load(f)
        os.makedirs(self.out, exist_ok=True)

    # Notes and state ------------------------------------------------------------

    @property
    def data(self):
        """A dict handed on to capture.mjs as sim.data."""
        return self.state["data"]

    def save(self):
        self.state["items"] = self.items() if self.alive() else self.state.get("items", {})
        self.state["libraries"] = dict(self.psql("SELECT name, id FROM media_folders"))
        with open(STATE, "w") as f:
            json.dump(self.state, f, indent=1)

    def log(self, message):
        print(time.strftime("%H:%M:%S"), message, flush=True)

    def note(self, text):
        """Adds a line to notes.md in the results."""
        self.log(f"note: {text}")
        with open(os.path.join(self.out, "notes.md"), "a") as f:
            f.write(f"- {text}\n")

    def expect(self, what, ok, detail=""):
        """Notes a check as pass or fail; never stops the run, as "before" is meant to fail."""
        self.note(f"{'PASS' if ok else 'FAIL'}: {what}{f' ({detail})' if detail else ''}")
        return bool(ok)

    # The server -----------------------------------------------------------------

    def alive(self):
        try:
            os.kill(self.state["pid"], 0)
            with open(f"/proc/{self.state['pid']}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except (KeyError, OSError):
            return False

    def start(self, env=None, timeout=180):
        """Starts Silo. env is kept for later starts; a None value drops a variable."""
        self.state["env"].update(env or {})
        key = os.path.join(WORK, "secret-key")
        if not os.path.exists(key):
            with open(os.open(key, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
                f.write(secrets.token_urlsafe(48))
        folders = {n: os.path.join(WORK, "data", n) for n in ("plugins", "artwork", "transcode", "downloads", "run")}
        for folder in folders.values():
            os.makedirs(folder, mode=0o700, exist_ok=True)
        with open(key) as f:
            full = {**os.environ, "SECRET_KEY": f.read(), "REDIS_URL": "redis://127.0.0.1:6379", "MODE": "integrated",
                    "PORT": "18500", "JF_PORT": "18501", "ABS_PORT": "18502", "POSTGRES_TUNE": "off", "SILO_SHUTDOWN_DELAY": "0",
                    "SILO_BACKUP_ENABLED": "false", "SILO_SCANNER_REALTIME_MONITORING": "false",
                    "SILO_PLUGIN_CACHE_DIR": folders["plugins"], "SILO_ARTWORK_PATH": folders["artwork"],
                    "SILO_TRANSCODE_DIR": folders["transcode"], "SILO_DOWNLOAD_ARTIFACT_DIR": folders["downloads"], **self.state["env"]}
        for name in ("GH_TOKEN", "GITHUB_TOKEN", *[n for n, v in full.items() if v is None or n.startswith("ACTIONS_")]):
            full.pop(name, None)
        with open(SERVER_LOG, "ab") as out:
            self._process = subprocess.Popen([os.path.join(WORK, "silo")], cwd=folders["run"], env=full, stdout=out, stderr=out, start_new_session=True)
        self.state["pid"] = self._process.pid
        self.wait_for(lambda: self.http("GET", SILO + "/api/v1/health", timeout=5).status == 200, timeout, "the server to be healthy")

    def stop(self, sig=signal.SIGTERM, timeout=60):
        if not self.alive():
            return
        os.kill(self.state["pid"], sig)
        deadline = time.monotonic() + timeout
        while self.alive() and time.monotonic() < deadline:
            process = getattr(self, "_process", None)
            if process:
                process.poll()
            time.sleep(0.2)
        if self.alive():
            os.kill(self.state["pid"], signal.SIGKILL)
            time.sleep(1)

    def restart(self, env=None, sig=signal.SIGTERM):
        """Restarts Silo, with changed environment variables if given."""
        self.stop(sig)
        self.start(env)

    def log_offset(self):
        return os.path.getsize(SERVER_LOG)

    def log_lines(self, pattern, since=0):
        """Server log lines matching a regex, from a log_offset() on."""
        with open(SERVER_LOG, errors="replace") as f:
            f.seek(since)
            return [line.rstrip() for line in f if re.search(pattern, line)]

    # Requests -------------------------------------------------------------------

    def http(self, method, url, body=None, headers=None, timeout=60):
        """One request. body: bytes as they are, anything else as JSON. Never raises on a status."""
        sent = {"Accept": "*/*", "User-Agent": "sim-audit", **(headers or {})}
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            sent.setdefault("Content-Type", "application/json")
        began = time.monotonic()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, method=method, headers=sent), timeout=timeout) as r:
                return Response(r.status, r.headers, r.read(), time.monotonic() - began)
        except urllib.error.HTTPError as e:
            return Response(e.code, e.headers, e.read(), time.monotonic() - began)
        except OSError as e:
            return Response(0, {}, str(e).encode(), time.monotonic() - began)

    def login(self, user="admin"):
        """Signs in again and returns the access token."""
        account = self.state["accounts"][user]
        r = self.http("POST", SILO + "/api/v2/auth/login", {"username": user, "password": account["password"]},
                      {"X-Silo-Device-Id": account["device"], "X-Silo-Device-Name": "sim"})
        if r.status != 200:
            raise SimError(f"sign-in as {user}: {r.status} {r.text[:400]}")
        self._bearer[user] = r.json()["access_token"]
        return self._bearer[user]

    def raw(self, method, path, body=None, user="admin", profile=None, headers=None, timeout=60):
        """A native API request as an account; returns the Response whatever its status.
        profile: a profile name (the account's first by default), or False for none."""
        account = self.state["accounts"][user]

        def send():
            sent = {"Authorization": "Bearer " + (self._bearer.get(user) or self.login(user)), "X-Silo-Device-Id": account["device"]}
            if profile is not False and account["profiles"]:
                sent["X-Profile-Id"] = account["profiles"][profile or next(iter(account["profiles"]))]
            return self.http(method, SILO + path, body, {**sent, **(headers or {})}, timeout)

        r = send()
        if r.status == 401:
            self.login(user)
            r = send()
        return r

    def api(self, method, path, body=None, user="admin", profile=None, headers=None, timeout=60):
        """Like raw(), but returns the JSON and raises SimError unless the answer is 2xx."""
        r = self.raw(method, path, body, user, profile, headers, timeout)
        if not 200 <= r.status < 300:
            raise SimError(f"{method} {path} as {user}: {r.status} {r.text[:800]}")
        return r.json()

    def jf(self, method, path, body=None, user="admin", profile=None, headers=None, timeout=60):
        """A Jellyfin API request as an account; returns the Response. "{user}" in path becomes the Jellyfin user id."""
        name = f"{user}#{profile}" if profile else user
        auth = 'MediaBrowser Client="Sim", Device="Sim", DeviceId="sim-%s", Version="1.0.0"' % re.sub(r"\W", "-", name)
        if name not in self._jf:
            r = self.http("POST", JELLYFIN + "/Users/AuthenticateByName", {"Username": name, "Pw": self.state["accounts"][user]["password"]}, {"Authorization": auth})
            if r.status != 200:
                raise SimError(f"Jellyfin sign-in as {name}: {r.status} {r.text[:400]}")
            self._jf[name] = (r.json()["AccessToken"], r.json()["User"]["Id"])
        token, jf_user = self._jf[name]
        return self.http(method, JELLYFIN + path.replace("{user}", jf_user), body, {"Authorization": f'{auth}, Token="{token}"', **(headers or {})}, timeout)

    def abs(self, method, path, body=None, user="admin", headers=None, timeout=60):
        """An Audiobookshelf API request as an account; returns the Response."""
        if user not in self._abs:
            r = self.http("POST", ABS + "/login", {"username": user, "password": self.state["accounts"][user]["password"]}, {"x-return-tokens": "true"})
            if r.status != 200:
                raise SimError(f"Audiobookshelf sign-in as {user}: {r.status} {r.text[:400]}")
            u = r.json()["user"]
            self._abs[user] = u.get("accessToken") or u["token"]
        return self.http(method, ABS + path, body, {"Authorization": "Bearer " + self._abs[user], **(headers or {})}, timeout)

    # Data -----------------------------------------------------------------------

    def psql(self, sql):
        """Runs SQL and returns the rows as lists of strings."""
        done = subprocess.run(["psql", self.dsn, "-qtAXF", "\x1f", "-R", "\x1e", "-v", "ON_ERROR_STOP=1", "-c", sql], capture_output=True, text=True)
        if done.returncode:
            raise SimError(f"psql: {done.stderr.strip()} in {sql}")
        text = done.stdout.rstrip("\n")
        return [row.split("\x1f") for row in text.split("\x1e")] if text else []

    def items(self):
        """{title: content id} of every catalog item."""
        return {t: c for c, t in self.psql("SELECT content_id, title FROM media_items")}

    def item(self, title):
        rows = self.psql(f"SELECT content_id FROM media_items WHERE title = $sim${title}$sim$")
        if not rows:
            raise SimError(f"no item titled {title}")
        return rows[0][0]

    def library(self, name):
        rows = self.psql(f"SELECT id FROM media_folders WHERE name = $sim${name}$sim$")
        if not rows:
            raise SimError(f"no library named {name}")
        return rows[0][0]

    def create_user(self, name, profile=None, role="user", extra_profiles=()):
        """Creates an account with a throwaway password and its first profile, and signs it in."""
        account = {"password": f"Sim-{secrets.token_hex(10)}-Aa9!", "device": str(uuid.uuid4()), "profiles": {}}
        self.api("POST", "/api/v2/admin/users", {"username": name, "email": f"{name}@example.test", "password": account["password"], "role": role,
                                                 "create_default_profile": True, "default_profile_name": profile or name.capitalize()})
        self.state["accounts"][name] = account
        self.read_profiles(name)
        for extra in extra_profiles:
            self.create_profile(extra, name)
        return account

    def create_profile(self, name, user="admin", **fields):
        """Adds a profile; fields go into the request, for example pin="2468"."""
        made = self.api("POST", "/api/v2/profiles", {"name": name, **fields}, user)
        self.state["accounts"][user]["profiles"][name] = made["id"]
        return made["id"]

    def read_profiles(self, user):
        listed = self.api("GET", "/api/v2/profiles", user=user, profile=False)["items"]
        self.state["accounts"][user]["profiles"] = {p["name"]: p["id"] for p in listed}

    def create_library(self, name, kind, *paths):
        """Creates a library that only reads local files (no outside providers). Its first scan starts by itself."""
        defaults = self.api("GET", f"/api/v2/libraries/provider-defaults?library_type={kind}")["levels"]
        levels = [{"content_level": level["content_level"], "entries": [
            {k: v for k, v in e.items() if k in ("plugin_installation_id", "capability_id", "priority", "enabled")}
            for e in level["entries"] if e.get("local")]} for level in defaults]
        return self.api("POST", "/api/v2/libraries", {"name": name, "type": kind, "paths": list(paths), "providers": {"levels": levels},
                                                      "realtime_monitoring": False, "trailer_kinds": []})["id"]

    def settings(self, **values):
        """Changes server settings; "__" stands for ".", as in settings(scanner__realtime_monitoring="true")."""
        current = self.raw("GET", "/api/v2/admin/settings")
        self.api("PUT", "/api/v2/admin/settings", {"values": {k.replace("__", "."): v for k, v in values.items()}}, headers={"If-Match": current.headers["ETag"]})

    # Waiting --------------------------------------------------------------------

    def wait_for(self, check, timeout=60, what="a condition", every=0.5):
        """Polls check() until it is truthy and returns its value; SimError on timeout."""
        deadline = time.monotonic() + timeout
        while True:
            value = check()
            if value:
                return value
            if "pid" in self.state and not self.alive():
                raise SimError(f"the server exited while waiting for {what}: " + " / ".join(self.tail(5)))
            if time.monotonic() > deadline:
                raise SimError(f"waited {timeout}s for {what}")
            time.sleep(every)

    def tail(self, lines):
        with open(SERVER_LOG, errors="replace") as f:
            return [line.rstrip()[:400] for line in f.readlines()[-lines:]]

    def scan(self, library, path=None, timeout=300):
        """Scans a library by name, or one path in it, and waits for that scan. Returns its scan_runs row's (status, result)."""
        folder = self.library(library)
        began = self.psql("SELECT clock_timestamp()")[0][0]
        self.api("POST", "/api/v2/scan", {"library_id": folder, **({"path": path} if path else {})})
        run = self.wait_for(lambda: self.psql(
            f"SELECT status, coalesce(result_payload::text, '') FROM scan_runs WHERE media_folder_id = {folder} AND completed_at >= '{began}'"
            f" AND NOT EXISTS (SELECT 1 FROM scan_runs WHERE media_folder_id = {folder} AND status IN ('accepted', 'running')) ORDER BY completed_at DESC LIMIT 1"),
            timeout, f"the scan of {library}")
        return run[0][0], json.loads(run[0][1] or "null")

    def wait_scans(self, timeout=300):
        """Waits until no scan is queued or running."""
        self.wait_for(lambda: self.psql("SELECT count(*) FROM scan_runs WHERE status IN ('accepted', 'running')")[0][0] == "0", timeout, "the scans to finish")

    # The end --------------------------------------------------------------------

    def collect(self):
        shutil.copy(SERVER_LOG, os.path.join(self.out, "silo.log")) if os.path.exists(SERVER_LOG) else None
        notes = os.path.join(self.out, "notes.md")
        body = open(notes).read() if os.path.exists(notes) else "- nothing was noted\n"
        with open(notes, "w") as f:
            f.write(f"### {os.environ['SIM_SCENARIO']}, {self.side} ({self.sha[:9]})\n\n{body}")
        if "GITHUB_STEP_SUMMARY" in os.environ:
            shots = sorted(n for n in os.listdir(self.out) if n.endswith((".png", ".mp4")))
            with open(notes) as f, open(os.environ["GITHUB_STEP_SUMMARY"], "a") as s:
                s.write(f.read() + "\nFiles: " + (", ".join(shots) or "none") + "\n")
