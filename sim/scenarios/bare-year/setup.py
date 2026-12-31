"""A show folder ending in a bare year, holding scene-named season folders, with
its tvshow.nfo and poster in the show folder. No metadata provider is asked."""
import json
import os
import shutil
import subprocess
import time

from media import art, ffmpeg, nfo, write

BASE = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "run.json")))["before"]


def show(sim, root, title, year, seed, seasons, folder=None, files=None, per_episode=False, nfo_in_seasons=False):
    base = f"{root}/{folder or f'{title} {year}'}"
    art(base, title, seed)
    write(f"{base}/tvshow.nfo", nfo("tvshow", title, year, seed))
    if nfo_in_seasons:
        for name in seasons.values():
            write(f"{base}/{name}/tvshow.nfo", nfo("tvshow", title, year, seed))
    dots = (files or title).replace(" ", ".")
    clip = next(os.path.join(d, n) for d, _, names in os.walk(f"{sim.media}/shows") for n in sorted(names) if n.endswith(".mkv"))
    for season, name in seasons.items():
        for e in (1, 2):
            release = f"{dots}.S{season:02d}E{e:02d}.German.720p.BluRay.x264-SIM"
            path = f"{base}/{name}/{release}/sim-{dots.lower()}-s{season:02d}e{e:02d}.mkv" if per_episode else f"{base}/{name}/{release}.mkv"
            os.makedirs(os.path.dirname(path), exist_ok=True)
            ffmpeg("-i", clip, "-map", "0", "-c", "copy", "-metadata", f"title={title} {season}x{e}", path)


def scene(title, *seasons):
    return {s: f"{title.replace(' ', '.')}.S{s:02d}.German.720p.BluRay.x264-SIM" for s in seasons}


def settle(sim, library):
    """Waits for the scans, then until the library's titles stop changing."""
    sim.wait_scans()
    last, since, end = None, time.monotonic(), time.monotonic() + 150
    while time.monotonic() < end:
        rows = shows(sim, library)
        if rows != last:
            last, since = rows, time.monotonic()
        pending = any(r[1] == "pending" for r in rows)
        if rows and time.monotonic() - since > (45 if pending else 12):
            break
        time.sleep(2)
    return last


def shows(sim, library):
    return sim.psql(f"""SELECT i.title, i.status, coalesce(i.year, 0), count(DISTINCT f.id), string_agg(DISTINCT f.season_number::text, ','),
        coalesce(i.poster_path, '') <> '' FROM media_files f JOIN media_items i ON i.content_id = f.content_id
        WHERE f.media_folder_id = {sim.library(library)} AND f.missing_since IS NULL GROUP BY i.content_id, i.title, i.status, i.year, i.poster_path ORDER BY 1, 5""")


def report(sim, label, rows):
    sim.note(f"{label}: {len(rows)} title(s)")
    for title, status, year, files, seasons, poster in rows:
        sim.note(f"  {title} | {status} | year {year} | {files} files | seasons {seasons} | poster {poster}")


def one_matched(rows, title, files):
    return len(rows) == 1 and rows[0][0] == title and rows[0][1] == "matched" and rows[0][3] == str(files)


def setup(sim):
    root = f"{sim.media}/scene"
    show(sim, root, "Harbour Ledger", 2011, 951, scene("Harbour Ledger", 1, 2, 3))
    sim.create_library("Scene TV", "series", root)
    rows = settle(sim, "Scene TV")
    report(sim, "Harbour Ledger 2011, scene season folders", rows)
    sim.expect("three season folders make one matched show", one_matched(rows, "Harbour Ledger", 6))

    root = f"{sim.media}/scene-mixed"
    show(sim, root, "Slate Regatta", 2012, 952, {1: "S01", **scene("Slate Regatta", 2)})
    show(sim, root, "Signal 1999", 1975, 953, {1: "Signal.1999.S01.720p.BluRay.x264-SIM"}, folder="Signal 1999")
    show(sim, root, "Copper Meridian", 2014, 954, scene("Copper Meridian", 1, 2), folder="Copper Meridian (2014)")
    sim.create_library("Mixed TV", "series", root)
    rows = settle(sim, "Mixed TV")
    report(sim, "controls", rows)
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(r)
    sim.expect("S01 beside a scene season folder is one matched show", one_matched(by.get("Slate Regatta", []), "Slate Regatta", 4))
    sim.expect("a number in the title stays in the title", one_matched(by.get("Signal 1999", []), "Signal 1999", 2))
    sim.expect("a bracketed year still works", one_matched(by.get("Copper Meridian", []), "Copper Meridian", 4))

    root = f"{sim.media}/scene-hard"
    show(sim, root, "Amber Junction", 2015, 961, scene("Amber Junction 2015", 1, 2), folder="Amber Junction (2015)")
    show(sim, root, "Velvet Harbour", 2017, 962, scene("Samthafen", 1, 2), folder="Velvet Harbour (2017) {tmdb-99900962}", files="Samthafen")
    show(sim, root, "Hunting Season", 2012, 963, scene("Hunting Season", 1, 2), folder="Hunting Season 2012")
    show(sim, root, "Granite Parade", 2009, 964, scene("Granite Parade", 1, 2), per_episode=True)
    show(sim, f"{root}/Lantern Row", "Lantern Row", 1963, 965, scene("Lantern Row", 1), folder="Lantern Row 1963")
    show(sim, f"{root}/Lantern Row", "Lantern Row", 2005, 966, scene("Lantern Row", 1), folder="Lantern Row 2005")
    show(sim, root, "Cobalt Ferry", 2011, 967, {1: "."}, folder="Cobalt.Ferry.2011.S01.German.720p.BluRay.x264-SIM", files="Cobalt Ferry 2011")
    sim.create_library("Hard TV", "series", root)
    rows = settle(sim, "Hard TV")
    report(sim, "harder layouts", rows)
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(r)
    for what, title in (("a season folder repeating a bracketed year", "Amber Junction"), ("a German season folder under a tagged show folder", "Velvet Harbour"),
                        ("a title ending in a season word", "Hunting Season"), ("one folder per episode in season folders", "Granite Parade")):
        sim.expect(what, one_matched(by.get(title, []), title, 4))
    sim.expect("a dated season pack in the library folder", one_matched(by.get("Cobalt Ferry", []), "Cobalt Ferry", 2))
    remakes = sorted((r[2], r[1], r[3]) for r in by.get("Lantern Row", []))
    sim.expect("two remakes in one franchise folder stay two shows", remakes == [("1963", "matched", "2"), ("2005", "matched", "2")], str(remakes))

    if sim.side == "after":
        upgrade(sim)


