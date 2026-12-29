"""Issue 7438. Only run in the disposable, freshly scanned simulation."""
import json
from urllib.parse import urlencode


def setup(sim):
    movies, shows = int(sim.library("Movies")), int(sim.library("Shows"))
    assert sim.psql("SELECT count(*) FROM media_items WHERE type='movie'") == [["46"]]
    assert sim.psql("SELECT count(*) FROM episodes") == [["24"]]
    passed = []

    def check(label, got, want):
        passed.append(sim.expect(label, got == want, f"got {got}, expected {want}"))

    def rule(field, op, value, scope="movie"):
        return {"media_scope": scope, "match": "all", "library_ids": [movies if scope == "movie" else shows],
                "groups": [{"match": "all", "rules": [{"field": field, "op": op, "value": value}]}],
                "sort": {"field": "title", "order": "asc"}}

    def get(path):
        return sim.api("GET", "/api/v2/" + path, user="casey")

    def preview(label, definition, want, admin=False):
        root = "admin/" if admin else ""
        out = sim.api("POST", f"/api/v2/{root}collections/preview",
                      {"query_definition": definition, "limit": 24}, user="admin" if admin else "casey")
        check(label, out["total"], want)
        if out["total"] <= 5:
            sim.note("Preview titles: " + ", ".join(item["title"] for item in out["items"]))
        return out

    # Repeat the UTC case from the report with a local-only metadata provider.
    check("Initial database time zone", sim.psql("SHOW timezone")[0][0] in ("UTC", "Etc/UTC"), True)
    sim.psql("UPDATE media_items SET created_at='2026-12-27 14:35:00+00' WHERE type='movie'")
    for lo, hi in ((26, 27), (27, 27), (27, 28)):
        dates = [f"2026-12-{lo}", f"2026-12-{hi}"]
        d = rule("added_at", "between", dates)
        preview(f"UTC movies between Dec {lo} and {hi}", d, 46)
    preview("UTC movies after Dec 27", rule("added_at", "gt", "2026-12-27"), 0)

    # Start new connections in the database's local time zone. Both revisions
    # get the same timestamps, including the 25th hour of the fall-back day.
    sim.psql("ALTER DATABASE silo SET timezone TO 'America/New_York'")
    sim.restart()
    check("Database time zone", sim.psql("SHOW timezone")[0][0], "America/New_York")
    sim.psql("""
        UPDATE media_items SET created_at = CASE title
          WHEN 'Amber Harbour' THEN '2024-11-03 00:00:00-04'::timestamptz
          WHEN 'Copper Harbour' THEN '2024-11-03 12:00:00-05'::timestamptz
          WHEN 'Velvet Harbour' THEN '2024-11-03 23:59:59.999999-05'::timestamptz
          WHEN 'Hollow Harbour' THEN '2024-11-04 00:00:00-05'::timestamptz
          WHEN 'Marble Harbour' THEN '2024-11-02 23:59:59.999999-04'::timestamptz
          WHEN 'Cobalt Harbour' THEN '2024-03-10 23:59:59.999999-04'::timestamptz
          WHEN 'Paper Harbour' THEN '2024-03-11 00:00:00-04'::timestamptz
          ELSE '2024-01-01 10:00:00-05'::timestamptz END,
          release_date = CASE WHEN title='Amber Harbour' THEN DATE '2024-11-03' ELSE DATE '2024-01-01' END
          WHERE type='movie';
        UPDATE media_item_libraries ml SET first_seen_at=mi.created_at FROM media_items mi
          WHERE ml.content_id=mi.content_id AND mi.type='movie';
        UPDATE episodes SET created_at = CASE
          WHEN season_number=1 AND episode_number=1 THEN '2024-11-03 00:00:00-04'::timestamptz
          WHEN season_number=1 AND episode_number=2 THEN '2024-11-03 23:59:59.999999-05'::timestamptz
          ELSE '2024-11-04 00:00:00-05'::timestamptz END;
        UPDATE media_items SET latest_episode_added_at=CASE WHEN title='Harbour Semaphore'
          THEN '2024-11-03 23:59:59.999999-05'::timestamptz ELSE '2024-11-04 00:00:00-05'::timestamptz END
          WHERE type='series';
        INSERT INTO user_watch_history (id, user_id, profile_id, media_item_id, watched_at, completed)
          SELECT 'date-' || row_number() OVER (), p.user_id, p.id, m.content_id, m.created_at, true
          FROM user_profiles p JOIN users u ON u.id=p.user_id
          CROSS JOIN (SELECT content_id,created_at FROM episodes UNION ALL
                      SELECT content_id,created_at FROM media_items WHERE type='movie') m
          WHERE u.username='casey';
    """)
    sim.note("Movie fixture in New York: " + str(sim.psql("""
        SELECT title, created_at FROM media_items WHERE type='movie' AND created_at >= '2024-03-01' ORDER BY created_at""")))
    day = "2024-11-03"
    between = [day, day]
    movie_def = rule("added_at", "between", between)
    epi_def = rule("added_at", "between", between, "episode")
    watched_def = rule("last_watched", "between", between, "episode")
    latest_def = rule("latest_episode_added", "between", between, "series")
    preview("NY same day", movie_def, 3)
    preview("NY admin same day", movie_def, 3, admin=True)
    preview("NY through last day", rule("added_at", "between", ["2024-11-02", day]), 4)
    preview("NY after", rule("added_at", "gt", day), 1)
    preview("NY before", rule("added_at", "lt", day), 42)
    preview("NY 23-hour day", rule("added_at", "between", ["2024-03-10", "2024-03-10"]), 1)
    preview("Exact midnight after", rule("added_at", "gt", day+"T00:00:00-04:00"), 3)
    preview("Exact inclusive end", rule("added_at", "between", [day, "2024-11-03T17:00:00Z"]), 2)
    preview("Mixed exact start and plain end", rule("added_at", "between", ["2024-11-03T17:00:00Z", day]), 2)
    preview("Release date", rule("release_date", "between", between), 1)
    preview("Latest episode added", latest_def, 1)
    preview("Latest episode after", rule("latest_episode_added", "gt", day, "series"), 1)
    for op, value, want in (("between", between, 3), ("lt", day, 42), ("lte", day, 45), ("gt", day, 1), ("gte", day, 4)):
        preview(f"Last watched {op}", rule("last_watched", op, value), want)
    for field in ("added_at", "last_watched"):
        preview(f"Single library episodes {field}", rule(field, "between", between, "episode"), 4)
        preview(f"Single library episodes {field} after", rule(field, "gt", day, "episode"), 20)

    def saved(key, title, definition, want):
        created = sim.api("POST", "/api/v2/collections", {
            "name": title, "collection_type": "smart", "query_definition": definition}, user="casey")
        cid = created["id"]
        sim.data[key] = cid
        check(title + " saved count", get("collections/" + cid)["item_count"], want)
        result = get("catalog?" + urlencode({"source": "user_collection", "collection_id": cid, "limit": 24}))
        check(title + " saved list and total", [len(result["items"]), result["total"]], [want, want])

    saved("movies", "Added on November 3", movie_def, 3)
    saved("episodes", "Episodes added on November 3", epi_def, 4)
    saved("watched", "Episodes watched on November 3", watched_def, 4)
    saved("latest", "Shows with new episodes on November 3", latest_def, 1)
    saved("after", "Added after November 3", rule("added_at", "gt", day), 1)
    admin = sim.api("POST", "/api/v2/admin/collections", {"title": "November 3 movies", "collection_type": "smart",
        "library_ids": [str(movies)], "query_definition": movie_def})
    sim.data["admin"] = admin["id"]
    path = "/api/v2/catalog?" + urlencode({"source":"library_collection", "collection_id":admin["id"], "limit":24})

    def first_page():
        # The first async smart count refresh can invalidate an in-flight read.
        response = sim.raw("GET", path, user="casey")
        if response.status == 400 and response.json()["type"].endswith("/invalid_cursor"):
            sim.note("Smart collection source changed during the first read. Retrying page one.")
            return None
        assert response.status == 200, response.status
        return response.json()

    listed = sim.wait_for(first_page, timeout=10, what="the saved smart collection to settle")
    check("Library collection", [len(listed["items"]), listed["total"]], [3,3])
    advanced = get("catalog?" + urlencode({"library_id": movies, "type": "movie", "groups": json.dumps(movie_def["groups"]), "sort":"title"}))
    check("Advanced library filter", [len(advanced["items"]), advanced["total"]], [3,3])

    home = "Movies added on November 3"
    sim.api("POST", "/api/v2/admin/sections", {"scope":"home", "section_type":"custom_filter",
        "title":home, "item_limit":12, "enabled":True, "position":0, "config":movie_def})
    layout = get("home/sections")
    row = next(s for s in layout["sections"] if s["title"] == home)
    items = get("home/sections/" + row["id"] + "/items")
    check("Home smart row", [len(items["items"]), items["total_count"]], [3,3])
    # The compatibility API pages a server smart collection as a BoxSet.
    boxes = sim.jf("GET", "/Items?IncludeItemTypes=BoxSet&Recursive=true", user="casey")
    listed = (boxes.json() or {}).get("Items") or []
    box = next((x for x in listed if x.get("Name") == "November 3 movies"), None)
    if box:
        children = sim.jf("GET", "/Items?ParentId=" + box["Id"], user="casey").json() or {}
        check("Jellyfin BoxSet items and total", [len(children.get("Items", [])), children.get("TotalRecordCount")], [3,3])
    else:
        sim.note(f"BoxSet unavailable (HTTP {boxes.status})")
    sim.data["checks"] = all(passed)
    sim.note(f"{sum(passed)} of {len(passed)} checks matched the intended calendar behavior")
