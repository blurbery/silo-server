"""Adversarial checks for playback reports sent under a second PlaybackInfo's PlaySessionId (#7540).

Every case has its own account, so cases run side by side and never share state."""
import subprocess
import time
import traceback
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from simkit import JELLYFIN

TITLE = "The Long Tramway"
TICKS = 10_000_000


class Case:
    """One account, its labels for ids, and its checks (written out in order at the end)."""

    def __init__(self, sim, key, user):
        self.sim, self.key, self.user, self.lines, self.names, self.ups = sim, key, user, [], {}, {}
        self.uid = sim.psql(f"SELECT id FROM users WHERE username = '{user}'")[0][0]
        self.began = time.monotonic()

    def note(self, text):
        self.lines.append(("note", f"{self.key} +{time.monotonic() - self.began:.0f}s {text}", None, ""))

    def expect(self, what, ok, detail=""):
        self.lines.append(("expect", f"{self.key}: {what}", bool(ok), detail))
        return bool(ok)

    def flush(self):
        for kind, text, ok, detail in self.lines:
            self.sim.note(text) if kind == "note" else self.sim.expect(text, ok, detail)

    # Server state ---------------------------------------------------------------

    def plays(self):
        """Compat rows: label -> (upstream, method, alias label, terminal, audio index)."""
        rows = {}
        for pid, up, method, alias, terminal, audio in self.sim.psql(
                "SELECT id, coalesce(data->>'UpstreamSessionID', ''), coalesce(data->>'UpstreamPlayMethod', ''), coalesce(data->>'ClientPlaySessionID', ''),"
                " coalesce(data->>'Terminal', 'false'), coalesce(data->'MediaSources'->0->>'SelectedAudioStreamIndex', '')"
                " FROM jellycompat_playback_sessions WHERE compat_token IN (" + ",".join(f"$t${t}$t$" for t in self.tokens()) + ")"):
            name = self.names.get(pid, "unlabelled")
            if up:
                self.ups.setdefault(up, name)
            rows[name] = (up, method, self.names.get(alias, "other" if alias else ""), terminal == "true", audio)
        return rows

    def tokens(self):
        return {d.token for d in self.devices} or {"none"}

    devices = ()

    def live(self):
        """Live admin sessions: label of the play -> position."""
        self.plays()
        return {self.ups.get(s, "unknown"): float(p) for s, p in self.sim.psql(
            f"SELECT session_id, position_seconds FROM playback_sessions_sync WHERE user_id = {self.uid} ORDER BY started_at")}

    def progress(self):
        rows = self.sim.psql(f"SELECT position_seconds, completed FROM user_watch_progress WHERE user_id = {self.uid}")
        return float(rows[0][0]) if rows else None

    def history(self):
        return [(self.ups.get(s, "unknown"), float(w), r) for s, w, r in self.sim.psql(
            f"SELECT session_id, watched_seconds, coalesce(end_reason, '') FROM admin_playback_history WHERE user_id = {self.uid} ORDER BY started_at")]

    def state(self):
        rows = {n: f"{m or 'unstarted'}{' alias=' + a if a else ''}{' terminal' if t else ''}" for n, (u, m, a, t, _) in self.plays().items()}
        return f"live={self.live()} resume={self.progress()} history={self.history()} rows={rows}"

    def soon(self, check, timeout=6):
        """True once check() holds; for what the server does right after answering."""
        end = time.monotonic() + timeout
        while True:
            if check():
                return True
            if time.monotonic() > end:
                return False
            time.sleep(0.25)

    def gone(self, name, timeout=6):
        return self.soon(lambda: name not in self.live(), timeout)

    def synced(self, name, position, timeout=20):
        """The 15-second session sync shows this position."""
        return self.soon(lambda: abs(self.live().get(name, -1) - position) < 1, timeout)


