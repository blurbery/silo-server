import os
import re

from media import art, ffmpeg, nfo, write

# Films whose title says their genre, from years no other film in the library has.
FILMS = [("Western Skies", 1951, "Western"), ("The Last Western", 1953, "Western"), ("A Western at Dawn", 1957, "Western"),
         ("The Quiet Musical", 1951, "Musical"), ("A Musical in Spring", 1953, "Musical"), ("Musical on the Quay", 1957, "Musical"),
         ("A Drama by the Sea", 1951, "Drama"), ("The Last Drama", 1953, "Drama")]


def setup(sim):
    version = sim.api("GET", "/api/v2/admin/jellyfin-compat/status").get("installed_version")
    sim.note(f"Jellyfin Web {version}, as Silo installs it")
    clip = f"{sim.work}/clip.mkv"
    ffmpeg("-f", "lavfi", "-i", "smptebars=s=640x360:r=1:d=60", "-f", "lavfi", "-i", "sine=frequency=330:duration=60",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", clip)
    for n, (title, year, genre) in enumerate(FILMS):
        folder = f"{sim.media}/movies/{title} ({year})"
        os.makedirs(folder, exist_ok=True)
        ffmpeg("-i", clip, "-map", "0", "-c", "copy", "-metadata", f"title={title}", f"{folder}/{title} ({year}).mkv")
        text = re.sub(r"(  <genre>.*?</genre>\n)+", f"  <genre>{genre}</genre>\n", nfo("movie", title, year, 2000 + n))
        write(f"{folder}/movie.nfo", text)
        art(folder, title, 2000 + n)
    sim.scan("Movies")
    names = ", ".join(f"$sim${t}$sim$" for t, _, _ in FILMS)
    sim.wait_for(lambda: sim.psql(f"SELECT count(*) FROM media_items WHERE title IN ({names}) AND status <> 'pending' AND cardinality(genres) > 0 AND coalesce(poster_path, '') <> ''")[0][0] == str(len(FILMS)),
                 180, "the added films to be matched")
    # The same "date added" on both sides, whatever order the scan took.
    sim.psql("UPDATE media_items m SET created_at = r.at FROM (SELECT content_id, timestamptz '2026-01-01' + row_number() OVER (ORDER BY md5(title)) * interval '1 hour' AS at FROM media_items) r WHERE r.content_id = m.content_id")
    sim.psql("UPDATE media_item_libraries l SET first_seen_at = m.created_at FROM media_items m WHERE m.content_id = l.content_id")
    for title, year, genres in sim.psql(f"SELECT title, year, array_to_string(genres, '|') FROM media_items WHERE title IN ({names}) ORDER BY year, title"):
        sim.note(f"in the database: {title}, {year}, {genres}")

    ids = {i["Name"]: i["Id"] for i in sim.jf("GET", "/Items?userId={user}&recursive=true&includeItemTypes=Movie&years=1951,1953,1957", user="casey").json()["Items"]}
    for hour, title in enumerate(("Western Skies", "A Musical in Spring", "The Last Drama")):
        sim.jf("POST", f"/UserPlayedItems/{ids[title]}?userId={{user}}&datePlayed=2026-06-0{hour + 1}T10:00:00Z", user="casey")
    for title in ("A Musical in Spring", "The Quiet Musical"):
        sim.jf("POST", f"/UserFavoriteItems/{ids[title]}?userId={{user}}", user="casey")
    sim.note("casey has watched Western Skies, A Musical in Spring and The Last Drama, and has A Musical in Spring and The Quiet Musical as favorites")
