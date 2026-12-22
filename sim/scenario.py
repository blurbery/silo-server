#!/usr/bin/env python3
"""Switches audio tracks mid-play through Silo's Jellyfin-compatible API (stdlib only).

Plays a synthetic film (see make_media.py) as a Jellyfin client does:
PlaybackInfo, the HLS playlists, segments in order, and progress reports. An
audio switch is a progress report naming another AudioStreamIndex. Every
downloaded segment is decoded to read the tone of its audio and the frame
number of its first picture.
"""
import argparse
import hashlib
import json
import math
import os
import re
import secrets
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

FPS = 25
ENGLISH, FRENCH = 1, 2  # Jellyfin stream indexes; 0 is the video
TONES = {440: "English", 1000: "French"}
TICKS = 10_000_000


def http(method, url, body=None, headers=None, timeout=60):
    data, hdrs = None, {"Accept": "*/*", "User-Agent": "sim-audio-switch"}
    hdrs.update(headers or {})
    if body is not None:
        data = json.dumps(body).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
        return 0, str(e).encode()


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def goertzel(samples, freq, rate):
    k = 2 * math.cos(2 * math.pi * freq / rate)
    a = b = 0.0
    for x in samples:
        a, b = x + k * a - b, a
    return a * a + b * b - k * a * b


def tone_of(samples, rate):
    power = {f: goertzel(samples, f, rate) for f in TONES}
    best = max(power, key=power.get)
    other = min(power, key=power.get)
    if power[best] < 1e6 or power[best] < 20 * max(power[other], 1):
        return "unclear"
    return TONES[best]


def inspect(data, init=b""):
    """Reads a segment's language, first picture and timestamps by decoding it."""
    with tempfile.NamedTemporaryFile(suffix=".seg") as f:
        f.write(init + data)
        f.flush()
        rate = 8000
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"],
                             capture_output=True).stdout
        samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[:len(pcm) // 2 * 2])
        window = rate // 5
        tones = [tone_of(samples[i:i + window], rate) for i in range(0, len(samples) - window + 1, window)]
        inner = [t for t in tones if t != "unclear"]
        language = "+".join(sorted(set(inner))) or "unreadable"
        strip = subprocess.run(["ffmpeg", "-v", "error", "-i", f.name, "-map", "0:v:0", "-frames:v", "1",
                                "-vf", "scale=1920:1080,crop=960:60:0:0,scale=16:1:flags=area,format=gray", "-f", "rawvideo", "-"],
                               capture_output=True).stdout
        frame = sum(1 << (15 - i) for i, v in enumerate(strip[:16]) if v > 125) if len(strip) >= 16 else None
        probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", f.name],
                               capture_output=True, text=True).stdout
        pts = sorted(float(x.strip(",")) for x in probe.split() if re.match(r"^-?[\d.]+,?$", x))
    return {"language": language, "film_position": None if frame is None else round(frame / FPS, 2),
            "pts": round(pts[0], 2) if pts else None, "pictures": len(pts)}


