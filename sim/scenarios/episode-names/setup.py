"""Scene episode names, with made-up titles in the exact shapes of real files:
an episode in a folder of its own, and a code written against the title."""
import os
import time

from media import art, ffmpeg, nfo, write

SHOWS = {  # show folder: (files, their season and episode)
    "Iron Lantern": [(f"S02/Iron.Lantern.E0{e}.Der.Titel.German.ANiME.DL.1080p.BluRay.x264-SIM/sim-iron.lantern.e0{e}.1080p.mkv", 2, e) for e in (1, 2, 3)],
    "Harbour Kids": [(f"S02/simnx-harbourkidss02e0{e}-1080p.mkv", 2, e) for e in (1, 2, 3)],
    "Blue Reporter": [("S01/Blue.Reporter.S01E01German.AC3.DVDRiP.x264-SIM.mkv", 1, 1),
                      ("S01/Blue.Reporter.S01E02.German.1080p-SIM/simblues01e02titel-1080p.mkv", 1, 2)],
    "Control Show": [("S02/Control.Show.S02E01.German.1080p-SIM/sim-control.show.s02e01.mkv", 2, 1), ("S02/Control.Show.S02E02.mkv", 2, 2)],
}


def setup(sim):
    root = f"{sim.media}/episode-names"
    clip = next(os.path.join(d, n) for d, _, names in os.walk(f"{sim.media}/shows") for n in sorted(names) if n.endswith(".mkv"))
    for seed, (show, files) in enumerate(SHOWS.items(), 991):
        for file, *_ in files:
            path = f"{root}/{show}/{file}"
            os.makedirs(os.path.dirname(path), exist_ok=True)
            ffmpeg("-i", clip, "-map", "0", "-c", "copy", "-metadata", f"title={file}", path)
        write(f"{root}/{show}/tvshow.nfo", nfo("tvshow", show, 2015, seed))
        art(f"{root}/{show}", show, seed)
    sim.create_library("Episode names", "series", root)
    sim.wait_scans()
    time.sleep(40)
    library = sim.library("Episode names")
    for show, files in SHOWS.items():
        rows = {p: (s, e) for p, s, e in sim.psql(f"""SELECT f.file_path, coalesce(ep.season_number::text, '-'), coalesce(ep.episode_number::text, '-')
            FROM media_files f LEFT JOIN episodes ep ON ep.content_id = f.episode_id WHERE f.media_folder_id = {library} AND f.file_path LIKE '{root}/{show}/%'""")}
        got = [rows.get(f"{root}/{show}/{file}") for file, *_ in files]
        sim.note(f"{show}: listed as {got}")
        sim.expect(f"{show} lists its episodes", got == [(str(s), str(e)) for _, s, e in files])
    listed = sim.api("GET", "/api/v2/libraries/unlinked-episode-files?limit=50")
    sim.note(f"Unlinked Episode Files: {listed['total']}: {[os.path.basename(i.get('file_path', '')) for i in listed['items']]}")
    sim.expect("no file is left without an episode", listed["total"] == 0)