class Device:
    """One Jellyfin client: its own DeviceId, and its own sign-in unless a token is shared."""

    def __init__(self, case, name="phone", token=None):
        self.case, self.sim, self.device = case, case.sim, f"{case.user}-{name}"
        self.auth = f'MediaBrowser Client="Infuse-Library", Device="{name}", DeviceId="{self.device}", Version="8.0"'
        if token is None:
            for _ in range(20):
                r = self.sim.http("POST", JELLYFIN + "/Users/AuthenticateByName",
                                  {"Username": case.user, "Pw": self.sim.state["accounts"][case.user]["password"]}, {"Authorization": self.auth})
                if r.status != 429:
                    break
                time.sleep(3)
            if r.status != 200:
                raise RuntimeError(f"sign-in: {r.status}")
            token = r.json()["AccessToken"]
        self.token = token
        case.devices = (*case.devices, self)
        found = self.call("GET", "/Items?Recursive=true&IncludeItemTypes=Movie&SearchTerm=" + urllib.parse.quote(TITLE)).json()["Items"]
        self.item = next(i["Id"] for i in found if i["Name"] == TITLE)
        self.source = self.call("GET", f"/Items/{self.item}").json()["MediaSources"][0]["Id"]

    def headers(self):
        return {"Authorization": f'{self.auth}, Token="{self.token}"'}

    def call(self, method, path, body=None, headers=None):
        return self.sim.http(method, JELLYFIN + path, body, {**self.headers(), **(headers or {})})

    def info(self, label, audio=None, body=None):
        q = f"?AudioStreamIndex={audio}" if audio is not None else ""
        r = self.call("GET" if body is None else "POST", f"/Items/{self.item}/PlaybackInfo{q}", body)
        if r.status != 200 or not r.json().get("PlaySessionId"):
            raise RuntimeError(f"PlaybackInfo {label}: {r.status} {r.text[:200]}")
        self.answer = r.json()
        self.source = self.answer["MediaSources"][0]["Id"]
        self.case.names[self.answer["PlaySessionId"]] = label
        return self.answer["PlaySessionId"]

    def url(self, psid=None):
        return f"/Videos/{self.item}/stream?Static=true&MediaSourceId={self.source}" + (f"&PlaySessionId={psid}" if psid else "")

    def stream(self, psid=None, start=0):
        """One range request, as a direct player sends."""
        status = self.call("GET", self.url(psid), headers={"Range": f"bytes={start}-{start + 262143}"}).status
        self.case.plays()  # learns which play holds the new session
        return status

    def open(self, psid=None):
        """An open-ended response that is read slowly, as a buffering player does."""
        return urllib.request.urlopen(urllib.request.Request(JELLYFIN + self.url(psid), headers={**self.headers(), "Range": "bytes=0-"}), timeout=30)

    def report(self, kind, psid, seconds, **more):
        path = {"start": "/Sessions/Playing", "progress": "/Sessions/Playing/Progress", "stop": "/Sessions/Playing/Stopped"}[kind]
        r = self.call("POST", path, {"PlaySessionId": psid, "ItemId": self.item, "MediaSourceId": self.source, "PositionTicks": int(seconds * TICKS),
                                     "IsPaused": False, "CanSeek": True, "PlayMethod": "DirectPlay", **more})
        if r.status != 204:
            self.case.note(f"{kind} answered {r.status}")
        return r.status

    def sessions(self):
        """/Sessions positions in seconds, oldest first."""
        return [round((s.get("PlayState") or {}).get("PositionTicks", 0) / TICKS, 1) for s in self.call("GET", "/Sessions").json()]


def double(d, a, b, **info):
    """PlaybackInfo a, an ID-less stream, PlaybackInfo b."""
    first = d.info(a, **info)
    status = d.stream()
    d.case.expect(f"the ID-less stream after {a} is served", status == 206, str(status))
    return first, d.info(b, **info)


# The cases ----------------------------------------------------------------------


