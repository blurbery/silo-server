#!/usr/bin/env python3
"""Prepares a fresh Silo server for the series cast capture (stdlib only).

1. Waits for GET /api/v1/health.
2. POST /api/v2/auth/setup creates the first administrator.
3. PUT /api/v2/admin/request-settings turns requests on.

Writes the generated (throwaway) administrator credentials to --state.
"""

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid


def http(method, url, body=None, headers=None, timeout=30):
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "sim-cast-bootstrap"}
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


def alive(pid_file):
    try:
        os.kill(int(open(pid_file).read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def password():
    return "Sim-" + secrets.token_hex(10) + "-Aa9!"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--pid-file", required=True)
    args = ap.parse_args()
    api = args.api.rstrip("/")

    deadline = time.monotonic() + 300
    while True:
        status, body = http("GET", api + "/api/v1/health")
        if status == 200:
            break
        if not alive(args.pid_file):
            sys.exit("server exited before it was healthy; see silo.log")
        if time.monotonic() > deadline:
            sys.exit(f"timed out waiting for health: {status} {body}")
        time.sleep(1)

    admin = {"username": "admin", "password": password()}
    status, body = http("POST", api + "/api/v2/auth/setup", {
        "username": admin["username"],
        "email": "admin@example.test",
        "password": admin["password"],
        "create_default_profile": True,
        "default_profile_name": admin["username"],
    }, headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim-cast bootstrap"})
    if not 200 <= status < 300 or not isinstance(body, dict) or "access_token" not in body:
        sys.exit(f"setupServer failed: {status} {body}")
    bearer = {"Authorization": "Bearer " + body["access_token"]}

    status, settings = http("GET", api + "/api/v2/admin/request-settings", headers=bearer)
    if status != 200 or not isinstance(settings, dict):
        sys.exit(f"getAdminRequestSettings failed: {status} {settings}")
    settings["requests_enabled"] = True
    status, body = http("PUT", api + "/api/v2/admin/request-settings", settings,
                        headers={**bearer, "If-Match": "*"})
    if not 200 <= status < 300:
        sys.exit(f"updateAdminRequestSettings failed: {status} {body}")

    with open(args.state, "w") as f:
        json.dump({"admin": admin}, f)
    print("administrator created, requests on", flush=True)


if __name__ == "__main__":
    main()
