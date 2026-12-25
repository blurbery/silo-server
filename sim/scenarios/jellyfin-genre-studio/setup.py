FILM = "The Long Tramway"


def setup(sim):
    """Reads what the genre and studio pages of one film should hold, and checks an ID from before a restart."""
    version = sim.api("GET", "/api/v2/admin/jellyfin-compat/status").get("installed_version")
    sim.note(f"Jellyfin Web {version}, as Silo installs it")
    film = sim.item(FILM)
    genres = sim.psql(f"SELECT unnest(genres) FROM media_items WHERE content_id = '{film}'")
    studios = sim.psql(f"SELECT unnest(studios) FROM media_items WHERE content_id = '{film}'")
    genre, studio = genres[0][0], studios[0][0]
    count = lambda column, name: int(sim.psql(
        f"SELECT count(*) FROM media_items WHERE type IN ('movie', 'series') AND $sim${name}$sim$ = ANY({column})")[0][0])
    sim.data.update(film=FILM, genre=genre, studio=studio, genreCount=count("genres", genre), studioCount=count("studios", studio))
    sim.note(f"{FILM}: genres {[g[0] for g in genres]}, studios {[s[0] for s in studios]}; "
             f"in the database {sim.data['genreCount']} films and shows are {genre}, {sim.data['studioCount']} are from {studio}")

    listed = {g["Name"]: g["Id"] for g in sim.jf("GET", "/Genres?userId={user}", user="casey").json()["Items"]}
    fresh = sim.jf("GET", f"/Users/{{user}}/Items/{listed[genre]}", user="casey")
    sim.note(f"GET /Users/{{user}}/Items/{{genre id}} right after /Genres listed it: {fresh.status} {fresh.text[:200] if fresh.status == 200 else ''}")
    unknown = sim.jf("GET", "/Users/{user}/Items/0123456789abcdef0123456789abcdef", user="casey")
    sim.note(f"the same request with an ID nothing has: {unknown.status}")
    sim.restart()
    late = sim.jf("GET", f"/Users/{{user}}/Items/{listed[genre]}", user="casey")
    sim.note(f"the genre's ID after a restart, before anything listed it again: {late.status}")