def late_stop(c):
    d = Device(c)
    _, b1 = double(d, "A1", "B1")
    d.report("start", b1, 60)
    d.report("progress", b1, 100)
    d.report("stop", b1, 120)
    c.expect("play 1 ends at its own stop", c.gone("A1"), c.state())
    c.expect("play 1 saves 120", c.progress() == 120, str(c.progress()))
    _, b2 = double(d, "A2", "B2")
    d.report("start", b2, 200)
    d.report("progress", b2, 210)
    c.note(f"play 2 running: {c.state()} /Sessions={d.sessions()}")
    running = 210.0 in d.sessions()
    c.expect("play 2 shows its position", running and c.progress() == 210, f"/Sessions={d.sessions()} resume={c.progress()}")
    d.report("stop", b1, 120)
    time.sleep(1)  # nothing to wait for: the check is that nothing changed
    c.expect("a late Stopped from play 1 leaves play 2 live", len(c.live()) == 1 and 210.0 in d.sessions(), c.state())
    c.expect("and leaves the resume point", c.progress() == 210, str(c.progress()))
    d.report("progress", b1, 130)
    c.note(f"after a late Progress 130 from play 1: {c.state()} /Sessions={d.sessions()}")
    c.expect("a late Progress from play 1 leaves play 2's position", 130.0 not in d.sessions() and c.progress() != 130, f"/Sessions={d.sessions()} resume={c.progress()}")
    d.report("progress", b2, 240)
    c.expect("play 2's next Progress applies", 240.0 in d.sessions() and c.progress() == 240, f"/Sessions={d.sessions()} resume={c.progress()}")
    d.report("stop", b2, 250)
    c.expect("play 2's Stopped ends everything", c.soon(lambda: not c.live()), c.state())
    c.expect("play 2 saves 250", c.progress() == 250, str(c.progress()))


def quick_replay(c):
    """Play 1's Stopped is delayed until the same film is streaming again."""
    d = Device(c)
    _, b1 = double(d, "A1", "B1")
    d.report("start", b1, 60)
    d.report("progress", b1, 100)
    d.info("A2")
    size, got, cut = 0, 0, ""
    with d.open() as response:
        size = int(response.headers["Content-Length"])
        got = len(response.read(1 << 20))
        c.note(f"play 2 streaming ({size} bytes): {c.state()}")
        d.report("stop", b1, 110)
        c.soon(lambda: not c.live(), 2)
        c.note(f"after play 1's delayed Stopped: {c.state()}")
        c.expect("the delayed Stopped leaves the running stream's session live", len(c.live()) == 1, c.state())
        try:
            while chunk := response.read(1 << 20):
                got += len(chunk)
        except Exception as e:
            cut = type(e).__name__
    c.expect("play 2's open response is not cut", got == size, f"{got} of {size} {cut}")
    b2 = d.info("B2")
    d.report("start", b2, 150)
    d.report("progress", b2, 160)
    c.expect("play 2's reports apply before its next range request", 160.0 in d.sessions() and c.progress() == 160, f"/Sessions={d.sessions()} {c.state()}")
    c.expect("play 2's next range request is served", d.stream(start=1 << 20) == 206)
    d.report("progress", b2, 170)
    c.expect("play 2's reports apply after it", 170.0 in d.sessions() and c.progress() == 170, f"/Sessions={d.sessions()} {c.state()}")
    d.report("stop", b2, 180)
    c.expect("play 2's Stopped ends everything", c.soon(lambda: not c.live()), c.state())
    c.expect("play 2 saves 180", c.progress() == 180, str(c.progress()))


def other_audio_replay(late):
    """Play 2 has another audio track, so its negotiation does not replace play 1's unused B1."""

    def run(c):
        d = Device(c)
        _, b1 = double(d, "A1", "B1")
        d.report("start", b1, 60)
        d.report("stop", b1, 120)
        c.soon(lambda: not c.live(), 3)
        _, b2 = double(d, "A2", "B2", audio=2)
        d.report("start", b2, 200)
        c.note(f"play 2 running: {c.state()}")
        bound = [n for n, row in c.plays().items() if row[0]]
        c.note(f"play 2's stream is bound to {bound}, /Sessions={d.sessions()}")
        d.report("progress", b1, 130)
        c.note(f"after a late Progress from play 1: {c.state()} /Sessions={d.sessions()}")
        if late:
            d.report("stop", b1, 130)
            time.sleep(1)
            c.expect("play 1's late Progress and Stopped leave play 2 live", len(c.live()) == 1, f"bound={bound} {c.state()}")
        d.report("progress", b2, 240)
        c.expect("play 2's next Progress applies", 240.0 in d.sessions() and c.progress() == 240, f"bound={bound} /Sessions={d.sessions()} {c.state()}")
        d.report("stop", b2, 250)
        c.expect("play 2's Stopped ends everything", c.soon(lambda: not c.live()), f"bound={bound} {c.state()}")
        c.expect("play 2 saves 250", c.progress() == 250, str(c.progress()))

    return run