class Play:
    def __init__(self, sim, copy):
        self.sim, self.copy = sim, copy
        profile = {
            "MaxStreamingBitrate": 120_000_000,
            "DirectPlayProfiles": [],
            "TranscodingProfiles": [{"Type": "Video", "Container": "ts", "Protocol": "hls", "Context": "Streaming",
                                     "VideoCodec": "h264", "AudioCodec": "aac", "MaxAudioChannels": "2"}],
        }
        status, body = sim.jf("POST", f"/Items/{sim.item}/PlaybackInfo?UserId={sim.user}", {
            "UserId": sim.user, "AudioStreamIndex": ENGLISH, "DeviceProfile": profile,
            "MaxStreamingBitrate": 120_000_000, "AllowVideoStreamCopy": copy, "EnableDirectPlay": False,
        })
        info = json.loads(body)
        if status != 200 or not info.get("MediaSources") or not info["MediaSources"][0].get("TranscodingUrl"):
            sys.exit(f"PlaybackInfo: {status} {body[:2000]}")
        self.id, self.source = info["PlaySessionId"], info["MediaSources"][0]
        url = sim.jellyfin + self.source["TranscodingUrl"]
        master = self.text(url)
        # An encoded stream answers the master URL with its media playlist.
        self.playlist_url = url
        if "#EXTINF" not in master:
            variant = next(l for l in master.splitlines() if l and not l.startswith("#"))
            self.playlist_url = urllib.parse.urljoin(url, variant)
        self.load()
        self.report("Playing", 0, ENGLISH)

    def text(self, url):
        status, body = self.sim.jf("GET", url)
        if status != 200:
            raise RuntimeError(f"GET playlist: {status} {body[:300]}")
        return body.decode()

    def load(self):
        """Lists the playlist's segments with the start time each is promised at."""
        text = self.text(self.playlist_url)
        self.segments, start, self.init, dur = {}, 0.0, b"", 0.0
        for line in text.splitlines():
            if line.startswith("#EXT-X-MAP"):
                uri = re.search(r'URI="([^"]+)"', line)[1]
                self.init = self.sim.jf("GET", urllib.parse.urljoin(self.playlist_url, uri))[1]
            elif line.startswith("#EXTINF"):
                dur = float(line.split(":")[1].split(",")[0])
            elif line and not line.startswith("#"):
                # A source-aligned playlist may stand in for time before its first segment.
                if m := re.search(r"seg_(\d+)", line):
                    self.segments[int(m[1])] = (round(start, 2), urllib.parse.urljoin(self.playlist_url, line))
                start += dur
        self.ended = "#EXT-X-ENDLIST" in text

    def report(self, kind, position, audio=None, timeout=60):
        path = {"Playing": "/Sessions/Playing", "Progress": "/Sessions/Playing/Progress", "Stopped": "/Sessions/Playing/Stopped"}[kind]
        body = {"ItemId": self.sim.item, "MediaSourceId": self.source["Id"], "PlaySessionId": self.id,
                "PositionTicks": int(position * TICKS), "IsPaused": False, "CanSeek": True, "PlayMethod": "Transcode"}
        if audio is not None:
            body["AudioStreamIndex"] = audio
        return self.sim.jf("POST", path, body, timeout=timeout)[0]

    def fetch(self, n, timeout=60):
        start, url = self.segments[n]
        began = time.monotonic()
        status, body = self.sim.jf("GET", url, timeout=timeout)
        took = round((time.monotonic() - began) * 1000)
        return {"segment": n, "playlist_start": start, "status": status, "ms": took, "body": body}

    def finish(self, got):
        """Decodes a fetched segment; kept apart from fetching, which must stay quick."""
        body = got.pop("body")
        if got["status"] == 200:
            got["sha"] = hashlib.sha256(body).hexdigest()[:12]
            got.update(inspect(body, self.init))
        else:
            got["error"] = body.decode("utf-8", "replace")[:200]
        return got

    def fetch_all(self, numbers):
        return [self.finish(g) for g in [self.fetch(n) for n in numbers if n in self.segments]]


