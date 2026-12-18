#!/usr/bin/env python3
"""Drives the oversized workload trace simulation for Silo-Server/silo-server#6354 (stdlib only).

  run      Create the administrator and one movie library, wait for its first
           scan (one `work.scan` attempt that queries Postgres per file), then
           wait for the trace export to drain.
  inspect  Read every trace Tempo holds for the run and report, per trace, its
           span count, whether it has a root span and whether a `work.scan`
           span is present, plus Tempo's TRACE_TOO_LARGE warnings.
"""

import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


def http(method, url, body=None, headers=None, timeout=120):
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "sim-6354"}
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
    return subprocess.run(["psql", dsn, "-tAc", sql], check=True, capture_output=True, text=True).stdout.strip()


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def run(args):
    api = args.api.rstrip("/")
    deadline = time.monotonic() + 300
    while http("GET", api + "/api/v1/health")[0] != 200:
        if time.monotonic() > deadline:
            sys.exit("timed out waiting for health")
        time.sleep(1)
    admin = {"username": "admin", "password": "Sim-" + secrets.token_hex(10) + "-Aa9!"}
    status, body = http("POST", api + "/api/v2/auth/setup", {
        "username": admin["username"], "email": "admin@example.test", "password": admin["password"],
        "create_default_profile": True, "default_profile_name": admin["username"],
    }, headers={"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim-6354"})
    if not 200 <= status < 300 or "access_token" not in body:
        sys.exit(f"setup failed: {status} {body}")
    bearer = {"Authorization": "Bearer " + body["access_token"]}

    started = time.time()
    status, body = http("POST", api + "/api/v2/libraries", {
        "name": "Movies", "type": "movies", "paths": [args.media],
        "realtime_monitoring": False, "trailer_kinds": [],
    }, headers=bearer)
    if status not in (200, 201):
        sys.exit(f"create library failed: {status} {body}")
    fid = int(body["id"])
    time.sleep(3)
    if int(psql(args.dsn, f"SELECT count(*) FROM scan_runs WHERE media_folder_id = {fid}")) == 0:
        http("POST", api + "/api/v2/scan", {"library_id": str(fid)}, headers=bearer)

    deadline = time.monotonic() + 1800
    while True:
        row = psql(args.dsn, f"SELECT status, round(extract(epoch FROM completed_at - started_at)::numeric, 1) FROM scan_runs WHERE media_folder_id = {fid} ORDER BY requested_at DESC LIMIT 1")
        if row.split("|")[0] in ("completed", "failed", "cancelled"):
            break
        if time.monotonic() > deadline:
            sys.exit(f"scan did not finish: {row}")
        time.sleep(3)
    files = int(psql(args.dsn, f"SELECT count(*) FROM media_files WHERE media_folder_id = {fid}"))
    log(f"scan {row}, {files} files cataloged")
    # Trace batches export every few seconds; give the last ones time to land.
    time.sleep(20)
    with open(args.state, "w") as f:
        json.dump({"started": started, "ended": time.time(), "scan": row, "files": files}, f)


def hex_id(value):
    if not value:
        return ""
    if len(value) in (16, 32) and all(c in "0123456789abcdefABCDEF" for c in value):
        return value.lower()
    return base64.b64decode(value).hex()


def spans_of(trace):
    batches = trace.get("batches") or trace.get("resourceSpans") or (trace.get("trace") or {}).get("resourceSpans") or []
    for batch in batches:
        for scope in batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []:
            yield from scope.get("spans", [])


def inspect(args):
    tempo = args.tempo.rstrip("/")
    state = json.load(open(args.state))
    start, end = int(state["started"]) - 60, int(state["ended"]) + 60
    warnings = []
    if os.path.exists(args.tempo_log):
        with open(args.tempo_log, errors="replace") as f:
            warnings = [line.strip() for line in f if "TRACE_TOO_LARGE" in line]
    # The traces to read: every one holding a work span, and every one Tempo
    # refused spans for. A generic search would be crowded out by the many
    # one-span traces of short requests.
    wanted = {}
    query = urllib.parse.urlencode({"q": '{ name =~ "work\\..*" }', "start": start, "end": end, "limit": 200, "spss": 1})
    status, body = http("GET", f"{tempo}/api/search?{query}")
    if status != 200:
        sys.exit(f"tempo search failed: {status} {body}")
    for hit in body.get("traces", []):
        wanted[hit["traceID"]] = hit.get("rootTraceName")
    for line in warnings:
        for field in line.split():
            if field.startswith("trace="):
                wanted.setdefault(field[len("trace="):], None)
    traces = []
    for tid, root_name in wanted.items():
        status, trace = http("GET", f"{tempo}/api/traces/{tid}")
        if status != 200:
            traces.append({"trace_id": tid, "error": status})
            continue
        spans = list(spans_of(trace))
        ids = {hex_id(s.get("spanId")) for s in spans}
        parents = {hex_id(s.get("parentSpanId")) for s in spans if s.get("parentSpanId")}
        roots = [s for s in spans if not s.get("parentSpanId")]
        work = [s for s in spans if s.get("name", "").startswith("work.")]
        attrs = {}
        for s in work:
            for a in s.get("attributes", []):
                v = a.get("value", {})
                attrs[a["key"]] = v.get("stringValue", v.get("intValue"))
        traces.append({
            "trace_id": tid,
            "root_name": root_name,
            "spans": len(spans),
            "roots": [r.get("name") for r in roots],
            "missing_parents": len(parents - ids),
            "work_spans": [w.get("name") for w in work],
            "work_attributes": attrs,
        })
    traces.sort(key=lambda t: -t.get("spans", 0))
    result = {"scan": state["scan"], "files": state["files"], "traces": traces, "trace_too_large_warnings": len(warnings), "first_warning": warnings[:1]}
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, f"{args.rev}-traces.json"), "w") as f:
        json.dump(result, f, indent=2)

    big = [t for t in traces if t.get("spans", 0) >= 50 or t.get("work_spans")]
    md = [f"### {args.rev} ({args.sha})", "",
          f"Scan: {state['scan']} (status | seconds), {state['files']} files cataloged. Tempo `TRACE_TOO_LARGE` warnings: {len(warnings)}.", "",
          "| Trace | Spans returned | Root span | Spans whose parent is missing | Work span | Unrecorded dependency spans |",
          "|---|---|---|---|---|---|"]
    for t in big:
        md.append(f"| `{t['trace_id'][:12]}…` | {t.get('spans')} | {', '.join(t.get('roots') or []) or 'none'} | {t.get('missing_parents')} | "
                  f"{', '.join(t.get('work_spans') or []) or 'none'} | {t.get('work_attributes', {}).get('silo.work.unrecorded_dependency_spans', '-')} |")
    if warnings:
        md += ["", "```", warnings[0][:400], "```"]
    with open(os.path.join(args.out, "summary.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    print("\n".join(md))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["run", "inspect"])
    ap.add_argument("--api", default="http://127.0.0.1:8080")
    ap.add_argument("--tempo", default="http://127.0.0.1:3200")
    ap.add_argument("--tempo-log", default="")
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--media", default="/srv/media/MOVIES")
    ap.add_argument("--state", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--rev", default="")
    ap.add_argument("--sha", default="")
    args = ap.parse_args()
    {"run": run, "inspect": inspect}[args.phase](args)


if __name__ == "__main__":
    main()
