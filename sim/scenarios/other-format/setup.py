def setup(sim):
    """One reader for each case, so that no case starts with another's place."""
    for name in ("robin", "sasha", "wren", "toni", "lee"):
        sim.create_user(name)
    files = dict(sim.psql(f"SELECT container, id FROM media_files WHERE content_id = '{sim.item('The Glass Causeway')}'"))
    sim.data["files"] = files
