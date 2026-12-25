import os
from datetime import datetime, timedelta, timezone

from media import art, ffmpeg, nfo, write

TITLE, YEAR, SEED, RUNTIME = "The Salt Road Survey", 2020, 920, 6000


def setup(sim):
    """A 100-minute film, a Jellyfin webhook connection for casey, and one stop at an hour."""
    folder = f"{sim.media}/movies/{TITLE} ({YEAR})"
    os.makedirs(folder, exist_ok=True)
    write(f"{folder}/movie.nfo", nfo("movie", TITLE, YEAR, SEED))
    art(folder, TITLE, SEED)
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s=640x360:r=1:d={RUNTIME}", "-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=22050:duration={RUNTIME}",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "2", "-c:a", "aac", "-b:a", "32k", f"{folder}/{TITLE} ({YEAR}).mkv")
    sim.scan("Movies", folder)
    item = sim.wait_for(lambda: sim.psql(f"SELECT content_id FROM media_items WHERE title = '{TITLE}' AND status <> 'pending' AND coalesce(poster_path, '') <> ''"), 120, "the film")[0][0]

    # The same requests Settings > Webhook Sync makes for a new connection and its profile mapping.
    profile = sim.state["accounts"]["casey"]["profiles"]["Casey"]
    made = sim.api("POST", "/api/v2/webhook-sync/connections", {"provider": "jellyfin", "server_name": "Living room Jellyfin", "default_profile_id": profile}, "casey")
    connection = made["connection"]["id"]
    current = sim.raw("GET", f"/api/v2/webhook-sync/connections/{connection}/profile-mappings", user="casey")
    sim.api("PUT", f"/api/v2/webhook-sync/connections/{connection}/profile-mappings",
            {"mappings": [{"external_user_id": "b7c1f0a2d4e64c0f9a1b2c3d4e5f6071", "external_user_name": "casey", "silo_profile_id": profile}]}, "casey",
            headers={"If-Match": current.headers["ETag"]} if current.headers.get("ETag") else None)
    sim.data.update(item=item, title=TITLE, connection=connection, webhook=made["webhook_url"], profile=profile)

    # What the template Silo gives for Jellyfin's Webhook plugin renders to.
    sim.data["payload"] = {
        "provider": "jellyfin", "notification_type": "PlaybackStop", "timestamp": "", "server_name": "Living room Jellyfin",
        "user": {"id": "b7c1f0a2d4e64c0f9a1b2c3d4e5f6071", "name": "casey"},
        "item": {"id": "5d1e9f3c7a8b4e2f8c6d0a1b2c3d4e5f", "type": "Movie", "name": TITLE, "series_name": "", "year": YEAR, "season_number": 0, "episode_number": 0,
                 "runtime_ticks": RUNTIME * 10_000_000, "provider_ids": {"imdb": "", "tmdb": str(99900000 + SEED), "tvdb": ""}},
        "playback": {"position_ticks": 0, "played_to_completion": False, "runtime_ticks": RUNTIME * 10_000_000},
        "user_data": {"save_reason": "", "played": None}}
    payload = {**sim.data["payload"], "timestamp": (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%f0Z"),
               "playback": {**sim.data["payload"]["playback"], "position_ticks": 3600 * 10_000_000}}
    r = sim.http("POST", sim.silo_url + made["webhook_url"] if made["webhook_url"].startswith("/") else made["webhook_url"], payload)
    where = sim.psql(f"SELECT position_seconds, duration_seconds, completed FROM user_watch_progress WHERE media_item_id = '{item}'")
    sim.note(f"Jellyfin PlaybackStop at 1:00:00 of 1:40:00: HTTP {r.status}; saved progress (position, duration, completed) {where}")
    sim.expect("a stop at an hour is applied", len(where) == 1 and float(where[0][0]) == 3600)
