"""Stands in for api.simkl.com and records what the published Simkl plugin
sends. No real account is involved. As Simkl documents it, a stop at 80% or more
marks the episode watched at the time it arrives, and a repeat answers 409.

Control (plain HTTP, 127.0.0.1:9911): GET /__state, POST /__fail {"episode": "S01E13", "status": 503} (its stops) or {},
POST /__watch {"episode": "S01E07"}: watched on Simkl only.
"""
import json
import ssl
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

LOCK, CALLS, WATCHED, SHOW, FAIL = threading.Lock(), [], {}, {}, {}


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def scrobble(action, body):
    episode = body.get("episode") or {}
    name = f"S{episode.get('season', 0):02d}E{episode.get('number', 0):02d}"
    progress = round(float(body.get("progress") or 0), 1)
    ids = (body.get("show") or {}).get("ids") or {}
    SHOW.update(ids)
    status = 200
    if FAIL.get("episode") == name and action == "stop":
        status = FAIL.get("status", 503)
    elif action == "stop" and progress >= 80:
        if name in WATCHED:
            status = 409
        else:
            WATCHED[name] = now()
    CALLS.append({"at": now(), "call": f"/scrobble/{action}", "episode": name, "progress": progress, "answer": status, "show": ids})
    errors = {409: "already_watched", 429: "user_limit_exceeded", 503: "unavailable"}
    return status, {"error": errors[status]} if status in errors else {"id": 1, "action": action}


def history(body):
    for show in body.get("shows") or []:
        SHOW.update(show.get("ids") or {})
        for season in show.get("seasons") or []:
            for episode in season.get("episodes") or []:
                name = f"S{season['number']:02d}E{episode['number']:02d}"
                WATCHED.setdefault(name, episode.get("watched_at") or now())
                CALLS.append({"at": now(), "call": "/sync/history", "episode": name, "progress": 100, "answer": 200, "show": show.get("ids")})
    return 200, {"added": {}, "not_found": {"movies": [], "shows": [], "episodes": []}}


def all_items():
    CALLS.append({"at": now(), "call": "read watched shows", "episode": "", "progress": 0, "answer": 200, "show": SHOW})
    if not WATCHED:
        return {}
    episodes = [{"number": int(n[4:]), "watched_at": at} for n, at in sorted(WATCHED.items())]
    return {"shows": [{"status": "watching", "last_watched_at": max(WATCHED.values()), "show": {"title": "Tin Signal", "year": 2020, "ids": SHOW},
                       "seasons": [{"number": 1, "episodes": episodes}]}]}


def answer(method, path, body):
    if path.startswith("/scrobble/"):
        return scrobble(path.rsplit("/", 1)[1], body)
    if path == "/sync/history":
        return history(body)
    if path == "/sync/all-items/shows/watching":
        return 200, all_items()
    if path == "/sync/activities":
        return 200, {"all": now(), "tv_shows": {"all": now(), "watching": now()}}
    if path.startswith("/sync/playback/"):
        return 200, []
    if path == "/oauth/pin":
        return 200, {"result": "OK", "device_code": "SIM", "user_code": "SIM01", "verification_url": "https://simkl.com/pin/", "expires_in": 900, "interval": 1}
    if path.startswith("/oauth/pin/"):
        return 200, {"result": "OK", "access_token": "sim-token"}
    if path == "/users/settings":
        return 200, {"user": {"name": "sim-viewer"}, "account": {"id": 4242}}
    return (400, {"error": "invalid_client"}) if path.startswith("/oauth2/") else (200, {})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle_any(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        path = urlsplit(self.path).path
        with LOCK:
            if path == "/__state":
                status, out = 200, {"calls": CALLS, "watched": WATCHED, "show": SHOW}
            elif path == "/__watch":
                WATCHED[body["episode"]] = now()
                status, out = 200, {}
            elif path == "/__fail":
                FAIL.clear()
                FAIL.update(body)
                status, out = 200, {}
            else:
                status, out = answer(self.command, path, body if isinstance(body, dict) else {})
            reply = json.dumps(out).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        if status == 429:
            self.send_header("Retry-After", "30")
        self.end_headers()
        self.wfile.write(reply)

    do_GET = do_POST = do_PUT = do_DELETE = handle_any


if __name__ == "__main__":
    tls = ThreadingHTTPServer(("127.0.0.1", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*sys.argv[1:3])
    tls.socket = context.wrap_socket(tls.socket, server_side=True)
    threading.Thread(target=tls.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 9911), Handler).serve_forever()
