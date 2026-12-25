def setup(sim):
    """One reader for each case and size."""
    for name in ("wren", "lee", "robin"):
        sim.create_user(name)
    book = sim.item("The Glass Causeway")
    sim.data["files"] = dict(sim.psql(f"SELECT container, id FROM media_files WHERE content_id = '{book}'"))
    sim.data["other"] = sim.psql(f"SELECT title FROM media_items WHERE type = 'ebook' AND content_id <> '{book}' ORDER BY title LIMIT 1")[0][0]
