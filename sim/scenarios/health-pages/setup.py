"""Films in scene-named folders, matched through their NFO, and what the two
Catalog Health lists say about them. No metadata provider is asked."""
import os
import time

from media import art, ffmpeg, nfo, write

FILMS = [  # folder, file, NFO title, year (None: no NFO), what it stands for
    ("Copper.Lantern.2023.German.DL.1080p.BluRay.x264-CLASSiCSIM", "classicsim-copper.lantern.2023.1080p.mkv", "Copper Lantern", 2023),
    ("The.Slate.Harbour.2016.German.DL.1080p.WEB.H264-CLASSiCSIM", "classicsim-the.slate.harbour.2016.1080p.mkv", "The Slate Harbour", 2016),
    ("Night.Ferry.2008.German.DL.2160p.UHD.BluRay.x265-SIMGRP", "Night.Ferry.2008.German.DL.2160p.UHD.BluRay.x265-SIMGRP.mkv", "Night Ferry", 2008),
    ("Tin.Parade.2019.GERMAN.DL.1080p.WEB.H264-SIMGRP", "tin.parade.2019.german.dl.1080p.web.h264-simgrp.mkv", None, 2019),
    ("Granite (2017)", "Granite.Orchard.2017.1080p.BluRay-SIMGRP.mkv", "Granite", 2017),
]


def setup(sim):
    root = f"{sim.media}/scene-films"
    clip = next(os.path.join(d, n) for d, _, names in os.walk(f"{sim.media}/shows") for n in sorted(names) if n.endswith(".mkv"))
    for seed, (folder, file, title, year) in enumerate(FILMS, 971):
        os.makedirs(f"{root}/{folder}")
        ffmpeg("-i", clip, "-map", "0", "-c", "copy", "-metadata", f"title={folder}", f"{root}/{folder}/{file}")
        if title:
            write(f"{root}/{folder}/movie.nfo", nfo("movie", title, year, seed))
            art(f"{root}/{folder}", title, seed)
    sim.create_library("Scene films", "movies", root)
    sim.wait_scans()
    time.sleep(20)
    library = sim.library("Scene films")
    status = dict(sim.psql(f"SELECT regexp_replace(f.observed_root_path, '^.*/', ''), i.title || ' / ' || i.status FROM media_files f JOIN media_items i USING (content_id) WHERE f.media_folder_id = {library}"))
    for folder, *_ in FILMS:
        sim.note(f"item: {folder} -> {status.get(folder)}")

    listed = sim.api("GET", "/api/v2/libraries/skipped-roots?limit=200&q=scene-films")
    names = sorted(os.path.basename(i["root_path"]) for i in listed["items"])
    everything = sim.api("GET", "/api/v2/libraries/skipped-roots?limit=1")["total"]
    sim.note(f"Troubleshooting lists {everything} folders across the server, {listed['total']} of these five: {names}")
    sim.expect("only the film without a match is listed under Troubleshooting", names == [FILMS[3][0]] and listed["total"] == 1)

    roots = sim.api("GET", f"/api/v2/libraries/roots?library_id={library}&state=ambiguous&limit=200")
    names = sorted(os.path.basename(i["root_path"]) for i in roots["items"])
    sim.note(f"Ambiguous Roots lists {names}")
    sim.expect("only the folder holding another film is listed under Ambiguous Roots", names == ["Granite (2017)"])

    # A film that gets its match leaves the list without another scan of the page's data.
    item = next(c for c, t in sim.psql(f"SELECT DISTINCT i.content_id, i.title FROM media_files f JOIN media_items i USING (content_id) WHERE f.file_path LIKE '%tin.parade%'"))
    write(f"{root}/{FILMS[3][0]}/movie.nfo", nfo("movie", "Tin Parade", 2019, 990))
    sim.scan("Scene films")
    time.sleep(15)
    state = sim.psql("SELECT title, status FROM media_items i JOIN media_files f USING (content_id) WHERE f.file_path LIKE '%tin.parade%'")
    left = sim.api("GET", "/api/v2/libraries/skipped-roots?limit=200&q=tin.parade")["total"]
    sim.note(f"Tin Parade with an NFO after a rescan: {state}, listed {left} times")
    sim.expect("it leaves Troubleshooting once it matches", state[0][1] == "matched" and left == 0, item)