def other_audio_late_stop(c):
    """Play 1's Stopped alone arrives late."""
    d = Device(c)
    _, b1 = double(d, "A1", "B1")
    d.report("start", b1, 60)
    d.report("stop", b1, 120)
    _, b2 = double(d, "A2", "B2", audio=2)
    d.report("start", b2, 200)
    d.report("stop", b1, 120)
    time.sleep(1)
    c.expect("play 1's late Stopped leaves play 2 live", len(c.live()) == 1 and 200.0 in d.sessions(), c.state())


def other_audio_stop_next(c):
    """Play 1's late Progress arrives just before play 2's own Stopped."""
    d = Device(c)
    _, b1 = double(d, "A1", "B1")
    d.report("start", b1, 60)
    d.report("stop", b1, 120)
    _, b2 = double(d, "A2", "B2", audio=2)
    d.report("start", b2, 200)
    d.report("progress", b2, 240)
    d.report("progress", b1, 130)
    c.note(f"after the late Progress: {c.state()}")
    d.report("stop", b2, 250)
    c.expect("play 2's Stopped still ends it", c.soon(lambda: not c.live()), c.state())
    c.expect("play 2 saves 250", c.progress() == 250, str(c.progress()))


# Controls: one PlaybackInfo per play, an ID-less stream, reports under its id. The change does not touch these.


def control_late_progress(c):
    d = Device(c)
    a1 = d.info("A1")
    d.stream()
    d.report("start", a1, 60)
    d.report("stop", a1, 120)
    a2 = d.info("A2")
    d.stream()
    d.report("start", a2, 200)
    d.report("progress", a1, 130)
    c.expect("CONTROL a late Progress from play 1 leaves play 2's position", d.sessions() == [200.0] and c.progress() == 200, f"/Sessions={d.sessions()} {c.state()}")


def control_quick_replay(c):
    d = Device(c)
    a1 = d.info("A1")
    d.stream()
    d.report("start", a1, 100)
    a2 = d.info("A2")
    d.stream()
    d.report("stop", a1, 110)
    c.soon(lambda: not c.live(), 2)
    c.expect("CONTROL the delayed Stopped leaves the running stream's session live", len(c.live()) == 1, c.state())
    d.report("progress", a2, 160)
    c.expect("CONTROL play 2's report applies before its next range request", c.progress() == 160, c.state())


def control_after_stop(c):
    d = Device(c)
    a = d.info("A")
    d.stream()
    d.report("start", a, 200)
    d.report("stop", a, 220)
    c.expect("CONTROL the stop ends the play", c.soon(lambda: not c.live()), c.state())
    d.stream(start=1 << 20)
    d.report("progress", a, 210)
    c.expect("CONTROL a trailing range and a late Progress start nothing", c.soon(lambda: not c.live(), 3), c.state())
    c.expect("CONTROL the resume point is still 220", c.progress() == 220, str(c.progress()))


def shared_token_both_started(c):
    """The tablet's play has started before the phone's first report."""
    one = Device(c, "phone")
    two = Device(c, "tablet", one.token)
    _, b1 = double(one, "A1", "B1")
    a2 = two.info("A2")
    two.stream(a2)
    one.report("start", b1, 100)
    c.expect("the phone's report reaches the phone's play", 100.0 in one.sessions(), f"/Sessions={one.sessions()} {c.state()}")


