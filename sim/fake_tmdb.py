#!/usr/bin/env python3
"""A stand-in for api.themoviedb.org serving one made-up long-running series.

Like TMDB's /tv/{id}, the series' `credits` hold only the latest season's
cast (here none, as on a series that credits no cast for its current season),
and `aggregate_credits` hold the whole run. Sub-resources are returned only
when the request names them in append_to_response. Every other path answers
with an empty result page. Names and ids are invented.
"""

import argparse
import json
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SERIES_ID = 900001

# (name, most-credited character, episodes, other character, episodes, billing order)
CAST = [
    ("Marian Holt", "Peggy Arkwright", 2840, None, 0, 31),
    ("Desmond Okoro", "Frank Bellamy", 2615, "Young Frank", 12, 44),
    ("Agnes Whitlow", "Dot Marsh", 2390, None, 0, 18),
    ("Ravi Menon", "Dr. Anil Kapoor", 1975, None, 0, 52),
    ("Colette Byrne", "Sheila Bellamy", 1820, None, 0, 9),
    ("Tomasz Zielinski", "Jan Kowal", 1544, None, 0, 63),
    ("Imogen Fairweather", "Rosie Arkwright", 1310, "Baby Rosie", 40, 27),
    ("Leroy Baptiste", "Winston Clarke", 1102, None, 0, 70),
    ("Hattie Longford", "Edna Pym", 960, None, 0, 5),
    ("Callum Reid", "PC Stuart Naylor", 731, None, 0, 88),
    ("Yusuf Demir", "Kemal Aydin", 508, None, 0, 12),
    ("Beatrix Vane", "Lady Hartington", 6, None, 0, 0),
    ("Oskar Lind", "Ferry Captain", 2, None, 0, 1),
]


def aggregate_cast():
    out = []
    for i, (name, role, eps, other, other_eps, order) in enumerate(CAST):
        roles = [{"character": role, "episode_count": eps}]
        if other:
            roles.insert(0, {"character": other, "episode_count": other_eps})
        out.append({
            "id": 5000 + i, "name": name, "profile_path": f"/sim-person-{i:02d}.jpg",
            "order": order, "total_episode_count": eps + other_eps, "roles": roles,
        })
    # TMDB lists aggregate cast by billing order.
    return sorted(out, key=lambda m: m["order"])


def series():
    return {
        "id": SERIES_ID,
        "name": "Harbour Street",
        "original_name": "Harbour Street",
        "tagline": "Everyone knows everyone on Harbour Street.",
        "overview": "The lives of the families of a harbour town, told in four episodes a week since 1986.",
        "poster_path": "/sim-poster.jpg",
        "backdrop_path": "/sim-backdrop.jpg",
        "first_air_date": "1986-02-18",
        "last_air_date": "2026-12-10",
        "episode_run_time": [30],
        "number_of_seasons": 41,
        "number_of_episodes": 7214,
        "original_language": "en",
        "genres": [{"id": 10766, "name": "Soap"}, {"id": 18, "name": "Drama"}],
        "origin_country": ["GB"],
        "vote_average": 6.4,
        "vote_count": 212,
        "status": "Returning Series",
        "networks": [{"id": 90001, "name": "Channel North"}],
        "seasons": [
            {"season_number": n, "name": f"Series {n}", "episode_count": 176,
             "air_date": f"{1985 + n}-01-02", "poster_path": "/sim-poster.jpg"}
            for n in (39, 40, 41)
        ],
        "created_by": [{"id": 7001, "name": "Judith Amery", "profile_path": "/sim-person-90.jpg"}],
    }


APPENDED = {
    "credits": lambda: {"cast": [], "crew": []},
    "aggregate_credits": lambda: {"cast": aggregate_cast(), "crew": []},
    "external_ids": lambda: {"imdb_id": "tt9000001", "tvdb_id": 900001},
    "recommendations": lambda: {"page": 1, "results": [], "total_pages": 0, "total_results": 0},
    "content_ratings": lambda: {"results": [{"iso_3166_1": "US", "rating": "TV-14"}]},
    "keywords": lambda: {"results": []},
}


class Handler(BaseHTTPRequestHandler):
    log_path = None

    def do_GET(self):
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path.rstrip("/")
        appended = [n for n in query.get("append_to_response", [""])[0].split(",") if n]
        with open(self.log_path, "a") as f:
            f.write(f"{path} append_to_response={','.join(appended)}\n")
        if path == f"/3/tv/{SERIES_ID}":
            body = series()
            for name in appended:
                if name in APPENDED:
                    body[name] = APPENDED[name]()
        elif path == f"/3/tv/{SERIES_ID}/aggregate_credits":
            body = APPENDED["aggregate_credits"]()
        elif path == f"/3/tv/{SERIES_ID}/content_ratings":
            body = APPENDED["content_ratings"]()
        elif path == f"/3/tv/{SERIES_ID}/external_ids":
            body = APPENDED["external_ids"]()
        else:
            body = {"page": 1, "results": [], "total_pages": 0, "total_results": 0}
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cert", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--port", type=int, default=443)
    args = ap.parse_args()
    Handler.log_path = args.log
    open(args.log, "w").close()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(args.cert, args.key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
