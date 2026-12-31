"""Replays the request sequence from issue 7540: Infuse asks for PlaybackInfo,
opens an ID-less static stream, asks for PlaybackInfo again and then reports
under the second PlaySessionId."""
import json
import time
import urllib.parse

INFUSE = {"User-Agent": "Infuse-Direct/8.4.5"}
AUTH = 'MediaBrowser Client="Infuse-Direct", Device="Mac", DeviceId="infuse-mac", Version="8.4.5"'


def setup(sim):
    account = sim.state["accounts"]["casey"]
    r = sim.http("POST", sim.jellyfin_url + "/Users/AuthenticateByName", {"Username": "casey", "Pw": account["password"]}, {**INFUSE, "Authorization": AUTH})
    token, user = r.json()["AccessToken"], r.json()["User"]["Id"]
    signed = {**INFUSE, "Authorization": f'{AUTH}, Token="{token}"'}

    def call(method, path, body=None, headers=None):
        return sim.http(method, sim.jellyfin_url + path, body, {**signed, **(headers or {})})

    def find(kind, term):
        found = call("GET", f"/Items?userId={user}&recursive=true&includeItemTypes={kind}&searchTerm={urllib.parse.quote(term)}").json()["Items"]
        return next(i for i in found if term in i["Name"])

    def info(item):
        body = call("GET", f"/Items/{item}/PlaybackInfo?userId={user}").json()
        return body["PlaySessionId"], body["MediaSources"][0]["Id"]

    def stream(item, source):
        return call("GET", f"/Videos/{item}/stream?MediaSourceId={source}&Static=true", headers={"Range": "bytes=0-65535"}).status

    def report(event, play, item, source, seconds):
        r = call("POST", "/Sessions/Playing" + event, {"PlaySessionId": play, "ItemId": item, "MediaSourceId": source, "PositionTicks": int(seconds * 1e7),
                                                       "IsPaused": False, "CanSeek": True, "PlayMethod": "DirectPlay"})
        assert r.status == 204, f"{event}: {r.status}"

    def live():
        return [(s, float(p)) for s, p in sim.psql("SELECT session_id, position_seconds FROM playback_sessions_sync ORDER BY started_at")]

    def resume(content):
        rows = sim.psql(f"SELECT position_seconds FROM user_watch_progress WHERE media_item_id = '{content}' AND user_id = (SELECT id FROM users WHERE username = 'casey')")
        return float(rows[0][0]) if rows else None

    def poll(check, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = check()
            if value:
                return value
            time.sleep(0.5)
        return check()

    def history():
        return int(sim.psql("SELECT count(*) FROM admin_playback_history")[0][0])

    def play(label, item, content, first, last, restart=False):
        before = history()
        a, source = info(item)
        sim.expect(f"{label}: the ID-less stream opens", stream(item, source) == 206)
        time.sleep(3)
        b, _ = info(item)
        sim.expect(f"{label}: the second PlaybackInfo gets its own id", a != b)
        rows = sim.psql("SELECT coalesce(data->>'UpstreamSessionID', '') <> '' FROM jellycompat_playback_sessions ORDER BY created_at DESC LIMIT 2")
        sim.expect(f"{label}: the first session streams and the second does not, as in the issue", rows == [["f"], ["t"]], json.dumps(rows))
        report("", b, item, source, 0)
        for step in range(4):
            report("/Progress", b, item, source, first + step)
            time.sleep(3)
            if restart and step == 1:
                sim.restart()
        shown = poll(lambda: [s for s in live() if s[1] >= first])
        sim.expect(f"{label}: the live position moves", len(shown) == 1, str([p for _, p in live()]))
        sim.expect(f"{label}: progress saves a resume point", resume(content) == first + 3, str(resume(content)))
        stream(item, source)
        report("/Stopped", b, item, source, last)
        ended = poll(lambda: not live())
        sim.expect(f"{label}: the stop ends the live session", ended, f"{len(live())} live")
        sim.expect(f"{label}: the stop saves the last position", resume(content) == last, str(resume(content)))
        ticks = call("GET", f"/Users/{user}/Items/{item}").json()["UserData"]["PlaybackPositionTicks"]
        sim.expect(f"{label}: Infuse reads the resume point back", ticks == last * 10_000_000, str(ticks / 1e7))
        sim.expect(f"{label}: Playback History gets one entry", poll(lambda: history() == before + 1), f"{history() - before} new")
        # Leave nothing behind for the next play on "before".
        if live():
            report("/Stopped", a, item, source, last)
            poll(lambda: not live())

    film = find("Movie", "The Long Tramway")["Id"]
    content = sim.item("The Long Tramway")
    play("first play", film, content, 60, 100)
    play("playing it again", film, content, 200, 240)
    play("server restart in the middle", film, content, 300, 340, restart=True)

    # Infuse 8.5.13 opens the stream without PlaybackInfo to make artwork, then plays.
    page = next(i for i in call("GET", f"/Items?userId={user}&recursive=true&includeItemTypes=Movie&limit=5&sortBy=SortName").json()["Items"] if i["Id"] != film)
    kept = lambda: sim.psql(f"SELECT position_seconds FROM user_watch_progress p JOIN media_items m ON m.content_id = p.media_item_id WHERE m.title = $t${page['Name']}$t$")
    source, had = page["Id"], history()
    source = call("GET", f"/Items/{page['Id']}?userId={user}").json()["MediaSources"][0]["Id"]
    stream(page["Id"], source)
    b, _ = info(page["Id"])
    stream(page["Id"], source)
    report("", b, page["Id"], source, 0)
    report("/Progress", b, page["Id"], source, 20)
    sim.expect("artwork stream first: the live position moves", poll(lambda: [p for _, p in live() if p == 20]), str(live()))
    report("/Stopped", b, page["Id"], source, 25)
    sim.expect("artwork stream first: the stop ends the live session", poll(lambda: not live()), f"{len(live())} live")
    sim.expect("artwork stream first: the resume point is kept", [float(r[0]) for r in kept()] == [25], str(kept()))
    sim.expect("artwork stream first: Playback History gets one entry", poll(lambda: history() == had + 1), str(history() - had))

    episode = call("GET", f"/Items?userId={user}&recursive=true&includeItemTypes=Episode&limit=1&sortBy=SortName").json()["Items"][0]["Id"]
    episode_content = lambda: sim.psql("SELECT media_item_id FROM user_watch_progress ORDER BY updated_at DESC LIMIT 1")[0][0]
    a, source = info(episode)
    stream(episode, source)
    b, _ = info(episode)
    report("", b, episode, source, 0)
    report("/Progress", b, episode, source, 20)
    report("/Stopped", b, episode, source, 25)
    sim.expect("an episode keeps its resume point", content != episode_content() and resume(episode_content()) == 25, str(resume(episode_content())))
    sim.expect("the server logged no errors", not sim.log_lines("level=ERROR"), str(len(sim.log_lines("level=ERROR"))))