def two_logins(c):
    one, two = Device(c, "phone"), Device(c, "tablet")
    _, b1 = double(one, "A1", "B1")
    _, b2 = double(two, "A2", "B2")
    one.report("start", b1, 100)
    two.report("start", b2, 200)
    one.report("progress", b1, 110)
    two.report("progress", b2, 210)
    c.expect("each device shows its own position", one.sessions() == [110.0] and two.sessions() == [210.0], f"{one.sessions()} {two.sessions()} {c.state()}")
    one.report("stop", b1, 120)
    c.expect("the phone's stop ends the phone's play", c.gone("A1"), c.state())
    c.expect("and only that", "A2" in c.live() and two.sessions() == [210.0], c.state())
    c.expect("the phone's stop does not take the newer resume point", c.progress() == 210, str(c.progress()))
    two.report("progress", b2, 230)
    two.report("stop", b2, 240)
    c.expect("the tablet's stop ends the tablet's play", c.soon(lambda: not c.live()), c.state())
    c.expect("the resume point is 240", c.progress() == 240, str(c.progress()))


def shared_token(c):
    """Both devices stream without an id; Silo binds the second stream to the first device's play."""
    one = Device(c, "phone")
    two = Device(c, "tablet", one.token)
    _, b1 = double(one, "A1", "B1")
    _, b2 = double(two, "A2", "B2")
    c.note(f"both streaming: {c.state()}")
    two.report("start", b2, 200)
    c.expect("the tablet's report does not reach the phone's play", 200.0 not in one.sessions(), f"/Sessions={one.sessions()} {c.state()}")
    one.report("start", b1, 100)
    two.report("progress", b2, 210)
    one.report("progress", b1, 110)
    c.expect("the phone's play shows the phone's position", 110.0 in one.sessions(), f"/Sessions={one.sessions()} {c.state()}")
    two.report("stop", b2, 220)
    time.sleep(1)
    c.expect("the tablet's stop leaves the phone's play live", "A1" in c.live(), c.state())
    one.report("stop", b1, 120)
    c.expect("the phone's stop ends its play", c.gone("A1"), c.state())
    c.expect("the resume point is the phone's 120", c.progress() == 120, str(c.progress()))


def shared_token_ids(c):
    """The tablet is a client that streams under its PlaySessionId."""
    one = Device(c, "phone")
    two = Device(c, "tablet", one.token)
    _, b1 = double(one, "A1", "B1")
    one.report("start", b1, 100)
    a2 = two.info("A2")
    c.expect("the tablet's stream is served", two.stream(a2) == 206)
    two.report("start", a2, 200)
    one.report("progress", b1, 110)
    two.report("progress", a2, 210)
    c.expect("two plays show two positions", sorted(one.sessions()) == [110.0, 210.0], f"/Sessions={one.sessions()} {c.state()}")
    two.report("stop", a2, 220)
    c.expect("the tablet's stop ends the tablet's play", c.gone("A2"), c.state())
    c.expect("and only that", "A1" in c.live(), c.state())
    one.report("stop", b1, 230)
    c.expect("the phone's stop ends its play", c.gone("A1"), c.state())


def normal_client(c):
    d = Device(c)
    a = d.info("A")
    c.expect("the stream is served", d.stream(a) == 206)
    d.report("start", a, 0)
    d.report("progress", a, 100)
    c.expect("progress shows", d.sessions() == [100.0] and c.progress() == 100, f"/Sessions={d.sessions()} {c.state()}")
    c.expect("the admin session shows it too", c.synced("A", 100), c.state())
    d.report("stop", a, 120)
    c.expect("the stop ends it", c.soon(lambda: not c.live()), c.state())
    c.expect("one history row at 120", [h[1] for h in c.history()] == [120.0] and c.progress() == 120, c.state())


def own_id(c):
    d = Device(c)
    own = "client-made-" + c.user
    c.names[own] = "own"
    c.expect("the stream is served", d.stream(own) == 206)
    d.report("start", own, 0)
    d.report("progress", own, 100)
    c.note(c.state())
    c.expect("progress shows", d.sessions() == [100.0] and c.progress() == 100, f"/Sessions={d.sessions()} {c.state()}")
    c.expect("a second range request keeps the play", d.stream(own, 1 << 20) == 206 and len(c.live()) == 1, c.state())
    d.report("stop", own, 120)
    c.expect("the stop ends it", c.soon(lambda: not c.live()), c.state())
    c.expect("the resume point is 120", c.progress() == 120, str(c.progress()))


