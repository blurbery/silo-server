#!/usr/bin/env python3
"""Writes a synthetic library: eight four-episode shows and five films, each
with an NFO and generated artwork. Usage: media.py <root> <sample.mkv> <art>"""
import os
import shutil
import sys

SHOWS = ["Northwind", "Harbour Lights", "Paper Moons", "Glass Orchard", "Old Compass", "Quiet Engine", "Salt Road", "Winter Atlas"]
FILMS = ["Lantern Street", "The Long Ferry", "Copper Valley", "Second Orbit", "Blue Static"]
YEAR = 2021


def nfo(path, root, title, number):
    with open(path, "w") as f:
        f.write(f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<{root}>
  <title>{title}</title>
  <year>{YEAR}</year>
  <plot>A synthetic title for a test library.</plot>
  <genre>Drama</genre>
  <uniqueid type="tmdb" default="true">{number}</uniqueid>
</{root}>
""")


def main(root, sample, art):
    for n, title in enumerate(SHOWS):
        d = f"{root}/TV/{title} ({YEAR})"
        os.makedirs(d + "/Season 01")
        for e in range(1, 5):
            shutil.copy(sample, f"{d}/Season 01/{title} - S01E0{e}.mkv")
        nfo(d + "/tvshow.nfo", "tvshow", title, 99910001 + n)
        shutil.copy(f"{art}/poster{n}.jpg", d + "/poster.jpg")
    for n, title in enumerate(FILMS):
        d = f"{root}/Movies/{title} ({YEAR})"
        os.makedirs(d)
        shutil.copy(sample, f"{d}/{title} ({YEAR}).mkv")
        nfo(d + "/movie.nfo", "movie", title, 99920001 + n)
        shutil.copy(f"{art}/poster{n + len(SHOWS)}.jpg", d + "/poster.jpg")


main(*sys.argv[1:])
