"""Issue 7570: finishing a multi-episode file tells Simkl about its first
episode only. Plays such files through the native and the Jellyfin API, with the
published Simkl plugin talking to simkl_stub.py instead of Simkl."""
import json
import os
import subprocess
import time
import uuid

from media import art, ffmpeg, nfo, write

HERE = os.path.dirname(os.path.abspath(__file__))
STUB = "http://127.0.0.1:9911"
SHOW, LENGTH = "Tin Signal", 120
FILES = {"E01E02E03": (1, 3), "E04E05": (4, 5), "E06E07": (6, 7), "E08E09": (8, 9), "E10E11": (10, 11), "E12E13": (12, 13), "E14": (14, 14), "E15E16": (15, 16), "E17E18": (17, 18)}
OFF = ("import_watched_enabled", "import_progress_enabled", "export_watched_enabled", "import_favorites_enabled", "export_favorites_enabled",
       "import_watchlist_enabled", "export_watchlist_enabled", "import_ratings_enabled", "export_ratings_enabled", "sync_dropped_enabled")


def shell(command):
    subprocess.run(["bash", "-euo", "pipefail", "-c", command], check=True, cwd=os.environ["SIM_WORK"])


def start_stub(sim):
    shell("""openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout stub.key -out stub.crt -subj "/CN=sim stub" \
        -addext "subjectAltName=DNS:api.simkl.com" -addext "basicConstraints=critical,CA:TRUE" 2>/dev/null
      sudo cp stub.crt /usr/local/share/ca-certificates/sim-stub.crt && sudo update-ca-certificates > /dev/null
      echo "127.0.0.1 api.simkl.com" | sudo tee -a /etc/hosts > /dev/null""")
    log = open(os.path.join(sim.work, "stub.log"), "ab")
    subprocess.Popen(["sudo", "python3", "-I", os.path.join(HERE, "simkl_stub.py"), f"{sim.work}/stub.crt", f"{sim.work}/stub.key"], stdout=log, stderr=log, start_new_session=True)
    sim.wait_for(lambda: sim.http("GET", "https://api.simkl.com/users/settings").status == 200, 20, "the Simkl stand-in")


