"""Replay release replacements on one disposable, local-metadata-only Silo server."""
import os
from pathlib import Path
import subprocess

import seed
from media import art, ffmpeg, nfo, write
from simkit import Sim

layouts = {"Blue Orchard": ["01-E03"], "Copper Shore": ["01", "02", "03"], "Golden Vale": ["01", "02-E03"]}
control = "Silver Kite"
sim = Sim()
root = Path(sim.media) / "shows"
gap = os.environ["SCHEDULE"] == "gap"


def episode(show, number, release):
    folder = root / f"{show} (2020)" / "Season 01"
    folder.mkdir(parents=True, exist_ok=True)
    stem = folder / f"{show} - S01E{number} - {release}"
    ffmpeg("-f", "lavfi", "-i", f"smptebars=s={'640x360' if release == 'Original' else '854x480'}:r=1:d=75",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-metadata", f"title={stem.name}", str(stem) + ".mkv")
    write(str(stem) + ".nfo", f"<episodedetails><title>{show} {number[:2]}</title><season>1</season><episode>{int(number[:2])}</episode><aired>2020-01-{number[:2]}</aired></episodedetails>")
    os.utime(str(stem) + ".mkv", (1700000000 if release == "Original" else 1800000000,) * 2)
    return Path(str(stem) + ".mkv")


def scan():
    status, _ = sim.scan("Shows", timeout=150)
    if status != "completed":
        raise RuntimeError(f"scan: {status}")


def count(table):
    return int(sim.psql(f"SELECT count(*) FROM {table}")[0][0])


def rows():
    return sim.psql("""SELECT mi.title, e.episode_number, el.first_seen_at::date, mi.latest_episode_added_at::date
                      FROM episode_libraries el JOIN episodes e ON e.content_id = el.episode_id
                      JOIN media_items mi ON mi.content_id = e.series_id ORDER BY 1,2""")


def run():
    old = []
    sim.note(f"{sim.side} build {sim.sha}, separate removal scan: {gap}")
    for i, show in enumerate([*layouts, control]):
        base = root / f"{show} (2020)"
        art(str(base), show, 800 + i)
        write(str(base / "tvshow.nfo"), nfo("tvshow", show, 2020, 800 + i))
        if show == control:
            episode(show, "01", "Original")
        else:
            old.append(episode(show, "01-E03", "Original"))
            episode(show, "04", "Original")
    seed.up(sim)
    folder = sim.create_library("Shows", "series", str(root))
    sim.wait_for(lambda: count("media_files WHERE episode_id IS NOT NULL") == 7, 150, "seven linked original files")
    sim.wait_scans()
    # Local NFO metadata can omit later episodes with no direct file. Supply
    # their episode records only. The server owns membership creation.
    sim.psql("""INSERT INTO episodes(content_id,series_id,season_number,episode_number,title)
        SELECT mi.content_id || '-fixture-' || n, mi.content_id, 1, n, mi.title || ' 0' || n
        FROM media_items mi CROSS JOIN generate_series(2,3) n
        WHERE mi.type='series' AND mi.title <> 'Silver Kite'
        AND NOT EXISTS(SELECT FROM episodes e WHERE e.series_id=mi.content_id AND e.season_number=1 AND e.episode_number=n)""")
    scan()
    sim.wait_for(lambda: count("episode_libraries") == 13, 40, "the original spans")
    # These are the last writes to catalog data by the fixture. Set three
    # distinct historical dates per span and one more recent comparison title.
    sim.psql("""UPDATE episode_libraries el SET first_seen_at =
          CASE WHEN mi.title='Silver Kite' THEN timestamptz '2026-11-20 00:00Z'
               ELSE timestamptz '2026-10-01 00:00Z' + (CASE mi.title WHEN 'Blue Orchard' THEN 0 WHEN 'Copper Shore' THEN 5 ELSE 10 END
                 + CASE WHEN e.episode_number=4 THEN 0 ELSE e.episode_number END) * interval '1 day' END
          FROM episodes e JOIN media_items mi ON mi.content_id=e.series_id WHERE e.content_id=el.episode_id;
        UPDATE media_files mf SET created_at=el.first_seen_at FROM episode_libraries el WHERE el.episode_id=mf.episode_id;
        UPDATE media_item_libraries mil SET first_seen_at=(SELECT min(el.first_seen_at) FROM episodes e JOIN episode_libraries el ON el.episode_id=e.content_id WHERE e.series_id=mil.content_id);
        UPDATE media_items mi SET latest_episode_added_at=(SELECT max(el.first_seen_at) FROM episodes e JOIN episode_libraries el ON el.episode_id=e.content_id WHERE e.series_id=mi.content_id)""")
    initial = rows()
    sim.note(f"Original dates (show, episode, added, latest): {initial}")
    for path in old:
        path.rename(Path(sim.work) / path.name)
    if gap:
        scan()
        sim.note(f"While absent: {rows()}")
        if len(rows()) != 4:
            raise RuntimeError("old memberships were not removed")
    for show, files in layouts.items():
        for number in files:
            episode(show, number, "Upgrade")
    scan()
    # Check that Silo actually created new rows instead of reusing the original ones.
    sim.wait_for(lambda: count("media_files WHERE file_path LIKE '%Upgrade.mkv' AND episode_id IS NOT NULL AND missing_since IS NULL") == 6,
                 90, "six linked replacements")
    if count("media_files WHERE file_path LIKE '%Original.mkv' AND missing_since IS NOT NULL") != 3:
        raise RuntimeError("expected three missing original files")
    sim.wait_for(lambda: count("episode_libraries") == 13, 90, "replacement memberships")
    first_scan = rows()
    sim.note(f"After one scan (three missing originals and six linked new files): {first_scan}")
    scan()
    final = rows()
    sim.note(f"After replacement and another scan: {final}")
    changes = [f"{a[0]} E{a[1]}" for a,b in zip(initial, final, strict=True) if a[:3] != b[:3]]
    sim.note(f"Episodes with changed dates: {changes}")
    for kind, sort in [("series", "latest_episode_added"), ("episode", "added_at")]:
        query = f"/api/v2/catalog?library_id={folder}&type={kind}&sort=-{sort}"
        cards = sim.api("GET", query)["items"]
        titles = [c["title"] if kind=="series" else f"{c.get('series_title', c['title'])} E{c.get('episode_number')}" for c in cards]
        sim.note(f"{query} order: {titles}")
        sim.note(f"{kind} added_at in that order: {[c.get('added_at') for c in cards]}")
        if sim.side == "after" and not titles[0].startswith(control):
            raise RuntimeError("The most recent title is out of order")
    sim.save()
    subprocess.run(["node", "sim/capture.mjs"], check=True)
    if gap and sim.side == "before" and changes != [f"{show} E{n}" for show in layouts for n in (2,3)]:
        raise RuntimeError("Did not reproduce the known resets")
    if sim.side == "after" and (first_scan != initial or final != initial):
        raise RuntimeError("Unexpected change in episode or series dates")


try:
    run()
except Exception:
    if sim.alive():
        sim.note(f"Catalog status: {sim.psql('SELECT title, status FROM media_items ORDER BY title')}")
        sim.note(f"Memberships: {rows()}")
        sim.note(f"File numbers: {sim.psql('SELECT episode_number,multi_episode_start,multi_episode_end,episode_id IS NOT NULL,missing_since IS NULL FROM media_files ORDER BY 1,2')}")
    raise
finally:
    sim.stop()
