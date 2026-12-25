import os
import uuid

from media import picture

MATCHED, UNMATCHED, COLLECTION = "Amber Harbour", "Lantern Tramway", "Rainy Sunday"


def form(**parts):
    """A multipart body; bytes become a JPEG file part."""
    mark, body = uuid.uuid4().hex, b""
    for name, value in parts.items():
        head = f'--{mark}\r\nContent-Disposition: form-data; name="{name}"'
        if isinstance(value, bytes):
            body += f'{head}; filename="{name}.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'.encode() + value + b"\r\n"
        else:
            body += f"{head}\r\n\r\n{value}\r\n".encode()
    return body + f"--{mark}--\r\n".encode(), {"Content-Type": f"multipart/form-data; boundary={mark}"}


def posters(sim):
    films = dict(sim.psql(f"SELECT title, coalesce(nullif(poster_path, ''), 'none') FROM media_items WHERE title IN ('{MATCHED}', '{UNMATCHED}')"))
    collection = sim.psql(f"SELECT coalesce(nullif(poster_url, ''), 'none') FROM user_personal_collections WHERE name = '{COLLECTION}'")[0][0]
    return {**films, COLLECTION: collection}


def setup(sim):
    # The harness names the artwork folder in the environment, and Silo refuses to move storage the
    # environment manages. Keep the same folder as an ordinary saved setting instead.
    old, new = os.path.join(sim.work, "data", "artwork"), os.path.join(sim.work, "data", "artwork-new")
    sim.stop()
    sim.psql(f"INSERT INTO server_settings (key, value) VALUES ('artwork.local_path', '{old}') ON CONFLICT (key) DO UPDATE SET value = excluded.value")
    sim.start({"SILO_ARTWORK_PATH": None})
    os.makedirs(new, mode=0o700, exist_ok=True)

    # The request Edit Metadata sends for an uploaded poster.
    for title, seed in ((MATCHED, 555), (UNMATCHED, 557)):
        body, headers = form(type="poster", image=picture("My own poster", seed, (600, 900)))
        sim.api("POST", f"/api/v2/admin/items/{sim.item(title)}/images/upload", body, headers=headers)
    made = sim.api("POST", "/api/v2/collections", {"name": COLLECTION}, "casey")
    body, headers = form(poster=picture("My own collection", 559, (600, 900)))
    sim.api("PUT", f"/api/v2/collections/{made['id']}/poster", body, "casey", headers=headers)
    sim.data.update(films=[MATCHED, UNMATCHED], collection=made["id"], old=old, new=new)
    first = posters(sim)
    sim.expect("three uploaded images are stored", "none" not in first.values(), ", ".join(first))
    sim.data["uploaded"] = first