def library(sim):
    base = f"{sim.media}/multi/{SHOW} (2020)"
    art(base, SHOW, 810)
    write(f"{base}/tvshow.nfo", nfo("tvshow", SHOW, 2020, 810))
    for n, (codes, (first, _)) in enumerate(FILES.items()):
        stem = f"{base}/Season 01/{SHOW} - S01{codes}"
        os.makedirs(os.path.dirname(stem), exist_ok=True)
        ffmpeg("-f", "lavfi", "-i", f"smptebars=s=1280x720:r=5:d={LENGTH}", "-f", "lavfi", "-i", f"sine=frequency={300 + n}:duration={LENGTH}", "-c:v", "libx264", "-preset", "ultrafast",
               "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "32k", "-movflags", "+faststart", f"{stem}.mp4")
        write(f"{stem}.nfo", f"<episodedetails><title>Part {first}</title><season>1</season><episode>{first}</episode><aired>2020-01-{first:02d}</aired></episodedetails>")
    sim.create_library("Multi", "series", f"{sim.media}/multi")
    linked = lambda: sim.psql(f"SELECT count(*) FROM media_files WHERE file_path LIKE '%{SHOW}%' AND episode_id IS NOT NULL AND duration > 0")[0][0] == str(len(FILES))
    sim.wait_for(linked, 150, "the multi-episode files")
    sim.wait_scans()
    # A metadata provider lists every episode; local files name the first only.
    # Copy the row the server made for E01, with the ID it would compose.
    sim.psql(f"""INSERT INTO episodes SELECT (jsonb_populate_record(e, jsonb_build_object(
            'content_id', regexp_replace(e.content_id, '[0-9]+$', n::text), 'episode_number', n, 'title', 'Part ' || n))).*
        FROM episodes e JOIN media_items mi ON mi.content_id = e.series_id CROSS JOIN generate_series(1, 18) n
        WHERE mi.title = '{SHOW}' AND e.episode_number = 1
        AND NOT EXISTS (SELECT FROM episodes o WHERE o.series_id = e.series_id AND o.season_number = 1 AND o.episode_number = n)""")
    sim.scan("Multi")
    sim.data["episodes"] = {int(n): c for n, c in sim.psql(f"SELECT episode_number, content_id FROM episodes WHERE series_id = '{sim.item(SHOW)}'")}
    sim.note(f"episode IDs: {[sim.data['episodes'][n] for n in (1, 2, 14)]}")
    sim.data["files"] = {int(n): f for n, f in sim.psql(f"SELECT e.episode_number, f.id FROM media_files f JOIN episodes e ON e.content_id = f.episode_id WHERE f.file_path LIKE '%{SHOW}%'")}


def patch(sim, **values):
    etag = sim.raw("GET", "/api/v2/watch-providers/simkl/connection/settings").headers["ETag"]
    sim.api("PATCH", "/api/v2/watch-providers/simkl/connection", values, headers={"If-Match": etag})


def connect(sim):
    repo = next(r["id"] for r in sim.api("GET", "/api/v2/admin/plugins/repositories")["items"] if r["source_kind"] == "silo")
    plugin = sim.api("POST", "/api/v2/admin/plugins/installations", {"repository_id": repo, "plugin_id": "silo.watchprovider.simkl", "version": "0.5.3"}, timeout=180)
    if not plugin["enabled"]:
        sim.api("PUT", f"/api/v2/admin/plugins/installations/{plugin['id']}", {"enabled": True})
    sim.api("PUT", f"/api/v2/admin/plugins/installations/{plugin['id']}/config", {"key": "app", "value": {"client_id": "sim-client"}})
    sim.wait_for(lambda: any(p["key"] == "simkl" for p in sim.api("GET", "/api/v2/watch-providers")["items"]), 90, "the Simkl provider")
    auth = sim.api("POST", "/api/v2/watch-providers/simkl/auth/device-code")
    session = auth.get("auth_session_id") or auth["id"]
    sim.wait_for(lambda: sim.raw("POST", "/api/v2/watch-providers/simkl/auth/poll", {"auth_session_id": session}).status == 200, 60, "the Simkl sign-in", every=2)
    patch(sim, scrobble_enabled=True, **{k: False for k in OFF})
    sim.note(f"Simkl plugin {plugin['version']} from the Silo catalog; 'Scrobble playback' on, 'Send watched changes' off, as in the issue")


class Play:
    """One native play, as a TV app makes it."""

    def __init__(self, sim, first):
        self.sim, self.seq = sim, 0
        self.installation = sim.api("GET", "/api/v2/playback/capabilities")["installation_id"]
        account = sim.state["accounts"]["admin"]
        out = sim.api("POST", "/api/v2/playback/start", {
            "protocol_version": 3, "installation_id": self.installation, "client_features": ["playback_plan_v3"], "file_id": sim.data["files"][first],
            "profile_id": next(iter(account["profiles"].values())), "playback_attempt_id": "sim-" + str(uuid.uuid4()), "quality_preference": "auto",
            "subtitle_fidelity_preference": "compatible", "start_position": 0,
            "client_capabilities": {"video_evidence": "exact", "audio_evidence": "exact", "codecs_video": ["h264"], "codecs_video_hardware": ["h264"], "codecs_audio": ["aac"],
                                    "containers": ["mp4"], "max_resolution": "1080p", "hdr": False,
                                    "video_decode": [{"codec": "h264", "profiles": ["high", "main", "baseline", "constrained baseline"], "levels": [41], "bit_depths": [8], "max_width": 1920,
                                                      "max_height": 1080, "max_frame_rate": 60, "max_bitrate_kbps": 20000, "hardware": True}]},
            "client_playback_context": {
                "protocol_version": 3, "form_factor": "tv", "app_version": "3.0-sim", "output": {"output_context_id": "7"},
                "device": {"platform": "android", "os_version": "15", "manufacturer": "Sim", "model": "Sim TV", "platform_details": {"abis": "arm64-v8a", "sdk_int": "35"}},
                "deliveries": {"original_http": {"enabled": True, "supported_on_device": True, "containers": ["mp4"], "video_codecs": ["h264"], "audio_decode_codecs": ["aac"],
                                                 "audio_passthrough_codecs": [], "features": [], "auth_header_refresh": True, "validated_claims": [], "transformations": [],
                                                 "subtitles": {k: False for k in ("embedded_text", "sidecar_text", "ass_styling", "embedded_bitmap", "sidecar_bitmap", "font_attachments")}}}}})
        if not out.get("session_id"):
            out.pop("server_features", None)
            raise RuntimeError(f"no session: {str(out)[:2000]}")
        self.id = out["session_id"]

    def send(self, method, path, position, **extra):
        self.seq += 1
        return self.sim.api(method, f"/api/v2/playback/{self.id}{path}", {"installation_id": self.installation, "sequence": self.seq, "position": position, "is_paused": False, **extra})

    def finish(self, position=LENGTH - 2):
        self.send("POST", "/progress", position / 2)
        self.send("DELETE", "", position, stop_id=str(uuid.uuid4()))


def jellyfin_play(sim, number, position=LENGTH - 2, encodings_first=False):
    shows = sim.jf("GET", f"/Items?userId={{user}}&recursive=true&includeItemTypes=Series&searchTerm={SHOW.replace(' ', '%20')}").json()["Items"]
    r = sim.jf("GET", f"/Shows/{shows[0]['Id']}/Episodes?userId={{user}}")
    if r.status != 200:
        raise RuntimeError(f"Jellyfin episode list: {r.status} {r.text[:300]}")
    episodes = r.json()["Items"]
    item = next(i["Id"] for i in episodes if i["IndexNumber"] == number)
    info = sim.jf("GET", f"/Items/{item}/PlaybackInfo?userId={{user}}").json()
    play, source = info["PlaySessionId"], info["MediaSources"][0]["Id"]
    sim.jf("GET", f"/Videos/{item}/stream?MediaSourceId={source}&Static=true&PlaySessionId={play}", headers={"Range": "bytes=0-65535"})
    for event, at in (("", 0), ("/Progress", position / 2), ("/Progress", position), ("/Stopped", position)):
        if event == "/Stopped" and encodings_first and sim.jf("DELETE", f"/Videos/ActiveEncodings?PlaySessionId={play}").status != 204:
            raise RuntimeError("Jellyfin ActiveEncodings was refused")
        r = sim.jf("POST", "/Sessions/Playing" + event, {"PlaySessionId": play, "ItemId": item, "MediaSourceId": source, "PositionTicks": int(at * 1e7), "IsPaused": False,
                                                         "CanSeek": True, "PlayMethod": "DirectPlay"})
        if r.status != 204:
            raise RuntimeError(f"Jellyfin {event}: {r.status} {r.text[:300]}")
        time.sleep(1)


def setup(sim):
    start_stub(sim)
    library(sim)
    connect(sim)
    seen = [0]
    stub = lambda: sim.http("GET", STUB + "/__state").json()

    def calls(quiet=7):
        """The calls since the last look, once the plugin has been quiet."""
        count, since = len(stub()["calls"]), time.monotonic()
        while time.monotonic() - since < quiet:
            time.sleep(1)
            if len(stub()["calls"]) != count:
                count, since = len(stub()["calls"]), time.monotonic()
        new = stub()["calls"][seen[0]:]
        seen[0] += len(new)
        return new

    def silo_watched(*numbers):
        ids = {c: n for n, c in sim.data["episodes"].items()}
        rows = sim.psql("SELECT media_item_id FROM user_watch_progress WHERE completed")
        return sorted(ids[i] for (i,) in rows if ids.get(i) in numbers)

    def show(new):
        return ", ".join(f"{c['call'].rsplit('/', 1)[1]} {c['episode']} at {c['progress']}%" + (f" -> {c['answer']}" if c["answer"] != 200 else "") for c in new) or "nothing"

    def step(title, want, silo=None):
        """want: the finished stops in order, as (episode, Simkl's answer). silo: every episode Silo must show watched by now."""
        new = calls()
        stops = [(int(c["episode"][4:]), c["answer"]) for c in new if c["call"] == "/scrobble/stop" and c["progress"] >= 80]
        shows = {json.dumps(c["show"], sort_keys=True) for c in new}
        watched = silo_watched(*range(1, 19))
        ok = stops == want and shows <= {json.dumps({"tmdb": 99900810})} and (silo is None or watched == silo)
        sim.expect(title, ok, f"Simkl got: {show(new)}; shows named: {sorted(shows)}; Silo shows watched: {watched}")

    Play(sim, 1).finish()
    step("finishing E01E02E03 tells Simkl about all three episodes", [(1, 200), (2, 200), (3, 200)], [1, 2, 3])
    Play(sim, 14).finish()
    step("finishing an ordinary file tells Simkl about that episode once", [(14, 200)], [1, 2, 3, 14])

    sim.api("POST", f"/api/v2/watched/{sim.data['episodes'][5]}", {})
    Play(sim, 4).finish()
    step("finishing E04E05 when E05 was already watched in Silo reports E04 only", [(4, 200)], [1, 2, 3, 4, 5, 14])

    half = Play(sim, 6)
    half.finish(LENGTH / 2)
    step("stopping E06E07 halfway marks nothing watched", [], [1, 2, 3, 4, 5, 14])

    jellyfin_play(sim, 8)
    step("finishing E08E09 from a Jellyfin client tells Simkl about both, once each", [(8, 200), (9, 200)], [1, 2, 3, 4, 5, 8, 9, 14])
    jellyfin_play(sim, 11)
    step("opening E11 of E10E11 from a Jellyfin client tells Simkl about both, once each", [(11, 200), (10, 200)])

    jellyfin_play(sim, 17, encodings_first=True)
    step("a Jellyfin client that ends its encoding before it reports the stop: E17 first, then E18", [(17, 200), (18, 200)])

    sim.http("POST", STUB + "/__fail", {"episode": "S01E13"})
    Play(sim, 12).finish()
    ended = time.monotonic()
    step("Simkl is down for E13 when E12E13 finishes: Silo tries both", [(12, 200), (13, 503)])
    sim.http("POST", STUB + "/__fail", {"episode": "S01E15", "status": 429})
    jellyfin_play(sim, 15)
    step("Simkl rate limits the stop of E15 from a Jellyfin client: E16 waits", [(15, 429)])
    ended = time.monotonic()
    sim.http("POST", STUB + "/__fail", {})
    time.sleep(max(0, 170 - (time.monotonic() - ended)))  # the sweep leaves a play alone for two and a half minutes
    sim.restart()
    time.sleep(20)
    step("after a server restart the missed E13 and the held E16 are sent, once", [(13, 200), (16, 200)])
    sim.restart()
    time.sleep(15)
    step("another restart sends nothing more", [])

    sim.note(f"watched on Simkl before any sync: {sorted(stub()['watched'])}")
    history = lambda: sim.psql(f"SELECT e.episode_number, count(*) FROM user_watch_history h JOIN episodes e ON e.content_id = h.media_item_id WHERE h.completed AND e.series_id = '{sim.item(SHOW)}' GROUP BY 1 ORDER BY 1")
    before = history()
    sim.http("POST", STUB + "/__watch", {"episode": "S01E07"})  # only Simkl knows of this one
    patch(sim, import_watched_enabled=True, export_watched_enabled=True)
    sim.api("POST", "/api/v2/watch-providers/simkl/sync")
    run = sim.wait_for(lambda: next((r for r in sim.api("GET", "/api/v2/watch-providers/simkl/sync-runs?limit=1")["items"] if r["status"] not in ("running", "queued", "pending")), None), 120, "the sync run")
    sim.note(f"sync run: {run}")
    synced = calls()
    sent = sorted(int(c["episode"][4:]) for c in synced if c["call"] == "/sync/history")
    sim.note(f"turning 'Send watched changes' on and syncing wrote episodes {sent} to Simkl")
    # E15's own stop is not retried after a rate limit, with or without the change.
    sim.expect("the sync has only E05, marked by hand, and E15 left to send", sent == [5, 15], str(sent))
    added = [row for row in history() if row not in before]
    sim.expect("the import ran: Silo read Simkl's list and now has E07, watched only there", any(c["call"].startswith("read") for c in synced) and ["7", "1"] in added, f"run {run['status']}")
    # Silo keeps no history row for E11, which a Jellyfin client opened as the later episode of its file.
    sim.expect("apart from E11, which Silo had no play of, the import adds no play", added == [["7", "1"], ["11", "1"]], f"{before} then {history()}")
    sim.note(f"watched on Simkl at the end: {sorted(stub()['watched'])}")
    sim.expect("the server logged no errors", not sim.log_lines("level=ERROR"), " / ".join(l[:300] for l in sim.log_lines("level=ERROR")[:3]))
