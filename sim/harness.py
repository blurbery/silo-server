#!/usr/bin/env python3
"""The steps of a sim-audit run (stdlib only); see sim/README.md.

  plan                     resolve sim/run.json into the job matrices
  fetch NAME DIR [--wait]  download a file kept by an earlier job or run
  up                       start Silo, create the accounts, fill the libraries
  setup | capture          run the scenario's setup.py | capture.mjs
  finish                   stop Silo and gather logs into the results
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
REPO = os.environ.get("GITHUB_REPOSITORY", "")


def gh(path, *flags):
    """GitHub API answer, retried: a runner's first calls sometimes fail."""
    for attempt in range(4):
        try:
            done = subprocess.run(["gh", "api", *flags, path], capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            continue
        if done.returncode == 0:
            return json.loads(done.stdout)
        if "HTTP 404" in done.stderr or "HTTP 422" in done.stderr:
            sys.exit(f"GitHub API {path}: {done.stderr.strip()}")
        time.sleep(2 + 3 * attempt)
    sys.exit(f"GitHub API {path} failed")


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        for key, value in values.items():
            f.write(f"{key}={value if isinstance(value, str) else json.dumps(value)}\n")


def kept(name):
    """The run holding the newest unexpired artifact of this name from a sim/audit branch."""
    found = gh(f"repos/{REPO}/actions/artifacts?per_page=50&name={urllib.parse.quote(name)}")["artifacts"]
    for a in sorted(found, key=lambda a: a["created_at"], reverse=True):
        run = a.get("workflow_run") or {}
        if not a["expired"] and (run.get("head_branch") or "").startswith(("sim/audit-", "sim/7438-server")) and run.get("head_repository_id") == run.get("repository_id"):
            return run["id"]
    return None


def plan():
    with open(os.path.join(HERE, "run.json")) as f:
        run = json.load(f)
    scenario = run["scenario"]
    folder = os.path.join(HERE, "scenarios", scenario)
    if not re.fullmatch(r"[a-z0-9-]+", scenario) or not os.path.isdir(folder):
        sys.exit(f"::error::no scenario folder sim/scenarios/{scenario}")
    wanted = run.get("sides", ["before", "after"])
    sides, summary = [], [f"Scenario **{scenario}**", ""]
    for side, ref in (("before", run.get("before") or "238544dc3"), ("after", run.get("after"))):
        if side not in wanted:
            continue
        if not ref:
            sys.exit(f"::error::sim/run.json names no {side} ref")
        commit = gh(f"repos/{REPO}/commits/{urllib.parse.quote(ref, safe='')}")
        sha = commit["sha"]
        installer = gh(f"repos/{REPO}/contents/internal/jellycompat/web_component.go?ref={sha}")["sha"]
        sides.append({"side": side, "sha": sha, "jfweb": f"jfweb-v1-{installer[:16]}"})
        summary.append(f"- {side}: `{ref}` = `{sha[:9]}` {commit['commit']['message'].splitlines()[0]}")
    for i, s in enumerate(sides):
        # Two sides must not upload one name in the same run.
        s["jfweb_keep"] = s["jfweb"] not in [t["jfweb"] for t in sides[:i]]
    builds = [sha for sha in dict.fromkeys(s["sha"] for s in sides) if not kept(f"silo-v1-{sha}")]
    summary.append(f"- to build: {', '.join(b[:9] for b in builds) or 'nothing, both were built before'}")
    output(scenario=scenario, builds=builds, sides=sides)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
        f.write("\n".join(summary) + "\n")
    print("\n".join(summary))


def fetch(name, folder, wait):
    began = time.monotonic()
    while True:
        run = kept(name)
        if run:
            break
        if not wait:
            print(f"{name}: not kept yet")
            sys.exit(1)
        jobs = gh(f"repos/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}/jobs?per_page=50")["jobs"]
        sha = name.rsplit("-", 1)[-1]
        if any(sha in j["name"] and j["conclusion"] in ("failure", "cancelled", "timed_out") for j in jobs):
            sys.exit(f"the build of {sha[:9]} failed; see its job")
        if time.monotonic() - began > 1800:
            sys.exit(f"{name}: not there after 30 minutes")
        time.sleep(8)
    print(f"{name}: from run {run} after {time.monotonic() - began:.0f}s")
    for attempt in range(3):
        try:
            if subprocess.run(["gh", "run", "download", str(run), "--repo", REPO, "-n", name, "-D", folder], timeout=240).returncode == 0:
                return
        except subprocess.TimeoutExpired:
            print("the download stalled")
        subprocess.run(["rm", "-rf", folder])
        time.sleep(5)
    sys.exit(f"{name}: download failed")


def scenario_file(name):
    return os.path.join(HERE, "scenarios", os.environ["SIM_SCENARIO"], name)


def setup():
    from simkit import Sim
    path = scenario_file("setup.py")
    if not os.path.exists(path):
        print("no setup.py")
        return
    sys.path.insert(0, os.path.dirname(path))
    spec = importlib.util.spec_from_file_location("scenario_setup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sim = Sim()
    try:
        module.setup(sim)
    finally:
        sim.save()


def capture():
    if not os.path.exists(scenario_file("capture.mjs")):
        print("no capture.mjs")
        return
    sys.exit(subprocess.run(["node", os.path.join(HERE, "lib", "capture.mjs"), scenario_file("capture.mjs")]).returncode)


def finish():
    from simkit import Sim
    sim = Sim()
    sim.stop()
    sim.collect()


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "fetch":
        fetch(rest[0], rest[1], "--wait" in rest)
    elif command == "up":
        import seed
        seed.up()
    else:
        {"plan": plan, "setup": setup, "capture": capture, "finish": finish}[command]()
