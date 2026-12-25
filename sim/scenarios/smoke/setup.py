def setup(sim):
    """Checks that every listener answers and that the libraries hold what they should."""
    counts = dict(sim.psql("SELECT type, count(*) FROM media_items GROUP BY 1 ORDER BY 1"))
    sim.note(f"catalog: {counts}")
    formats = sim.psql(f"SELECT container FROM media_files WHERE content_id = '{sim.item('The Glass Causeway')}' ORDER BY 1")
    sim.expect("one book holds an EPUB and a PDF", [f[0] for f in formats] == ["epub", "pdf"], str(formats))
    views = sim.jf("GET", "/UserViews?userId={user}").json()["Items"]
    sim.note(f"Jellyfin libraries: {[v['Name'] for v in views]}")
    genres = sim.jf("GET", f"/Genres?userId={{user}}&parentId={views[0]['Id']}").json()["Items"]
    sim.note(f"Jellyfin genres in {views[0]['Name']}: {len(genres)}")
    sim.note(f"Audiobookshelf libraries: {[lib['name'] for lib in sim.abs('GET', '/api/libraries').json()['libraries']]}")
    sim.expect("an ordinary account is no administrator", sim.raw("GET", "/api/v2/libraries", user="casey").status == 403)
    status, result = sim.scan("Ebooks")
    sim.expect("a rescan finishes", status == "completed")
