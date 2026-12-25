import os


def setup(sim):
    """Turns on the SQLite user store the way an administrator does: the setting, then a restart."""
    os.makedirs("/var/lib/silo/userdb", mode=0o700, exist_ok=True)  # Silo does not create it, and every profile request answers 500 without it
    sim.settings(userdb__backend="sqlite")
    since = sim.log_offset()
    sim.restart({"SILO_BACKUP_ENABLED": None})
    lines = sim.log_lines("user store initialized", since)
    sim.expect("the server starts on the SQLite user store", any("backend=sqlite" in line for line in lines))
    # Profiles live in the user store, so the switch starts without them.
    account = sim.state["accounts"]["admin"]
    account["profiles"] = {}
    sim.login()
    sim.read_profiles("admin")
    if not account["profiles"]:
        sim.create_profile("Admin")
    sim.note(f"administrator profiles after the switch: {list(account['profiles'])}")
    r = sim.raw("GET", "/api/v2/admin/backups/status")
    sim.note(f"GET /admin/backups/status: {r.status}, warnings {(r.json() or {}).get('warnings')}")
    r = sim.raw("POST", "/api/v2/admin/backups")
    sim.expect("a backup is refused", r.status == 409, f"{r.status} {(r.json() or {}).get('detail')}")
