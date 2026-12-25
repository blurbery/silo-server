def setup(sim):
    """A host and a guest account for each case, and sign-ins that run out after two minutes."""
    for case in ("lobby-desktop", "lobby-phone", "play-desktop", "play-phone", "ended"):
        sim.create_user(f"{case}-host", profile="Casey")
        sim.create_user(f"{case}-guest", profile="Robin")
    sim.settings(auth__access_token_expiry="2m")
    sim.restart()
    value = sim.psql("SELECT value FROM server_settings WHERE key = 'auth.access_token_expiry'")
    sim.note(f"auth.access_token_expiry is {value}")