def normal_renegotiates(c):
    """A client that streams under ids changes audio on a direct play."""
    d = Device(c)
    a = d.info("A", audio=1)
    d.stream(a)
    d.report("start", a, 0, AudioStreamIndex=1)
    d.report("progress", a, 100, AudioStreamIndex=1)
    b = d.info("B", audio=2)
    d.report("progress", b, 105, AudioStreamIndex=2)
    c.note(f"after an early Progress under B: {c.state()} /Sessions={d.sessions()}")
    c.expect("the new stream is served", d.stream(b) == 206)
    d.report("progress", b, 110, AudioStreamIndex=2)
    c.expect("reports under B reach B", 110.0 in d.sessions() and "B" in c.live(), f"/Sessions={d.sessions()} {c.state()}")
    d.report("stop", a, 105, AudioStreamIndex=1)
    c.expect("a Stopped under A ends A only", c.gone("A") and "B" in c.live(), c.state())
    d.report("progress", b, 130, AudioStreamIndex=2)
    d.report("stop", b, 140, AudioStreamIndex=2)
    c.expect("a Stopped under B ends B", c.soon(lambda: not c.live()), c.state())
    c.expect("the resume point is 140", c.progress() == 140, str(c.progress()))


HLS = {"MaxStreamingBitrate": 700_000, "EnableDirectPlay": False, "EnableDirectStream": False, "AllowVideoStreamCopy": False, "AllowAudioStreamCopy": False,
       "DeviceProfile": {"MaxStreamingBitrate": 700_000, "DirectPlayProfiles": [], "SubtitleProfiles": [{"Format": "vtt", "Method": "External"}],
                         "TranscodingProfiles": [{"Container": "ts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac", "Protocol": "hls", "Context": "Streaming"}]}}


def encoders():
    """{pid: start time} of the running video encodes."""
    out = subprocess.run(["ps", "-eo", "pid=,lstart=,args="], capture_output=True, text=True).stdout
    return {line.split()[0]: " ".join(line.split()[1:6]) for line in out.splitlines() if "libx264" in line and "ffmpeg" in line}


def hls_play(d):
    """Follows the playlists to the first segment; true when that is served."""
    base = JELLYFIN + d.answer["MediaSources"][0]["TranscodingUrl"]
    served, url = False, base
    for _ in range(3):
        r = d.sim.http("GET", url, headers=d.headers(), timeout=60)
        if r.status != 200 or not r.body.startswith(b"#EXTM3U"):
            served = r.status == 200 and len(r.body) > 10_000
            d.case.note(f"segment answered {r.status}, {len(r.body)} bytes")
            break
        url = urllib.parse.urljoin(url, next(line for line in r.text.splitlines() if line and not line.startswith("#")))
    d.case.plays()
    return served


def hls_renegotiation(c):
    d = Device(c, "web")
    a = d.info("A", body={**HLS, "AudioStreamIndex": 1})
    c.expect("play A transcodes", hls_play(d), c.state())
    d.report("start", a, 0, AudioStreamIndex=1, PlayMethod="Transcode")
    d.report("progress", a, 100, AudioStreamIndex=1, PlayMethod="Transcode")
    before, running, since = c.plays().get("A"), encoders(), c.sim.log_offset()
    c.note(f"A playing: {c.state()} encoders={running}")
    b = d.info("B", body={**HLS, "AudioStreamIndex": 2})
    d.report("progress", b, 105, AudioStreamIndex=2, PlayMethod="Transcode")
    after, now = c.plays().get("A"), encoders()
    c.expect("an early Progress under B leaves A's play as it was", before == after, f"{before[1:]} then {after and after[1:]}")
    c.expect("and does not restart its encoder", all(running[p] == now.get(p, running[p]) for p in running) and not set(now) - set(running), f"{running} then {now}")
    c.expect("and changes no audio track", not c.sim.log_lines("audio selection", since), str(len(c.sim.log_lines("audio selection", since))))
    c.expect("A is still live at 100", "A" in c.live() and 100.0 in d.sessions(), f"/Sessions={d.sessions()} {c.state()}")
    c.expect("play B transcodes", hls_play(d), c.state())
    d.report("start", b, 105, AudioStreamIndex=2, PlayMethod="Transcode")
    d.report("progress", b, 110, AudioStreamIndex=2, PlayMethod="Transcode")
    c.expect("reports under B reach B", 110.0 in d.sessions() and "B" in c.live(), f"/Sessions={d.sessions()} {c.state()}")
    r = d.call("DELETE", f"/Videos/ActiveEncodings?DeviceId={d.device}&PlaySessionId={a}")
    c.expect("ending A's encoding leaves B live", r.status == 204 and c.gone("A") and "B" in c.live(), c.state())
    d.report("progress", b, 130, AudioStreamIndex=2, PlayMethod="Transcode")
    d.report("stop", b, 140, AudioStreamIndex=2, PlayMethod="Transcode")
    c.expect("B's stop ends B", c.soon(lambda: not c.live()), c.state())
    c.expect("the resume point is 140", c.progress() == 140, str(c.progress()))
    c.expect("no encoder is left", c.soon(lambda: not encoders(), 10), str(encoders()))


