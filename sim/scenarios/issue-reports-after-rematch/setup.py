import os
import subprocess
import uuid

from media import art, ffmpeg

TITLE = "The Lantern Ferry"
WORDS = "This is the 2014 drama, but the page describes an old documentary about ferries."
REPLY = "Thanks, I will match it to the right film."


def build(sim):
    """Builds the small metadata plugin in catalogue/, which knows two made-up films."""
    source, binary = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalogue"), os.path.join(sim.work, "catalogue")
    subprocess.run(["go", "build", "-trimpath", "-o", binary, "."], cwd=source, check=True, env={**os.environ, "GOTOOLCHAIN": "auto", "CGO_ENABLED": "0"})
    return binary


def upload(sim, binary):
    """Installs the plugin the way Admin > Plugins > Install from a file does."""
    mark = uuid.uuid4().hex
    with open(binary, "rb") as f:
        body = (f'--{mark}\r\nContent-Disposition: form-data; name="archive"; filename="catalogue"\r\nContent-Type: application/octet-stream\r\n\r\n').encode() + f.read() + f"\r\n--{mark}--\r\n".encode()
    return sim.api("POST", "/api/v2/admin/plugins/uploads", body, headers={"Content-Type": f"multipart/form-data; boundary={mark}"}, timeout=180)


def setup(sim):
    plugin = upload(sim, build(sim))
    sim.note(f"plugin installed: {plugin.get('plugin_id')} {plugin.get('version')}, enabled {plugin.get('enabled')}")

    # An undated file, so the provider's top hit is taken: the 1987 documentary.
    folder = f"{sim.media}/film-club/{TITLE}"
    os.makedirs(folder, exist_ok=True)
    art(folder, TITLE, 640)
    ffmpeg("-f", "lavfi", "-i", "smptebars=s=1280x720:r=1:d=60", "-f", "lavfi", "-i", "sine=frequency=330:duration=60", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "2",
           "-c:a", "aac", "-b:a", "32k", "-shortest", f"{folder}/{TITLE}.mkv")
    levels = []
    for level in sim.api("GET", "/api/v2/libraries/provider-defaults?library_type=movies")["levels"]:
        entries = [{k: e[k] for k in ("plugin_installation_id", "capability_id", "priority", "enabled")} for e in level["entries"] if e.get("local")]
        entries.append({"plugin_installation_id": str(plugin["id"]), "capability_id": "tmdb", "priority": 10, "enabled": True})
        levels.append({"content_level": level["content_level"], "entries": entries})
    sim.api("POST", "/api/v2/libraries", {"name": "Film club", "type": "movies", "paths": [f"{sim.media}/film-club"], "providers": {"levels": levels}, "realtime_monitoring": False, "trailer_kinds": []})
    row = sim.wait_for(lambda: sim.psql(f"SELECT content_id, title, year, status FROM media_items WHERE title = '{TITLE}' AND status = 'matched' AND coalesce(poster_path, '') <> ''"), 120, "the film to be matched")[0]
    sim.expect("the undated file is matched to the 1987 documentary", row[0] == "movie-tmdb-99970001", str(row))
    sim.wait_scans()
    sim.data.update(film=TITLE, wrong=row[0], right="movie-tmdb-99970002", words=WORDS, reply=REPLY)
