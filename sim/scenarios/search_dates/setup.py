"""Compare relevance and title sort on the two synthetic issue 7438 servers."""
import json
from urllib.parse import urlencode


def setup(sim):
    sim.psql("ALTER DATABASE silo SET timezone TO 'America/New_York'")
    sim.restart()
    assert sim.psql("SHOW timezone")[0][0] == "America/New_York"
    sim.psql("""
        UPDATE media_items SET created_at = CASE title
          WHEN 'Amber Harbour' THEN '2024-11-03 00:00:00-04'::timestamptz
          WHEN 'Copper Harbour' THEN '2024-11-03 12:00:00-05'::timestamptz
          WHEN 'Velvet Harbour' THEN '2024-11-03 23:59:59.999999-05'::timestamptz
          WHEN 'Hollow Harbour' THEN '2024-11-04 00:00:00-05'::timestamptz
          ELSE '2024-11-01 10:00:00-04'::timestamptz END
          WHERE type='movie';
        UPDATE media_item_libraries ml SET first_seen_at=mi.created_at FROM media_items mi
          WHERE ml.content_id=mi.content_id AND mi.type='movie';
    """)
    day = "2024-11-03"
    checks = []
    for op, value, expected in [
        ("between", [day, day], ["Amber Harbour", "Copper Harbour", "Velvet Harbour"]),
        ("gt", day, ["Hollow Harbour"]),
        ("gt", day + "T00:00:00-04:00", ["Copper Harbour", "Hollow Harbour", "Velvet Harbour"]),
    ]:
        groups = [{"match": "all", "rules": [{"field": "added_at", "op": op, "value": value}]}]
        same_query = []
        for method in ("GET", "POST"):
            for sort in ("", "title"):
                args = {"q": "Harbour", "type": "movie", "groups": groups, "limit": 10}
                if sort:
                    args["sort"] = sort
                if method == "GET":
                    args["groups"] = json.dumps(groups)
                    result = sim.api(method, "/api/v2/catalog?" + urlencode(args), user="casey")
                else:
                    result = sim.api(method, "/api/v2/catalog/query", args, user="casey")
                found = (sorted(i["title"] for i in result["items"]), result["total"])
                same_query.append(found)
                checks.append(sim.expect(f"{method} {sort or 'default relevance'} {op} {value}",
                                         found == (expected, len(expected)), str(found)))
        assert len(set((tuple(titles), total) for titles, total in same_query)) == 1, same_query
    sim.note(f"{sum(checks)} of {len(checks)} calendar expectations matched")
    if sim.side == "after":
        assert all(checks)
