"""Starts Silo, creates the accounts, fills the libraries and has Silo install
Jellyfin Web unless an earlier run's install was restored."""
import os
import secrets
import subprocess
import time
import uuid

from simkit import SILO, Sim, SimError

JFWEB = "/var/lib/silo/compat/jellyfin-web"
LIBRARIES = [
    ("Movies", "movies", ["movies"]),
    ("Shows", "series", ["shows"]),
    ("Ebooks", "ebooks", ["ebooks", "ebooks-second"]),
    ("Audiobooks", "audiobooks", ["audiobooks"]),
]


def up():
    sim = Sim()
    began = time.monotonic()

    def step(name):
        sim.state["timing"][name] = round(time.monotonic() - began, 1)
        sim.log(f"{name} at {sim.state['timing'][name]}s")

    sim.start()
    step("healthy")
    admin = {"password": f"Sim-{secrets.token_hex(10)}-Aa9!", "device": str(uuid.uuid4()), "profiles": {}}
    r = sim.http("POST", SILO + "/api/v2/auth/setup", {"username": "admin", "email": "admin@example.test", "password": admin["password"],
                                                       "create_default_profile": True, "default_profile_name": "Admin"},
                 {"X-Silo-Device-Id": admin["device"], "X-Silo-Device-Name": "sim"})
    if not 200 <= r.status < 300:
        raise SimError(f"setup: {r.status} {r.text[:800]}")
    sim.state["accounts"]["admin"] = admin
    sim.read_profiles("admin")
    sim.create_user("casey")
    for name, kind, folders in LIBRARIES:
        sim.create_library(name, kind, *(os.path.join(sim.media, f) for f in folders))
    installing = install_jellyfin_web(sim)
    step("libraries created")
    try:
        wait_filled(sim)
        step("libraries filled")
        if installing:
            finish_jellyfin_web(sim)
            step("Jellyfin Web installed")
    finally:
        sim.save()


def count(folder, *suffixes):
    return sum(n.endswith(suffixes) for _, _, names in os.walk(folder) for n in names)


def wait_filled(sim):
    """Waits for every title, its local metadata and its poster. Books stay
    pending without a provider, so only films and shows need a match."""
    movies = count(sim.media + "/movies", ".mkv", ".mp4")
    episodes = count(sim.media + "/shows", ".mkv", ".mp4")
    want = {"movie": movies, "series": 2, "ebook": count(sim.media + "/ebooks", ".epub") + count(sim.media + "/ebooks-second", ".epub"), "audiobook": 2}
    want_line = f"{want}, {episodes} episodes, {count(sim.media + '/movies', '.nfo') + 2} posters"
    last = [""]

    def filled():
        have = {t: int(n) for t, n in sim.psql("SELECT type, count(*) FROM media_items GROUP BY 1")}
        eps, busy, posters, pending = (int(x) for x in sim.psql(
            "SELECT (SELECT count(*) FROM episodes), (SELECT count(*) FROM scan_runs WHERE status IN ('accepted', 'running')),"
            " (SELECT count(*) FROM media_items WHERE type IN ('movie', 'series') AND coalesce(poster_path, '') <> ''),"
            " (SELECT count(*) FROM media_items WHERE status = 'pending' AND type IN ('movie', 'series'))")[0])
        line = f"{have}, {eps} episodes, {posters} posters, {pending} pending, {busy} scans"
        if line != last[0]:
            sim.log(line)
            last[0] = line
        return have == want and eps == episodes and not busy and not pending and posters >= count(sim.media + "/movies", ".nfo") + 2

    try:
        sim.wait_for(filled, 420, f"the libraries to hold {want_line}", every=2)
    except SimError:
        for row in sim.psql("SELECT status, type, count(*), min(title) FROM media_items GROUP BY 1, 2"):
            sim.log(row)
        raise


def install_jellyfin_web(sim):
    status = sim.api("GET", "/api/v2/admin/jellyfin-compat/status")
    if status.get("installed_version") == status["pinned_version"]:
        sim.log(f"Jellyfin Web {status['installed_version']} restored from an earlier run")
        return False
    sim.api("POST", "/api/v2/admin/jellyfin-compat/web/install", {"version": status["pinned_version"]})
    return True


def finish_jellyfin_web(sim):
    last = [""]

    def done():
        status = sim.api("GET", "/api/v2/admin/jellyfin-compat/status")
        op = status.get("operation") or {}
        line = f"Jellyfin Web: {op.get('phase')} {op.get('progress_percent', '')}"
        if line != last[0]:
            sim.log(line)
            last[0] = line
        if op.get("state") == "failed" or status["web_state"] == "failed":
            raise SimError(f"Jellyfin Web install failed: {op.get('error') or status.get('last_error')}")
        return op.get("state") != "running" and status.get("installed_version")

    version = sim.wait_for(done, 1200, "Jellyfin Web", every=3)
    subprocess.run(["tar", "-C", JFWEB, "--zstd", "-cf", os.path.join(sim.work, "jfweb.tar.zst"), "."], check=True)
    sim.log(f"Jellyfin Web {version} installed by Silo")
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write("jfweb=installed\n")
