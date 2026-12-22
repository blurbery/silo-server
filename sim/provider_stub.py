#!/usr/bin/env python3
"""Stands in for Simkl and MDBList, keeps their watch history, and records every call.

The runner resolves api.simkl.com and api.mdblist.com to this process, so the
published, unmodified first-party plugins talk to it and no real account is
involved. A play that is written is stored, and later history reads return it,
so each plugin's own check for plays the service already holds works. Each call
is recorded with the API server whose plugin process made it.

An MDBList account is named by its API key. A Simkl account is named by
/__signin before the PIN sign-in.

Control (plain HTTP, 127.0.0.1:9911):
  GET  /__state   calls, and per account how often each play was received
  POST /__signin  {"name"}: the name of the next Simkl account to sign in
  POST /__delay   {"account"|"*": [read seconds, write seconds]}: answer that late
"""

import json
import os
import re
import ssl
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LOCK = threading.Lock()
CALLS = []
PLAYS = {}  # "service/account" -> {"imdb@watched_at": times received}
DELAY = {"*": [0.0, 0.0]}
SIGNIN = {"name": "unnamed"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def server_of(port):
    """The API server (a, b or c) whose plugin process owns this local port."""
    out = subprocess.run(["ss", "-tnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
    found = re.search(r"pid=(\d+)", out)
    pid = int(found.group(1)) if found else 0
    for _ in range(4):
        if pid <= 1:
            break
        for link in ("exe", "cwd"):
            try:
                name = re.search(r"/server-([abc])(/|$)", os.readlink(f"/proc/{pid}/{link}"))
            except OSError:
                name = None
            if name:
                return name.group(1).upper()
        try:
            pid = int(re.search(r"PPid:\s+(\d+)", open(f"/proc/{pid}/status").read()).group(1))
        except OSError:
            break
    return "?"


def held(service, account):
    rows = []
    for play in PLAYS.get(f"{service}/{account}", {}):
        imdb, at = play.split("@")
        rows.append((imdb, at))
    return rows


def store(service, account, movies):
    plays = PLAYS.setdefault(f"{service}/{account}", {})
    for movie in movies:
        key = f"{(movie.get('ids') or {}).get('imdb', '?')}@{movie.get('watched_at', '')}"
        plays[key] = plays.get(key, 0) + 1


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_name = None

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def handle_any(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        url, host = urlsplit(self.path), self.headers.get("Host", "")
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path.startswith("/__"):
            return self.control(url.path, body)
        service = "simkl" if host.startswith("api.simkl.com") else "mdblist"
        if service == "mdblist":
            account = query.pop("apikey", "")
        else:
            account = self.headers.get("Authorization", "").removeprefix("Bearer simkl-")
        if self.server_name is None:
            self.server_name = server_of(self.client_address[1])
        status, answer, kind, plays = self.answer(service, account, url.path, query, body)
        call = {"at": now(), "server": self.server_name, "service": service, "account": account, "kind": kind,
                "request": f"{self.command} {url.path}", "plays": plays, "delivered": None}
        with LOCK:
            CALLS.append(call)
            read, write = DELAY.get(account) or DELAY["*"]
        if account and kind != "other":
            time.sleep(write if kind == "history write" else read)
        try:
            self.reply(status, answer)
            call["delivered"] = now()
        except OSError:
            call["delivered"] = False
            self.close_connection = True

    def answer(self, service, account, path, query, body):
        if service == "mdblist":
            if path == "/user":
                return 200, {"user_id": zlib.crc32(account.encode()) % 900000 + 1000, "username": account, "name": account}, "other", 0
            if path == "/sync/watched" and self.command == "GET":
                with LOCK:
                    movies = [{"watched_at": at, "movie": {"ids": {"imdb": imdb}}} for imdb, at in held(service, account)]
                return 200, {"movies": movies, "episodes": [], "pagination": {"next_cursor": None}}, "history read", 0
            if path == "/sync/watched":
                with LOCK:
                    store(service, account, body.get("movies") or [])
                return 200, {"updated": {"movies": len(body.get("movies") or [])}}, "history write", len(body.get("movies") or [])
            return 200, {}, "other", 0
        if path.startswith("/oauth2/"):
            return 400, {"error": "invalid_client"}, "other", 0
        if path == "/oauth/pin":
            code = SIGNIN["name"].upper()
            return 200, {"result": "OK", "device_code": code, "user_code": code, "verification_url": "https://simkl.com/pin/", "expires_in": 900, "interval": 1}, "other", 0
        if path.startswith("/oauth/pin/"):
            return 200, {"result": "OK", "access_token": "simkl-" + path.rsplit("/", 1)[1].lower()}, "other", 0
        if path == "/users/settings":
            return 200, {"user": {"name": account}, "account": {"id": zlib.crc32(account.encode()) % 900000 + 1000}}, "other", 0
        if path == "/sync/history" and self.command == "POST":
            with LOCK:
                store(service, account, body.get("movies") or [])
            return 200, {"added": {"movies": len(body.get("movies") or [])}, "not_found": {}}, "history write", len(body.get("movies") or [])
        if path == "/sync/all-items/movies/completed":
            with LOCK:
                movies = [{"status": "completed", "last_watched_at": at, "movie": {"ids": {"imdb": imdb}}} for imdb, at in held(service, account)]
            return 200, {"movies": movies}, "history read", 0
        return 200, {}, "other", 0

    def control(self, path, body):
        with LOCK:
            if path == "/__state":
                return self.reply(200, {"now": now(), "calls": CALLS, "plays": PLAYS})
            if path == "/__signin":
                SIGNIN["name"] = body["name"]
            if path == "/__delay":
                DELAY.clear()
                DELAY.update(body)
            return self.reply(200, {})

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any


def main():
    cert, key = sys.argv[1:3]
    tls = ThreadingHTTPServer(("127.0.0.1", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    tls.socket = context.wrap_socket(tls.socket, server_side=True)
    threading.Thread(target=tls.serve_forever, daemon=True).start()
    print("stub ready", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 9911), Handler).serve_forever()


if __name__ == "__main__":
    main()
