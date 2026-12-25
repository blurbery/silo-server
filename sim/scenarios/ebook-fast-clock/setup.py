def setup(sim):
    """One reader for each clock and screen size, so that each starts without a saved place."""
    for clock in ("fast", "far", "right"):
        for size in ("desktop", "phone"):
            sim.create_user(f"{clock}-{size}", profile="Robin")
    sim.create_user("history", profile="Robin")
