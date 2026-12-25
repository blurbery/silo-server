WATCHED = 240


def setup(sim):
    """Marks the same 240 films watched for three accounts, an hour apart in title order."""
    films = sim.psql("SELECT content_id, title FROM media_items WHERE type = 'movie' AND status = 'matched' AND title <> 'The Long Tramway' ORDER BY title")[:WATCHED]
    if len(films) != WATCHED:
        films = sim.psql(f"SELECT content_id, title FROM media_items WHERE type = 'movie' ORDER BY title LIMIT {WATCHED}")
    ids = [f[0] for f in films]
    for user in ("casey", "robin", "sasha"):
        if user != "casey":
            sim.create_user(user)
        for n in range(0, len(ids), 100):
            sim.api("PATCH", "/api/v2/watched", {"watched": ids[n:n + 100]}, user)
    # Marking stamps every film with the same moment; spread them so the order is the same on both sides.
    sim.psql("UPDATE user_watch_history h SET watched_at = date_trunc('hour', now()) - interval '1 hour' * o.n FROM"
             " (SELECT content_id, row_number() OVER (ORDER BY title) AS n FROM media_items WHERE type = 'movie') o WHERE o.content_id = h.media_item_id")
    sim.data["films"] = [{"id": i, "title": t} for i, t in films]
    sim.note(f"films in each history: {sorted({r[0] for r in sim.psql('SELECT count(*) FROM user_watch_history GROUP BY profile_id')})}")
