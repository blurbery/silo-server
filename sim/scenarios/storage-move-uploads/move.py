"""Moves artwork storage to another folder, restarts Silo as it asks, and waits for the artwork check."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "..", "lib"), HERE]
from simkit import Sim  # noqa: E402
from setup import posters  # noqa: E402

sim = Sim()
old, new = sim.data["old"], sim.data["new"]
sim.wait_for(lambda: sim.psql("SELECT count(*) FROM admin_jobs WHERE status IN ('queued', 'running')")[0][0] == "0", 180, "other jobs to finish")
accepted = sim.api("POST", "/api/v2/admin/storage-transitions", {"policy": "preserve_uploads", "values": {"artwork.storage_backend": "local", "artwork.local_path": new}})
job = accepted["job"]["id"]
sim.note(f"storage move accepted; it says about uploads: {accepted['preflight']['uploads']}")


def finished():
    return sim.psql(f"SELECT status, message, error_message, result_payload->>'copied_objects', result_payload->>'restart_required' FROM admin_jobs WHERE id = '{job}' AND status NOT IN ('queued', 'running')")


row = sim.wait_for(finished, 300, "the storage move")[0]
sim.note(f"the move ended: status {row[0]}, message {row[1]!r}, error {row[2]!r}, copied objects {row[3]}, restart required {row[4]}")
since = sim.log_offset()
sim.restart()
health = sim.wait_for(lambda: (lambda h: h if not h["recovery_pending"] else None)(sim.api("GET", "/api/v2/admin/storage-transitions/source-health")), 300, "the artwork check")
sim.note(f"the artwork check is done: recovery pending {health['recovery_pending']}")
for line in sim.log_lines("no re-downloadable source; cleared", since)[:6]:
    sim.note(f"log: {line[line.find('msg='):]}")
now = posters(sim)
for title, was in sim.data["uploaded"].items():
    kept = now[title] == was
    sim.expect(f"{title} keeps its uploaded image", kept and any(files for _, _, files in os.walk(os.path.join(new, os.path.dirname(was)))), "same image" if kept else f"now {now[title]}")
    sim.note(f"{title}: files still in the old folder: {any(files for _, _, files in os.walk(os.path.join(old, os.path.dirname(was))))}")
sim.save()
