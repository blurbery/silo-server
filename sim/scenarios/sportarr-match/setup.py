import json
import os

from media import ffmpeg

# Real leagues and event numbers from the public Sportarr catalog.
LEAGUES = {
    "AEW": ["Season 2025/AEW - S2025E001 - Dynamite 274 Fight For The Fallen",
            "Season 2026/Dynamite #362 Rebel Heart (2026-09-09) E090/AEW - S2026E090 - Dynamite #362 Rebel Heart"],
    "Formula 1": ["Season 2025/Formula 1 - S2025E123 - Abu Dhabi Grand Prix - Race",
                  "Season 2026/Formula 1 - S2026E061 - Hungarian Grand Prix - Race"],
    "UFC": ["Season 2025/UFC - S2025E001 - UFC Fight Night 249 Dern vs Ribas 2",
            "Season 2026/UFC - S2026E001 - UFC 324 Gaethje vs Pimblett"],
    # Several search results: matches without the change too.
    "Boxing": ["Season 2025/Boxing - S2025E001 - Jai Opetaia vs David Nyika",
               "Season 2026/Boxing - S2026E001 - Amanda Serrano vs Reina Tellez"],
    # Sportarr has no such events, so the league must stay unmatched.
    "MotoGP": ["Season 2025/MotoGP - S2025E9001 - Made Up Race", "Season 2026/MotoGP - S2026E9002 - Another Made Up Race"],
}


def setup(sim):
    root = f"{sim.media}/sports"
    n = 0
    for league, files in LEAGUES.items():
        for name in files:
            n += 1
            path = f"{root}/{league}/{name}.mkv"
            os.makedirs(os.path.dirname(path), exist_ok=True)
            ffmpeg("-f", "lavfi", "-i", "smptebars=s=640x360:r=1:d=60", "-c:v", "libx264", "-preset", "ultrafast",
                   "-pix_fmt", "yuv420p", "-metadata", f"title=sample {n}", path)

    def entry():
        found = [e for e in sim.api("GET", "/api/v2/admin/plugins/catalog?limit=100")["items"] if e["plugin_id"] == "silo.sportarr"]
        return found[0] if found else None
    plugin = sim.wait_for(entry, 120, "the plugin catalog", every=3)
    sim.api("POST", "/api/v2/admin/plugins/installations",
            {"plugin_id": plugin["plugin_id"], "version": plugin["version"], "repository_id": plugin["repository_id"]}, timeout=180)
    sim.note(f"plugin: {plugin['plugin_id']} {plugin['version']} from {plugin['repository_name']}")

    def levels():
        out = []
        for level in sim.api("GET", "/api/v2/libraries/provider-defaults?library_type=series")["levels"]:
            entries = []
            for e in level["entries"]:
                if e.get("local") or e.get("capability_id") == "sportarr":
                    entries.append({k: v for k, v in e.items() if k in ("plugin_installation_id", "capability_id", "priority", "enabled")})
                    if e.get("capability_id") == "sportarr":
                        entries[-1]["enabled"] = True
            out.append({"content_level": level["content_level"], "entries": entries})
        return out if any(e["capability_id"] == "sportarr" for l in out for e in l["entries"]) else None
    chain = sim.wait_for(levels, 60, "Sportarr among the providers", every=2)
    library = sim.api("POST", "/api/v2/libraries", {"name": "Sports", "type": "series", "paths": [root], "providers": {"levels": chain},
                                                    "realtime_monitoring": False, "trailer_kinds": []})["id"]
    sim.wait_scans()

    def queue():
        return sim.api("GET", f"/api/v2/libraries/{library}/metadata-match-queue?limit=50")["series"]

    def matched():
        return {t: p for t, p in sim.psql(
            "SELECT i.title, p.provider || ':' || p.provider_id FROM media_items i JOIN media_item_provider_ids p ON p.content_id = i.content_id"
            " WHERE p.provider = 'sportarr' AND i.status = 'matched' AND i.type = 'series'")}

    def settled():
        rejected = [e for e in queue() if e.get("failure_kind")]
        return len(rejected) + len(matched()) >= len(LEAGUES)
    try:
        sim.wait_for(settled, 240, "every league to be matched or rejected", every=3)
    finally:
        rows = queue()
        with open(os.path.join(sim.out, "queue.json"), "w") as f:
            json.dump(rows, f, indent=1)
        sim.note(f"matched: {json.dumps(matched(), sort_keys=True)}")
        for e in rows:
            d = (e.get("failure_detail") or {}).get("decision") or {}
            top = (d.get("top_candidates") or [{}])[0]
            sim.note(f"queued: {os.path.basename(e.get('observed_root_path') or '')}: {e.get('state')} {e.get('failure_kind')} "
                     f"{d.get('rejection')} score {top.get('score')} of {d.get('required_score')} {top.get('provider_ids')}")
    got = matched()
    for league in ("AEW", "Formula 1", "UFC"):
        sim.expect(f"{league}, the only search result, matches by itself", league in got, got.get(league, ""))
    sim.expect("Boxing, one of several results, still matches", "Boxing" in got, got.get("Boxing", ""))
    sim.expect("MotoGP, with events Sportarr doesn't have, stays unmatched", "MotoGP" not in got)
    shows = sim.psql("SELECT count(*) FROM media_items WHERE type = 'series' AND status = 'matched' AND title IN ('Harbour Semaphore', 'The Quiet Foundry')")[0][0]
    sim.expect("the ordinary shows stay matched", shows == "2", shows)
    sim.note(f"episodes linked: {dict(sim.psql('SELECT i.title, count(e.*) FROM episodes e JOIN media_items i ON i.content_id = e.series_id GROUP BY 1 ORDER BY 1'))}")
