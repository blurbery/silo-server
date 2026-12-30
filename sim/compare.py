"""Scan the same synthetic TV library before and after replacing only the server."""
import os
from pathlib import Path
import subprocess

from media import art, ffmpeg, nfo, picture, write
from simkit import Sim
import seed

sim = Sim()
root = Path(sim.media) / "shows"
parent = "Copper Shore"
control = "Silver Kite"


def movie(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg("-f", "lavfi", "-i", "smptebars=s=640x360:r=1:d=65", "-c:v", "libx264",
           "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-metadata", "title=" + path.stem, str(path))


def library():
    for show, tag in [(parent, 801), (control, 802)]:
        base = root / (show + " (2020)")
        art(str(base), show, tag)
        write(str(base / "tvshow.nfo"), nfo("tvshow", show, 2020, tag))
        for number in range(1, 11 if show == parent else 2):
            label = f"Season {number:02d}"
            file = base / label / f"{show} S{number:02d}E01.mkv"
            movie(file)
            write(str(file.with_suffix(".nfo")), f"<episodedetails><title>First Light</title><season>{number}</season><episode>1</episode><aired>2020-{number:02d}-01</aired></episodedetails>")
            if show == control:
                continue
            names = ["Behind the Scenes", "Music Video"] + [f"Location Extra {n}" for n in range(1, 8 if number == 1 else 6)]
            for i, name in enumerate(names):
                path = base / "Extras" / label / f"{label} - {name}.mkv"
                movie(path)
                path.with_suffix(".jpg").write_bytes(picture("", number * 10 + i, (480, 270)))
    # The local provider supplies the same title every time a scan requests this root.
    # It never determines which files are episodes or extras.
    folder = root / (parent + " (2020)") / "Extras"
    art(str(folder), "Extras", 803)
    write(str(folder / "tvshow.nfo"), nfo("tvshow", "Extras", 2005, 803))


def scan():
    state, _ = sim.scan("Shows", timeout=180)
    if state != "completed":
        raise RuntimeError("Scan ended with " + state)


def check(side):
    sim.save()
    folder = sim.library("Shows")
    cards = sim.api("GET", f"/api/v2/catalog?library_id={folder}&type=series")["items"]
    titles = sorted(c["title"] for c in cards)
    details = sim.api("GET", "/api/v2/catalog/items/" + sim.item(parent))
    attached = len(details.get("extras") or [])
    rows = sim.psql("""SELECT count(*), count(mf.extra_id), count(mf.episode_number),
        count(*) FILTER (WHERE mi.title = 'Copper Shore' AND mf.episode_id IS NULL
        AND mf.content_id IS NULL AND mf.season_number IS NULL AND mf.episode_number IS NULL)
        FROM media_files mf LEFT JOIN media_extras x ON x.content_id=mf.extra_id
        LEFT JOIN media_items mi ON mi.content_id=x.parent_id WHERE mf.file_path LIKE '%/Extras/Season %'""")[0]
    main = sim.psql("""SELECT count(*) FROM media_files WHERE file_path NOT LIKE '%/Extras/%'
                       AND episode_id IS NOT NULL AND extra_id IS NULL""")[0][0]
    sim.note(f"{side}: series = {titles}, extras on {parent} = {attached}, normal linked episodes = {main}")
    sim.note(f"{side}: total files in Extras, linked extras, numbered episodes, clean links to owner = {rows}")
    return (titles, attached, rows, main)


def capture(side):
    subprocess.run(["node", "sim/capture.mjs"], env={**os.environ, "SIM_SIDE": side}, check=True)


def check_tagged_series():
    collection = Path(sim.media) / "tagged"
    kids = collection / "Kids"
    shorts = kids / "Shorts"
    movie(kids / "Other Show S01E01.mkv")
    movie(shorts / "Season 21" / "Shorts (2020) - 01 - Pilot.mkv")
    movie(shorts / "Season 21" / "Shorts [tvdb-12345] - 02 - Return.mkv")
    write(str(kids / "tvshow.nfo"), nfo("tvshow", "Other Show", 2020, 804))
    write(str(shorts / "tvshow.nfo"), nfo("tvshow", "Shorts", 2020, 805, '<uniqueid type="tvdb">12345</uniqueid>'))
    sim.create_library("Tagged", "series", str(collection))
    sim.wait_for(lambda: sim.psql("SELECT count(*) FROM media_files WHERE file_path LIKE '%/tagged/%'")[0][0] == "3", 120, "tagged library files")
    sim.wait_scans()
    for scope in (None, str(shorts)):
        state, _ = sim.scan("Tagged", path=scope, timeout=180)
        assert state == "completed", state
        rows = sim.psql("""SELECT season_number, episode_number, extra_id IS NULL, episode_id IS NOT NULL
                             FROM media_files WHERE file_path LIKE '%/Kids/Shorts/Season 21/%' ORDER BY episode_number""")
        sim.note(f"Tagged series, {'subtree' if scope else 'full'} scan: season, episode, no extra, linked episode = {rows}")
        assert rows == [["21", "1", "t", "t"], ["21", "2", "t", "t"]], rows


def run():
    library()
    seed.up(sim)
    sim.create_library("Shows", "series", str(root))
    sim.wait_for(lambda: sim.psql("SELECT count(*) FROM media_files")[0][0] == "83", 180, "all media files")
    sim.wait_scans()
    scan()
    before = check("before")
    capture("before")
    sim.stop()
    work = Path(sim.work)
    (work / "silo-fixed").replace(work / "silo")
    sim.start()
    sim.wait_scans()
    scan()
    after = check("after")
    capture("after")
    scan()
    repeat = check("repeat")
    assert before[1] == 0 and before[2][:3] == ["72", "0", "72"], before
    assert after == ([parent, control], 72, ["72", "72", "0", "72"], "11"), after
    assert repeat == after, repeat
    check_tagged_series()


try:
    run()
finally:
    sim.stop()
