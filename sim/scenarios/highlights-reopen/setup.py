def setup(sim):
    """Two readers, one for each screen size, so that each starts with no notes."""
    sim.create_user("robin")
    files = dict(sim.psql(f"SELECT container, id FROM media_files WHERE content_id = '{sim.item('The Glass Causeway')}'"))
    sim.data["pdf"] = files["pdf"]