def after_stop(*steps):
    """What still arrives after the Stopped under B, and how it settles."""

    def run(c):
        d = Device(c)
        _, b = double(d, "A", "B")
        d.report("start", b, 60)
        d.report("progress", b, 200)
        d.report("stop", b, 220)
        c.expect("the stop ends the play", c.soon(lambda: not c.live()), c.state())
        for step in steps:
            if step == "range":
                c.note(f"trailing range request: {d.stream(start=1 << 20)}")
            elif step == "stop":
                d.report("stop", b, 220)
            else:
                d.report("progress", b, 210)
            c.note(f"after {step}: {c.state()} /Sessions={d.sessions()}")
        what = ", ".join(steps)
        since = time.monotonic()
        c.expect(f"nothing is live 5 s after {what}", c.soon(lambda: not c.live(), 5), c.state())
        settled = c.soon(lambda: not c.live(), 170)
        c.expect(f"nothing is live 175 s after {what}", settled, f"{time.monotonic() - since:.0f}s {c.state()}")
        c.expect("the resume point is still 220", c.progress() == 220, str(c.progress()))
        c.expect("history has one play, at 220", [h[1] for h in c.history()] == [220.0], str(c.history()))

    return run


def three_infos(c):
    d = Device(c)
    _, b = double(d, "A", "B")
    d.report("start", b, 100)
    d.report("progress", b, 110)
    third = d.info("C")
    d.report("progress", third, 120)
    c.expect("reports under C reach the play", d.sessions() == [120.0] and c.progress() == 120, f"/Sessions={d.sessions()} {c.state()}")
    d.report("progress", b, 115)
    c.note(f"after a late Progress under B: {c.state()} /Sessions={d.sessions()}")
    d.report("stop", b, 115)
    time.sleep(1)
    c.expect("a late Stopped under B leaves the play live", "A" in c.live(), c.state())
    d.report("progress", third, 130)
    c.expect("the next Progress under C applies", d.sessions() == [130.0] and c.progress() == 130, f"/Sessions={d.sessions()} {c.state()}")
    d.report("stop", third, 140)
    c.expect("the stop under C ends the play", c.soon(lambda: not c.live()), c.state())
    c.expect("one history row at 140, resume 140", [h[1] for h in c.history()] == [140.0] and c.progress() == 140, c.state())


def three_infos_plain(c):
    """A streams, B reports, then only C reports and stops."""
    d = Device(c)
    _, b = double(d, "A", "B")
    d.report("start", b, 100)
    third = d.info("C")
    d.report("stop", third, 140)
    time.sleep(1)
    c.note(f"a Stopped under C with no earlier report under C: {c.state()}")
    d.report("progress", third, 150)
    d.report("stop", third, 160)
    c.expect("a Progress then a Stopped under C end the play", c.soon(lambda: not c.live()), c.state())
    c.expect("the resume point is 160", c.progress() == 160, str(c.progress()))


