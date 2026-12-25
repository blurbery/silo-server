import os

from media import epub


def setup(sim):
    """Checks that every listener answers and that the helpers do what the README says."""
    sim.note(f"catalog: {dict(sim.psql('SELECT type, count(*) FROM media_items GROUP BY 1 ORDER BY 1'))}")
    files = dict(sim.psql(f"SELECT container, id FROM media_files WHERE content_id = '{sim.item('The Glass Causeway')}'"))
    sim.expect("one book holds an EPUB and a PDF", sorted(files) == ["epub", "pdf"], str(sorted(files)))
    sim.data["pdf"] = files.get("pdf")
    views = sim.jf("GET", "/UserViews?userId={user}").json()["Items"]
    sim.note(f"Jellyfin libraries: {[v['Name'] for v in views]}")
    genres = sim.jf("GET", f"/Genres?userId={{user}}&parentId={views[0]['Id']}", user="casey").json()["Items"]
    sim.expect("the movie library has genres in Jellyfin", len(genres) == 12, str(len(genres)))
    sim.expect("Audiobookshelf lists its library", [lib["name"] for lib in sim.abs("GET", "/api/libraries").json()["libraries"]] == ["Audiobooks"])
    sim.expect("an ordinary account is no administrator", sim.raw("GET", "/api/v2/libraries", user="casey").status == 403)

    title = "A Late Arrival"
    path = f"{sim.media}/ebooks-second/Greta Pell/{title}/{title}.epub"
    epub(path, title, "Greta Pell", 890)
    status, _ = sim.scan("Ebooks", os.path.dirname(path))
    sim.expect("a scan of one folder adds a new book", status == "completed" and title in sim.items(), status)

    sim.create_user("robin", extra_profiles=["Wren"])
    sim.create_profile("Finch", "robin", pin="2468")
    sim.settings(jellyfin_compat__server_name="Simulated Silo")
    since = sim.log_offset()
    sim.restart({"SILO_SHUTDOWN_DELAY": "0"})
    sim.expect("the server restarts and keeps its settings", sim.jf("GET", "/System/Info/Public").json()["ServerName"] == "Simulated Silo",
               f"{len(sim.log_lines('level=ERROR', since))} errors logged")
