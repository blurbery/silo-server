"""Initialize one local test account."""
import secrets
import uuid

from simkit import SILO, SimError


def up(sim):
    sim.start({"REDIS_URL": "redis://127.0.0.1:18479/1" if sim.media.endswith("/gap") else "redis://127.0.0.1:18479/0"})
    admin = {"password": f"Sim-{secrets.token_hex(10)}-Aa9!", "device": str(uuid.uuid4()), "profiles": {}}
    r = sim.http("POST", SILO + "/api/v2/auth/setup", {"username": "admin", "email": "admin@example.test", "password": admin["password"],
                                                       "create_default_profile": True, "default_profile_name": "Admin"},
                 {"X-Silo-Device-Id": admin["device"], "X-Silo-Device-Name": "sim"})
    if not 200 <= r.status < 300:
        raise SimError(f"setup: {r.status}")
    sim.state["accounts"]["admin"] = admin
    sim.read_profiles("admin")