def restart_cases(sim, make):
    """One restart in the middle of three plays."""
    mid, early, last = make("5a"), make("5b"), make("5c")
    ids = {}
    for c in (mid, early, last):
        d = Device(c)
        ids[c.key] = (d, double(d, "A", "B")[1])
    for c in (mid, last):
        d, b = ids[c.key]
        d.report("start", b, 60)
        d.report("progress", b, 100)
    for c in (mid, early, last):
        c.note(f"before the restart: {c.state()}")
    sim.restart()
    for c in (mid, early):
        d, b = ids[c.key]
        d.report("progress", b, 150)
        c.expect("Progress under B after a restart is saved", c.progress() == 150, c.state())
        c.expect("and brings the session back", d.sessions() == [150.0] and c.synced("A", 150), f"/Sessions={d.sessions()} {c.state()}")
        c.expect("the stream goes on", d.stream(start=1 << 20) == 206 and len(c.live()) == 1, c.state())
        d.report("stop", b, 170)
        c.expect("Stopped under B ends the play", c.soon(lambda: not c.live()), c.state())
        c.expect("the resume point is 170", c.progress() == 170, str(c.progress()))
        c.expect("history has one play, at 170", [h[1] for h in c.history()] == [170.0], str(c.history()))
    d, b = ids["5c"]
    d.report("stop", b, 170)
    last.expect("Stopped as the first request after a restart ends the play", last.soon(lambda: not last.live()), last.state())
    last.expect("the resume point is 170", last.progress() == 170, str(last.progress()))
    last.expect("history has one play, at 170", [h[1] for h in last.history()] == [170.0], str(last.history()))
    return [mid, early, last]


CASES = [
    ("1a", late_stop), ("1b", quick_replay),
    *((f"1c{n}", other_audio_replay(False)) for n in (1, 2, 3)), *((f"1d{n}", other_audio_replay(True)) for n in (1, 2, 3)),
    ("1e", other_audio_late_stop), *((f"1f{n}", other_audio_stop_next) for n in range(1, 9)),
    ("1x", control_late_progress), ("1y", control_quick_replay), ("6x", control_after_stop),
    ("2a", two_logins), ("2d", shared_token_both_started), ("2b", shared_token), ("2c", shared_token_ids),
    ("3a", normal_client), ("3b", own_id), ("3c", normal_renegotiates),
    ("4", hls_renegotiation),
    ("6a", after_stop("stop")), ("6b", after_stop("progress")), ("6c", after_stop("range")),
    ("6d", after_stop("range", "stop", "progress")), ("6e", after_stop("range", "progress")),
    ("7a", three_infos), ("7b", three_infos_plain),
]


def setup(sim):
    # This makes about 25 accounts sign in from one address within a minute.
    sim.psql("UPDATE server_settings SET value = '600' WHERE key = 'ratelimit.auth.login.requests_per_minute'")
    sim.psql("UPDATE server_settings SET value = '300' WHERE key = 'ratelimit.auth.login.burst'")
    sim.restart()

    def make(key):
        user = "edge" + key
        sim.create_user(user)
        return Case(sim, key, user)

    # ONLY=1f: this push repeats one case, whose binding is random. Drop this line for all of them.
    CASES[:] = [pair for pair in CASES if pair[0].startswith("1f")]
    began = time.monotonic()
    cases = {key: make(key) for key, _ in CASES}
    done = []
    try:
        if len(CASES) > 8:
            done += restart_cases(sim, make)
    except Exception:
        sim.expect("5: the restart cases ran", False, traceback.format_exc()[-900:])

    def run(key, body):
        c = cases[key]
        c.began = time.monotonic()
        try:
            body(c)
        except Exception:
            c.expect("the case ran to its end", False, traceback.format_exc()[-900:])
        return c

    with ThreadPoolExecutor(8) as pool:
        done += list(pool.map(lambda pair: run(*pair), CASES))
    for c in sorted(done, key=lambda c: c.key):
        c.flush()
    problems = sim.log_lines(r"level=ERROR|panic:|DATA RACE")
    sim.note(f"{len(problems)} error lines in the server log; {time.monotonic() - began:.0f}s of cases")
    for line in problems[:10]:
        sim.note(line[:300])
