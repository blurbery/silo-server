import os
import re

from media import art, ffmpeg, nfo, write

FILM = "The Long Tramway"
# title, year, folder, genre, studio, rating. The first has a studio whose name is digits with leading zeros,
# the second is too mature for the profile Junior, the third is in a library the profile Lodger can't see.
ADDED = [("The Seventh Ledger", 1948, "movies", "Documentary", "007", "G"),
         ("A Noir After Dark", 1949, "movies", "Noir", "Lamplight", "R"),
         ("The Attic Reels", 1950, "attic", "Silent", "Attic House", "G")]


def add_films(sim):
    clip = f"{sim.work}/clip.mkv"
    ffmpeg("-f", "lavfi", "-i", "smptebars=s=640x360:r=1:d=60", "-f", "lavfi", "-i", "sine=frequency=330:duration=60",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", clip)
    for n, (title, year, where, genre, studio, rating) in enumerate(ADDED):
        folder = f"{sim.media}/{where}/{title} ({year})"
        os.makedirs(folder, exist_ok=True)
        ffmpeg("-i", clip, "-map", "0", "-c", "copy", "-metadata", f"title={title}", f"{folder}/{title} ({year}).mkv")
        text = nfo("movie", title, year, 3000 + n)
        text = re.sub(r"(  <genre>.*?</genre>\n)+", lambda _: f"  <genre>{genre}</genre>\n", text)
        text = re.sub(r"<studio>.*?</studio>", lambda _: f"<studio>{studio}</studio>", text)
        text = re.sub(r"<mpaa>.*?</mpaa>", lambda _: f"<mpaa>{rating}</mpaa>", text)
        write(f"{folder}/movie.nfo", text)
        art(folder, title, 3000 + n)
    sim.create_library("Attic", "movies", f"{sim.media}/attic")
    sim.scan("Movies")
    names = ", ".join(f"$sim${f[0]}$sim$" for f in ADDED)
    sim.wait_for(lambda: sim.psql(f"SELECT count(*) FROM media_items WHERE title IN ({names}) AND status <> 'pending' AND cardinality(studios) > 0 AND coalesce(poster_path, '') <> ''")[0][0] == str(len(ADDED)),
                 180, "the added films to be matched")
    sim.wait_scans()
    for row in sim.psql(f"SELECT m.title, array_to_string(m.genres, '|'), array_to_string(m.studios, '|'), m.content_rating, f.name FROM media_items m"
                        f" JOIN media_item_libraries l ON l.content_id = m.content_id JOIN media_folders f ON f.id = l.media_folder_id WHERE m.title IN ({names}) ORDER BY m.year"):
        sim.note("in the database: %s, genre %s, studio %s, rated %s, library %s" % tuple(row))


def names_and_restrictions(sim):
    """Item requests for listed names, as the administrator and as two restricted profiles of another account."""
    sim.create_user("robin")
    sim.create_profile("Junior", "robin", max_content_rating="PG")
    others = [sim.library(n) for n in ("Movies", "Shows", "Ebooks", "Audiobooks")]
    sim.create_profile("Lodger", "robin", library_restrictions_enabled=True, allowed_library_ids=others)

    def listed(kind, **who):
        return {i["Name"]: i["Id"] for i in sim.jf("GET", f"/{kind}?userId={{user}}", **who).json()["Items"]}

    def opened(ident, **who):
        r = sim.jf("GET", f"/Users/{{user}}/Items/{ident}", **who)
        return r.status, (r.json() or {}).get("Name") if r.status == 200 else None

    ids = {"Genres": listed("Genres"), "Studios": listed("Studios")}
    status, name = opened(ids["Studios"].get("007", "none"))
    sim.expect("studio 007: the list has it, and its item opens under the same name", "007" in ids["Studios"] and (status, name) == (200, "007"),
               f"listed {'007' in ids['Studios']}, item {status}, name {name}")
    titles = [i["Name"] for i in sim.jf("GET", f"/Items?userId={{user}}&recursive=true&studioIds={ids['Studios'].get('007')}").json()["Items"]]
    sim.expect("studio 007: its titles are the one film it has", titles == ["The Seventh Ledger"], str(titles))
    junior, lodger = {"user": "robin", "profile": "Junior"}, {"user": "robin", "profile": "Lodger"}
    for kind, name, hidden, seen in (("Genres", "Noir", junior, lodger), ("Studios", "Lamplight", junior, lodger),
                                     ("Genres", "Silent", lodger, junior), ("Studios", "Attic House", lodger, junior),
                                     ("Genres", "Action", None, junior), ("Genres", "Action", None, lodger)):
        ident, one = ids[kind][name], kind[:-1].lower()
        sim.expect(f"{one} {name}: the administrator's request answers 200", opened(ident) == (200, name), str(opened(ident)[0]))
        sim.expect(f"{one} {name}: {seen['profile']}, who can see a title of it, gets 200", opened(ident, **seen) == (200, name), str(opened(ident, **seen)[0]))
        if hidden:
            sim.note(f"{one} {name}: {'in' if name in listed(kind, **hidden) else 'not in'} {hidden['profile']}'s own list")
            sim.expect(f"{one} {name}: {hidden['profile']}, who can see no title of it, gets 404", opened(ident, **hidden)[0] == 404, str(opened(ident, **hidden)[0]))


def setup(sim):
    """Reads what the genre and studio pages of one film should hold, and checks an ID from before a restart."""
    version = sim.api("GET", "/api/v2/admin/jellyfin-compat/status").get("installed_version")
    sim.note(f"Jellyfin Web {version}, as Silo installs it")
    add_films(sim)
    names_and_restrictions(sim)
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
