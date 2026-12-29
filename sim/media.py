#!/usr/bin/env python3
"""Makes the synthetic libraries under the folder given: made-up titles,
generated pictures, tones and text. Needs ffmpeg and Pillow."""
import io
import os
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from xml.sax.saxutils import escape

from PIL import Image, ImageDraw, ImageFont

FIRST = ["Amber", "Copper", "Velvet", "Hollow", "Saffron", "Marble", "Cobalt", "Thistle", "Lantern", "Paper", "Juniper", "Granite", "Willow", "Cinder", "Opal", "Tidal"]
SECOND = ["Harbour", "Orchard", "Meridian", "Causeway", "Almanac", "Viaduct", "Conservatory", "Lighthouse", "Quarry", "Observatory", "Regatta", "Turnpike", "Archipelago", "Foundry", "Semaphore", "Tramway"]
GENRES = ["Action", "Adventure", "Animation", "Comedy", "Crime", "Drama", "Fantasy", "History", "Horror", "Mystery", "Romance", "Science Fiction"]
STUDIOS = ["Tin Kettle Pictures", "Northfold Films", "Blue Heron Studio", "Ninth Parallel", "Moss & Fern", "Old Quay Media", "Halfpenny Productions", "Clear Signal"]
PEOPLE = ["Ada Fernsby", "Bram Holloway", "Celia Marchbank", "Dov Tarrant", "Edie Quill", "Felix Amberley", "Greta Pell", "Hugo Lathe", "Iris Vane", "Jonah Thackery"]
RATINGS = ["G", "PG", "PG-13", "R"]
MOVIES, UNTAGGED = 250, 10  # the last few have no NFO and stay unmatched
WORDS = "the lamp keeper counted every boat that crossed the narrow water before the morning bell and wrote each name in a green ledger while gulls circled above the slate roofs of the quiet harbour town".split()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-loglevel", "error", *args], check=True)


def picture(title, seed, size):
    w, h = size
    hue = seed * 47 % 360
    top, low = Image.new("HSV", (1, 1), (hue * 255 // 360, 150, 170)), Image.new("HSV", (1, 1), ((hue + 50) % 360 * 255 // 360, 190, 60))
    a, b = top.convert("RGB").getpixel((0, 0)), low.convert("RGB").getpixel((0, 0))
    strip = Image.new("RGB", (1, 16))
    for y in range(16):
        strip.putpixel((0, y), tuple(a[i] + (b[i] - a[i]) * y // 15 for i in range(3)))
    image = strip.resize(size, Image.Resampling.BILINEAR)
    draw = ImageDraw.Draw(image)
    r = min(w, h) // 3
    x, y = w * (seed * 37 % 70 + 15) // 100, h * 38 // 100
    draw.ellipse((x - r, y - r, x + r, y + r), outline=(255, 255, 255), width=3)
    font = ImageFont.load_default(size=max(20, w // 11))
    draw.multiline_text((w // 14, h * 7 // 10), title.replace(" ", "\n", 2), fill=(255, 255, 255), font=font)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=82)
    return out.getvalue()


def art(folder, title, seed, fanart=True, poster="poster.jpg"):
    os.makedirs(folder, exist_ok=True)
    with open(f"{folder}/{poster}", "wb") as f:
        f.write(picture(title, seed, (400, 600)))
    if fanart:
        with open(f"{folder}/fanart.jpg", "wb") as f:
            f.write(picture("", seed + 3, (1280, 720)))


def tags(name, values):
    return "".join(f"  <{name}>{escape(v)}</{name}>\n" for v in values)


def nfo(root, title, year, seed, extra=""):
    genres = [GENRES[(seed + k * (3 + seed % 4)) % len(GENRES)] for k in range(2 + seed % 3)]
    actors = "".join(f"  <actor><name>{PEOPLE[(seed + k) % len(PEOPLE)]}</name><role>Role {k + 1}</role><order>{k}</order></actor>\n" for k in range(3))
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<{root}>\n  <title>{escape(title)}</title>\n  <year>{year}</year>\n'
            f"  <premiered>{year}-{seed % 12 + 1:02d}-{seed % 27 + 1:02d}</premiered>\n"
            f"  <plot>A made-up title for a test library: {' '.join(WORDS[seed % 9:seed % 9 + 18])}.</plot>\n  <mpaa>{RATINGS[seed % 4]}</mpaa>\n"
            f"  <rating>{5 + seed % 45 / 10:.1f}</rating>\n  <runtime>{80 + seed % 60}</runtime>\n"
            + tags("genre", dict.fromkeys(genres)) + tags("studio", [STUDIOS[seed % len(STUDIOS)]]) + tags("director", [PEOPLE[seed * 3 % len(PEOPLE)]])
            + actors + extra + f'  <uniqueid type="tmdb" default="true">{99900000 + seed}</uniqueid>\n</{root}>\n')