def episode(sim, series):
    items = sim.jf("GET", "/Items?userId={user}&recursive=true&includeItemTypes=Episode&fields=Path&limit=500").json()["Items"]
    return sorted((i for i in items if i.get("SeriesName") == series), key=lambda i: (i.get("ParentIndexNumber", 0), i.get("IndexNumber", 0)))


def upgrade(sim):
    """Scans with the old build, then with the new one on the same database."""
    here = os.path.dirname(os.path.abspath(__file__))
    old = f"{sim.work}/old"
    subprocess.run(["python3", os.path.join(here, "..", "..", "harness.py"), "fetch", f"silo-v1-{BASE}", old, "--wait"], check=True)
    subprocess.run(["tar", "-C", old, "--zstd", "-xf", f"{old}/silo.tar.zst"], check=True)
    binary = f"{sim.work}/silo"
    root = f"{sim.media}/scene-upgrade"
    show(sim, root, "Tin Causeway", 2013, 955, scene("Tin Causeway", 1, 2, 3))
    show(sim, root, "Opal Terrace", 2010, 956, scene("Opal Terrace", 1, 2), nfo_in_seasons=True)
    show(sim, root, "Ivory Signal", 2014, 957, scene("Ivory Signal 2014", 1, 2), folder="Ivory Signal (2014)")
    sim.stop()
    shutil.move(binary, f"{binary}.new")
    shutil.copy(f"{old}/silo", binary)
    sim.start()
    sim.create_library("Upgrade TV", "series", root)
    report(sim, "upgrade, old build", settle(sim, "Upgrade TV"))
    old_id = sim.psql("SELECT content_id FROM media_items WHERE title = 'Opal Terrace' AND status = 'matched'")
    watched = episode(sim, "Opal Terrace")
    r = sim.jf("POST", f"/UserPlayedItems/{watched[-1]['Id']}?userId={{user}}") if watched else None
    sim.note(f"old build: Opal Terrace has {len(watched)} episodes, marked the last one watched ({r.status if r else 'no episode'})")
    sim.stop()
    shutil.move(f"{binary}.new", binary)
    sim.start()
    sim.scan("Upgrade TV")
    rows = settle(sim, "Upgrade TV")
    report(sim, "upgrade, new build after one rescan", rows)
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(r)
    sim.expect("shows split by the old build join after a rescan", one_matched(by.get("Tin Causeway", []), "Tin Causeway", 6))
    ivory = by.get("Ivory Signal 2014", []) + by.get("Ivory Signal", [])
    sim.note(f"a show stored under a dated title is called {[r[0] for r in ivory]} after the rescan")
    r = sim.raw("POST", f"/api/v2/libraries/{sim.library('Upgrade TV')}/refresh-metadata", {"mode": "full"})
    title = lambda: [t for t, in sim.psql("SELECT title FROM media_items WHERE title LIKE 'Ivory Signal%'")]
    try:
        sim.wait_for(lambda: title() == ["Ivory Signal"], 90, "the refreshed title", every=3)
    except Exception as e:
        sim.note(f"refresh: {r.status} {r.text[:200]}; {e}")
    sim.expect("a full metadata refresh corrects the dated title", title() == ["Ivory Signal"], str(title()))
    sim.expect("a show matched by the old build stays one matched show", one_matched(by.get("Opal Terrace", []), "Opal Terrace", 4))
    sim.expect("it keeps its ID", sim.psql("SELECT content_id FROM media_items WHERE title = 'Opal Terrace'") == old_id, str(old_id))
    now = episode(sim, "Opal Terrace")
    sim.expect("its watched episode stays watched", [i["UserData"]["Played"] for i in now] == [False, False, False, True], str([i["UserData"]["Played"] for i in now]))
    left = sim.psql("SELECT title, status FROM media_items WHERE title LIKE 'Tin Causeway%'")
    sim.expect("no empty title is left behind", len(left) == 1, str(left))
