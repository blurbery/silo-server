"""Undated show folders whose episode files do or don't all carry the show's
year. Each show folder has a tvshow.nfo with IDs. No provider is asked."""
import os
import time

from media import art, ffmpeg, nfo, write

SHOWS = [  # folder, NFO title, year, files, expected to match today
    ("Velvet Remedy", "Velvet Remedy", 2023, ["S01/Velvet.Remedy.S01E01.GERMAN.DL.1080P-SIMA/velvet.remedy.s01e01.german.mkv",
                                             "S01/Velvet.Remedy.S01E02.GERMAN.DL.1080p-SIMB/Velvet.Remedy.2023.S01E02.GERMAN.mkv"]),
    ("Lost.in.Harbour", "Lost in Harbour", 2018, ["S01/sim-lih-dd51-dl-18p-x264-s01e01.mkv", "S02/Lost.in.Harbour.2018.S02E01.GERMAN.mkv"]),
    ("Copper Thief", "Copper Thief", 2021, ["S01/copper.thief.s01e01.german.mkv", "S03/Copper.Thief.2021.S03E01.German.mkv"]),
    ("Control Undated", "Control Undated", 2019, ["S01/Control.Undated.S01E01.German.mkv", "S02/Control.Undated.S02E01.German.mkv"]),
    ("Control Dated", "Control Dated", 2020, ["S01/Control.Dated.2020.S01E01.German.mkv", "S02/Control.Dated.2020.S02E01.German.mkv"]),
    ("Control Folder (2022)", "Control Folder", 2022, ["S01/Control.Folder.S01E01.German.mkv", "S02/Control.Folder.2022.S02E01.German.mkv"]),
]


def setup(sim):
    root = f"{sim.media}/mixed-year"
    clip = next(os.path.join(d, n) for d, _, names in os.walk(f"{sim.media}/shows") for n in sorted(names) if n.endswith(".mkv"))
    for seed, (folder, title, year, files) in enumerate(SHOWS, 981):
        for file in files:
            path = f"{root}/{folder}/{file}"
            os.makedirs(os.path.dirname(path), exist_ok=True)
            ffmpeg("-i", clip, "-map", "0", "-c", "copy", "-metadata", f"title={file}", path)
        write(f"{root}/{folder}/tvshow.nfo", nfo("tvshow", title, year, seed))
        art(f"{root}/{folder}", title, seed)
    sim.create_library("Mixed year TV", "series", root)
    sim.wait_scans()
    time.sleep(45)
    library = sim.library("Mixed year TV")
    for folder, title, _, files in SHOWS:
        rows = sim.psql(f"""SELECT i.title, i.status, coalesce(i.year, 0), count(DISTINCT f.id), coalesce(i.poster_path, '') <> ''
            FROM media_files f JOIN media_items i USING (content_id) WHERE f.media_folder_id = {library} AND f.observed_root_path = '{root}/{folder}' GROUP BY i.content_id, i.title, i.status, i.year, i.poster_path""")
        groups = sim.psql(f"SELECT content_group_count FROM observed_media_locations WHERE media_folder_id = {library} AND observed_root_path = '{root}/{folder}'")
        sim.note(f"{folder}: items {rows}, groups in the folder {groups}")
        sim.expect(f"{folder} matches through its NFO", len(rows) == 1 and rows[0][1] == "matched" and rows[0][3] == str(len(files)))