class Sim:
    def __init__(self, args):
        self.args = args
        self.api, self.jellyfin = args.api.rstrip("/"), args.jellyfin.rstrip("/")
        self.token = ""

    def jf(self, method, path, body=None, timeout=60):
        auth = f'MediaBrowser Client="Sim Player", Device="Sim", DeviceId="sim-1", Version="1.0.0"'
        if self.token:
            auth += f', Token="{self.token}"'
        url = path if path.startswith("http") else self.jellyfin + path
        return http(method, url, body, {"Authorization": auth, "X-Emby-Authorization": auth}, timeout)

    def restarts(self, offset):
        """The FFmpeg starts and restarts logged since offset, as (kind, audio track, seek, first segment)."""
        with open(self.args.silo_log, errors="replace") as f:
            f.seek(offset)
            out = []
            for line in f:
                m = re.search(r"playback: ffmpeg (restart cmd|cmd): (.*)", line)
                if m:
                    seek = re.search(r" -ss (\S+)", m[2])
                    first = re.search(r" -start_number (\S+)", m[2])
                    tracks = re.findall(r"-map 0:a:(\d+)", m[2]) or re.findall(r"-map 0:(\d+)", m[2])[1:]
                    out.append({"kind": "restart" if "restart" in m[1] else "start", "audio_track": tracks,
                                "seek": seek and seek[1], "first_segment": first and first[1]})
            return out

    def log_offset(self):
        return os.path.getsize(self.args.silo_log)

    def setup(self):
        deadline = time.monotonic() + 300
        while http("GET", self.api + "/api/v1/health")[0] != 200:
            if time.monotonic() > deadline:
                sys.exit("server never became healthy")
            time.sleep(1)
        password = "Sim-" + secrets.token_hex(10) + "-Aa9!"
        device = {"X-Silo-Device-Id": str(uuid.uuid4()), "X-Silo-Device-Name": "sim"}
        status, body = http("POST", self.api + "/api/v2/auth/setup", {
            "username": "admin", "email": "admin@example.test", "password": password,
            "create_default_profile": True, "default_profile_name": "admin"}, device)
        if not 200 <= status < 300:
            sys.exit(f"setup: {status} {body[:500]}")
        bearer = {"Authorization": "Bearer " + json.loads(body)["access_token"]}
        status, body = http("POST", self.api + "/api/v2/libraries", {
            "name": "Films", "type": "movies", "paths": [self.args.media], "realtime_monitoring": False, "trailer_kinds": []}, bearer)
        if not 200 <= status < 300:
            sys.exit(f"library: {status} {body[:500]}")
        time.sleep(3)
        http("POST", self.api + "/api/v2/admin/tasks/scan_libraries/run", headers=bearer)
        status, body = self.jf("POST", "/Users/AuthenticateByName", {"Username": "admin", "Pw": password})
        if status != 200:
            sys.exit(f"jellyfin sign-in: {status} {body[:500]}")
        login = json.loads(body)
        self.token, self.user = login["AccessToken"], login["User"]["Id"]
        deadline = time.monotonic() + 240
        while True:
            status, body = self.jf("GET", f"/Users/{self.user}/Items?IncludeItemTypes=Movie&Recursive=true&Fields=MediaSources,MediaStreams")
            items = json.loads(body).get("Items") or [] if status == 200 else []
            if items:
                streams = (items[0].get("MediaSources") or [{}])[0].get("MediaStreams") or []
                if len([s for s in streams if s["Type"] == "Audio"]) == 2:
                    self.item = items[0]["Id"]
                    log("film ready: " + ", ".join(f'{s["Index"]}={s["Type"]}/{s.get("Codec")}/{s.get("Language")}' for s in streams))
                    return
            if time.monotonic() > deadline:
                sys.exit(f"film never appeared: {status} {body[:1500]}")
            time.sleep(2)

    # Scenarios ---------------------------------------------------------------

    def switch(self, copy, position=61.3):
        """Plays to position with 30 s buffered, switches to French, then refills
        the buffer from the position and seeks back into what was played."""
        offset = self.log_offset()
        play = Play(self, copy)
        at = max(n for n, (s, _) in play.segments.items() if s <= position) if play.segments else 0
        first = play.fetch_all(range(0, at + 16))
        play.report("Progress", position, ENGLISH)
        # What the client already holds; the server has encoded further ahead.
        time.sleep(3)
        play.load()
        at = max(n for n, (s, _) in play.segments.items() if s <= position)
        began = time.monotonic()
        status = play.report("Progress", position, FRENCH)
        took = round((time.monotonic() - began) * 1000)
        ahead = play.fetch_all(range(at, at + 16))
        behind = play.fetch_all(range(at - 10, at))
        settled = play.fetch_all(range(at, at + 16))
        done = {"position": position, "segment_at_position": at, "switch_status": status, "switch_ms": took,
                "before_switch": first, "ahead": ahead, "behind": behind, "ahead_again": settled, "after_reload": []}
        # The playlist a client that asks for it again would get.
        play.load()
        numbers = sorted(play.segments)
        now = max([n for n in numbers if play.segments[n][0] <= position] or numbers[:1], default=None)
        if now is not None:
            done["after_reload"] = play.fetch_all(range(now, now + 6))
        play.report("Stopped", position)
        time.sleep(1)
        done["ffmpeg"] = self.restarts(offset)
        return done

    def seek(self):
        """Seeks far ahead and back on one track: the segments made earlier must
        be served again, unchanged, without another FFmpeg."""
        offset = self.log_offset()
        play = Play(self, False)
        first = play.fetch_all(range(0, 12))
        far = play.fetch_all(range(130, 134))
        runs = len(self.restarts(offset))
        back = play.fetch_all(range(2, 12))
        after = len(self.restarts(offset))
        play.report("Stopped", 10)
        time.sleep(1)
        same = sum(a["sha"] == b["sha"] for a, b in zip(first[2:], back))
        return {"first": first, "far": far, "back": back, "unchanged_on_return": same, "ffmpeg_runs_before_return": runs,
                "ffmpeg_runs_after_return": after, "ffmpeg": self.restarts(offset)}

    def race(self, trials):
        """Switches track while a jump far ahead is still restarting FFmpeg."""
        out = []
        for i in range(trials):
            offset = self.log_offset()
            play = Play(self, False)
            for n in range(0, 3):
                play.fetch(n)
            delay = (i % 20) * 4 / 1000
            jump = threading.Thread(target=lambda: play.fetch(100 + i % 5, timeout=20))
            jump.start()
            time.sleep(delay)
            status = play.report("Progress", 201.3, FRENCH)
            got = [play.finish(play.fetch(n, timeout=20)) for n in (100, 101, 102)]
            jump.join()
            time.sleep(0.5)
            later = []
            if any(g["status"] != 200 for g in got):
                # Does the stream recover while the client keeps reporting?
                for wait in (5, 15):
                    time.sleep(wait)
                    play.report("Progress", 201.3, FRENCH)
                    later.append(play.fetch(100, timeout=20)["status"])
            runs = self.restarts(offset)
            play.report("Stopped", 201)
            row = {"trial": i, "delay_ms": round(delay * 1000), "switch_status": status, "ffmpeg": runs, "status_after_5s_and_20s": later,
                   "segments": [{k: g.get(k) for k in ("segment", "status", "language", "error")} for g in got]}
            row["served_french"] = all(g["status"] == 200 and g["language"] == "French" for g in got)
            out.append(row)
            log(f"race {i}: delay={row['delay_ms']}ms {[(g['status'], g.get('language')) for g in got]} runs={[(r['kind'], r['audio_track'], r['first_segment']) for r in runs]}")
        return out


