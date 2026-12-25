from datetime import datetime, timedelta, timezone

# First episode of each show, watched this many days ago.
WATCHED = {"Harbour Semaphore": 400, "The Quiet Foundry": 20}


def setup(sim):
    """casey watched the first episode of one show 400 days ago and of another 20 days ago."""
    version = sim.api("GET", "/api/v2/admin/jellyfin-compat/status").get("installed_version")
    sim.note(f"Jellyfin Web {version}, as Silo installs it")
    now = datetime.now(timezone.utc)
    # The same "recently added" rows on both sides, whatever order the scan took.
    sim.psql("UPDATE media_items m SET created_at = r.at FROM (SELECT content_id, timestamptz '2026-01-01' + row_number() OVER (ORDER BY md5(title)) * interval '1 hour' AS at FROM media_items) r WHERE r.content_id = m.content_id")
    sim.psql("UPDATE media_item_libraries l SET first_seen_at = m.created_at FROM media_items m WHERE m.content_id = l.content_id")
    shows = {s["Name"]: s["Id"] for s in sim.jf("GET", "/Items?userId={user}&recursive=true&includeItemTypes=Series", user="casey").json()["Items"]}
    for show, days in WATCHED.items():
        episodes = sim.jf("GET", f"/Shows/{shows[show]}/Episodes?userId={{user}}", user="casey").json()["Items"]
        r = sim.jf("POST", f"/UserPlayedItems/{episodes[0]['Id']}?userId={{user}}", user="casey")
        # What the row holds once that many days have passed.
        sim.psql(f"UPDATE user_watch_progress SET updated_at = now() - interval '{days} days', event_at = now() - interval '{days} days'"
                 f" WHERE media_item_id IN (SELECT e.content_id FROM episodes e WHERE e.series_id = '{sim.item(show)}')")
        sim.note(f"{show}: {episodes[0]['Name']} marked watched ({r.status}) and its date moved back {days} days in the database")
    for title, played, days in sim.psql(
            "SELECT s.title, p.completed, round(extract(epoch FROM now() - p.updated_at) / 86400) FROM user_watch_progress p"
            " JOIN episodes e ON e.content_id = p.media_item_id JOIN media_items s ON s.content_id = e.series_id ORDER BY 1"):
        sim.note(f"stored: {title}, completed {played}, last watched {days} days ago")

    def next_up(**query):
        r = sim.jf("GET", "/Shows/NextUp?userId={user}" + "".join(f"&{k}={v}" for k, v in query.items()), user="casey")
        return sorted(f"{i['SeriesName']} S{i['ParentIndexNumber']}E{i['IndexNumber']}" for i in r.json()["Items"])

    cutoff = now - timedelta(days=365)
    sim.note(f"API, no cutoff: {next_up()}")
    sim.note(f"API, cutoff 365 days ago as a full timestamp: {next_up(nextUpDateCutoff=cutoff.strftime('%Y-%m-%dT%H:%M:%SZ'))}")
    sim.note(f"API, the same cutoff as a date alone: {next_up(nextUpDateCutoff=cutoff.strftime('%Y-%m-%d'))}")
    sim.note(f"API, an unreadable cutoff: {next_up(nextUpDateCutoff='soon')}")
