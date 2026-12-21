#!/usr/bin/env python3
"""Stands in for Simkl, MDBList and a Floppy server, and records every call.

The runner resolves api.simkl.com and api.mdblist.com to this process, so the
published, unmodified first-party plugins talk to it and no real account is
involved. The account it keeps follows the rule both services document:

  start  the title is playing now
  pause  no longer playing; the position becomes the resume point
  stop   no longer playing; at 80% or more the title is marked watched and its
         resume point is cleared, below that the position is the resume point

Floppy names the action in the body; a stop ends its live session.

Control (plain HTTP, 127.0.0.1:9911):
  GET  /__state                 calls and account state
  POST /__resume                {"service","imdb","progress"}: another app saved a position
  POST /__fail                  {"service","imdb","action"} or {}: answer 503 to it
"""

import json
import ssl
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LOCK = threading.Lock()
CALLS = []
OTHER = []
ACCOUNTS = {s: {"playing": {}, "resume": {}, "watched": {}} for s in ("simkl", "mdblist", "floppy")}
FAIL = {}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def imdb_of(service, body):
    ids = body.get("ids") if service == "floppy" else (body.get("movie") or {}).get("ids")
    return (ids or {}).get("imdb", "")


def scrobble(service, action, body):
    imdb = imdb_of(service, body)
    if service == "floppy":
        duration = body.get("duration_seconds") or 0
        progress = round(100 * (body.get("position_seconds") or 0) / duration, 1) if duration else 0
    else:
        progress = round(float(body.get("progress") or 0), 1)
    call = {"at": now(), "service": service, "action": action, "imdb": imdb, "progress": progress}
    if service == "floppy":
        call["played_at"] = body.get("played_at")
        call["completed"] = body.get("completed")
    with LOCK:
        if FAIL and all(FAIL.get(k) == call[k] for k in ("service", "imdb", "action")):
            call["answer"] = 503
            CALLS.append(call)
            return 503, {"error": "temporarily unavailable"}
        call["answer"] = 200
        CALLS.append(call)
        account = ACCOUNTS[service]
        account["playing"].pop(imdb, None)
        if action == "start":
            account["playing"][imdb] = progress
        elif action == "pause":
            account["resume"][imdb] = progress
        elif (body.get("completed") if service == "floppy" else progress >= 80):
            account["resume"].pop(imdb, None)
            account["watched"].setdefault(imdb, []).append(call["at"])
        else:
            account["resume"][imdb] = progress
    return 200, {"id": 1, "action": action, "progress": progress}


def answer(host, method, path, body):
    if host.startswith("api.simkl.com"):
        if path.startswith("/scrobble/"):
            return scrobble("simkl", path.rsplit("/", 1)[1], body)
        if path == "/oauth2/device/code" or path.endswith("device/code"):
            return 400, {"error": "invalid_client"}
        if path == "/oauth/pin":
            return 200, {"result": "OK", "device_code": "SIM", "user_code": "SIM01", "verification_url": "https://simkl.com/pin/", "expires_in": 900, "interval": 1}
        if path.startswith("/oauth/pin/"):
            return 200, {"result": "OK", "access_token": "sim-token"}
        if path == "/users/settings":
            return 200, {"user": {"name": "sim-viewer"}, "account": {"id": 4242}}
        return (400, {"error": "invalid_client"}) if path.startswith("/oauth2/") else (200, {})
    if host.startswith("api.mdblist.com"):
        if path.startswith("/scrobble/"):
            return scrobble("mdblist", path.rsplit("/", 1)[1], body)
        if path == "/user":
            return 200, {"user_id": 4343, "username": "sim-viewer", "name": "sim-viewer"}
        return 200, {}
    if path.rstrip("/") == "/api/v1/scrobble":
        return scrobble("floppy", body.get("action", ""), body)
    if path.endswith("/validate-token"):
        return 200, {"code": 200, "valid": True, "message": "Token valid.", "user_name": "sim-viewer"}
    return 200, {"results": [], "count": 0, "next": None}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def handle_any(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        path = urlsplit(self.path).path
        host = self.headers.get("Host", "")
        if path == "/__state":
            with LOCK:
                return self.reply(200, {"calls": CALLS, "accounts": ACCOUNTS, "other_requests": OTHER})
        if path == "/__resume":
            with LOCK:
                ACCOUNTS[body["service"]]["resume"][body["imdb"]] = body["progress"]
            return self.reply(200, {})
        if path == "/__fail":
            with LOCK:
                FAIL.clear()
                FAIL.update(body)
            return self.reply(200, {})
        status, out = answer(host, self.command, path, body)
        if "scrobble" not in path:
            with LOCK:
                OTHER.append(f"{now()} {self.command} {host}{path} -> {status}")
        return self.reply(status, out)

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
