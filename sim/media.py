#!/usr/bin/env python3
"""Writes a synthetic movie library: 22 genres of 30 titles, each with an NFO."""
import os
import sys

GENRES = ["Action", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama",
          "Family", "Fantasy", "History", "Horror", "Musical", "Mystery", "Romance", "Short", "Sport",
          "Superhero", "Suspense", "Thriller", "War", "Western"]
FIRST = ["Amber", "Autumn", "Broken", "Copper", "Distant", "Early", "Empty", "Faded", "Glass", "Golden",
         "Hidden", "Hollow", "Iron", "Last", "Little", "Lost", "Marble", "Midnight", "Narrow", "Northern",
         "Paper", "Quiet", "Restless", "Salt", "Silent", "Silver", "Sleeping", "Southern", "Velvet", "Winter"]
SECOND = ["Anchor", "Arcade", "Bridge", "Canyon", "Circus", "Corner", "Current", "Garden", "Harbour", "Island",
          "Journey", "Lantern", "Melody", "Mirror", "Orchard", "Parade", "Racer", "Shield", "Signal", "Tunnel",
          "Valley", "Wagon"]
YEAR = 2021


def main(root, sample, art, posters):
    number = 0
    for g, genre in enumerate(GENRES):
        for first in FIRST:
            title = f"{first} {SECOND[g]}"
            name = f"{title} ({YEAR})"
            d = os.path.join(root, "MOVIES", name)
            os.makedirs(d, exist_ok=True)
            for src, dst in ((sample, name + ".mkv"), (f"{art}/poster{number % posters}.jpg", "poster.jpg"),
                             (f"{art}/fanart{number % posters}.jpg", "fanart.jpg")):
                with open(src, "rb") as r, open(os.path.join(d, dst), "wb") as w:
                    w.write(r.read())
            with open(os.path.join(d, "movie.nfo"), "w") as f:
                f.write(f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <title>{title}</title>
  <year>{YEAR}</year>
  <plot>A synthetic title for a test library.</plot>
  <genre>{genre}</genre>
  <uniqueid type="tmdb" default="true">{99910001 + number}</uniqueid>
</movie>
""")
            number += 1
    print(number, "titles")


main(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]))