def describe(rows):
    lines = ["segment  playlist start  film position  timestamp  audio      served"]
    for r in rows:
        if r["status"] != 200:
            lines.append(f"{r['segment']:>7}  {r['playlist_start']:>13.2f}s  HTTP {r['status']} {r.get('error', '')}")
            continue
        lines.append(f"{r['segment']:>7}  {r['playlist_start']:>13.2f}s  {r['film_position']:>12.2f}s  {r['pts']:>9.2f}  {r['language']:<9}  {r['ms']} ms")
    return "\n".join(lines)


def tally(rows):
    langs = {}
    for r in rows:
        key = r.get("language") if r["status"] == 200 else f"HTTP {r['status']}"
        langs[key] = langs.get(key, 0) + 1
    off = [round(r["film_position"] - r["playlist_start"], 2) for r in rows if r["status"] == 200 and r["film_position"] is not None]
    return f"{langs}; film position minus playlist start: {min(off, default=None)} to {max(off, default=None)} s"


def main():
    p = argparse.ArgumentParser()
    for name in ("api", "jellyfin", "media", "silo-log", "rev", "sha", "out"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--race-trials", type=int, default=40)
    args = p.parse_args()
    os.makedirs(args.out, exist_ok=True)
    sim = Sim(args)
    sim.setup()
    results = {"rev": args.rev, "sha": args.sha}

    def save():
        with open(os.path.join(args.out, "results.json"), "w") as f:
            json.dump(results, f, indent=1)

    parts = [f"## {args.rev} ({args.sha})"]
    for name, title, run in (
        ("encoded_switch", "Encoded stream, switch English to French at 61.3 s", lambda: sim.switch(False)),
        ("copied_switch", "Copied video, same switch", lambda: sim.switch(True)),
    ):
        log(name)
        try:
            r = results[name] = run()
        except Exception as e:  # keep the other scenarios
            results[name] = {"failed": repr(e)[:500]}
            parts.append(f"### {title}\nfailed: {repr(e)[:500]}")
            save()
            continue
        save()
        parts.append(f"### {title}\nThe report returned {r['switch_status']} after {r['switch_ms']} ms.")
        for key, label in (("before_switch", "Before the switch"), ("ahead", "Buffer refill, right after the switch"),
                           ("behind", "Seek back"), ("ahead_again", "The first range again"), ("after_reload", "From the position in a freshly loaded playlist")):
            parts.append(f"{label}: {tally(r[key])}\n```\n{describe(r[key][-16:])}\n```")
        parts.append(f"FFmpeg runs: `{json.dumps(r['ffmpeg'])}`")
    log("seek")
    r = results["seek"] = sim.seek()
    save()
    parts.append(f"### Encoded stream, seek ahead and back on one track\n{r['unchanged_on_return']} of {len(r['back'])} segments byte-identical on return; "
                 f"FFmpeg runs {r['ffmpeg_runs_before_return']} before the return, {r['ffmpeg_runs_after_return']} after.\n```\n{describe(r['back'])}\n```")
    log("race")
    r = results["race"] = sim.race(args.race_trials)
    save()
    bad = [t for t in r if not t["served_french"]]
    parts.append(f"### Switch during a jump ahead\n{len(r) - len(bad)} of {len(r)} trials served French at the new position.\n```\n" +
                 "\n".join(json.dumps({k: t[k] for k in ("trial", "delay_ms", "switch_status", "segments", "status_after_5s_and_20s")}) for t in bad[:12]) + "\n```")
    with open(os.path.join(args.out, "summary.md"), "w") as f:
        f.write("\n\n".join(parts) + "\n")
    print("\n\n".join(parts))


main()
