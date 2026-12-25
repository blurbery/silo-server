import time


def setup(sim):
    """A host and a guest account for each screen size, and sign-ins that run out after two minutes."""
    for size in ("desktop", "phone"):
        sim.create_user(f"host-{size}", profile="Casey")
        sim.create_user(f"guest-{size}", profile="Robin")
    sim.settings(auth__access_token_expiry="2m")
    sim.restart()
    value = sim.psql("SELECT value FROM server_settings WHERE key = 'auth.access_token_expiry'")
    sim.note(f"auth.access_token_expiry is {value}")
    time.sleep(60)  # the server limits sign-ins per minute, and the browsers sign in next
