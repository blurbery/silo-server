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


def samples(tmp):
    """One-minute sources at three resolutions, and a ten-minute film with two languages."""
    clips = []
    for name, size, codec in (("1080", "1920x1080", ["libx264", "-preset", "ultrafast"]), ("720", "1280x720", ["libx264", "-preset", "ultrafast"]),
                              ("2160", "3840x2160", ["libx265", "-preset", "ultrafast", "-x265-params", "log-level=error"])):
        path = f"{tmp}/{name}.mkv"
        ffmpeg("-f", "lavfi", "-i", f"smptebars=s={size}:r=1:d=60", "-f", "lavfi", "-i", "sine=frequency=330:duration=60",
               "-c:v", *codec, "-pix_fmt", "yuv420p", "-g", "2", "-c:a", "aac", "-b:a", "32k", "-shortest", path)
        clips.append(path)
    return clips


def feature(folder):
    base = f"{folder}/The Long Tramway (2019)"
    os.makedirs(folder, exist_ok=True)
    write(f"{folder}/subs.srt", "".join(f"{n + 1}\n00:{n // 6:02d}:{n % 6 * 10:02d},000 --> 00:{n // 6:02d}:{n % 6 * 10 + 6:02d},000\nLine {n + 1}\n\n" for n in range(60)))
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=854x480:r=24:d=600", "-f", "lavfi", "-i", "sine=frequency=440:duration=600", "-f", "lavfi", "-i", "sine=frequency=1000:duration=600",
           "-i", f"{folder}/subs.srt", "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "48",
           "-c:a", "aac", "-b:a", "96k", "-c:s", "srt", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra", "-metadata:s:s:0", "language=eng",
           "-disposition:a:0", "default", f"{base}.mkv")
    os.remove(f"{folder}/subs.srt")
    write(f"{folder}/movie.nfo", nfo("movie", "The Long Tramway", 2019, 900))
    art(folder, "The Long Tramway", 900)


def movie(root, clips, n):
    title = f"{FIRST[n % 16]} {SECOND[n // 16]}"
    year = 1962 + n * 7 % 63
    folder = f"{root}/movies/{title} ({year})"
    os.makedirs(folder, exist_ok=True)
    # The title goes into the file so that no two files are identical.
    ffmpeg("-i", clips[n % 3], "-map", "0", "-c", "copy", "-metadata", f"title={title}", f"{folder}/{title} ({year}).mkv")
    if n < MOVIES - 1 - UNTAGGED:
        write(f"{folder}/movie.nfo", nfo("movie", title, year, n + 1))
        art(folder, title, n + 1, fanart=n < 24)


def shows(root, clips):
    for s, (title, year, seasons, episodes) in enumerate((("Harbour Semaphore", 2016, 2, 6), ("The Quiet Foundry", 2021, 3, 4))):
        base = f"{root}/shows/{title} ({year})"
        art(base, title, 700 + s)
        write(f"{base}/tvshow.nfo", nfo("tvshow", title, year, 700 + s))
        for season in range(1, seasons + 1):
            art(base, f"Season {season}", 720 + 10 * s + season, fanart=False, poster=f"season{season:02d}-poster.jpg")
            for e in range(1, episodes + 1):
                name = f"{base}/Season {season:02d}/{title} - S{season:02d}E{e:02d}"
                os.makedirs(os.path.dirname(name), exist_ok=True)
                ffmpeg("-i", clips[s], "-map", "0", "-c", "copy", "-metadata", f"title={title} {season}x{e}", f"{name}.mkv")
                write(f"{name}.nfo", f"<episodedetails>\n  <title>Chapter {(season - 1) * episodes + e}</title>\n  <season>{season}</season>\n  <episode>{e}</episode>\n"
                                     f"  <aired>{year + season - 1}-03-{e:02d}</aired>\n  <plot>A made-up episode for a test library.</plot>\n</episodedetails>\n")


def chapters(seed, count, paragraphs):
    for c in range(1, count + 1):
        yield f"Chapter {c}", [" ".join(WORDS[(seed + c * 5 + p * 3 + i) % len(WORDS)] for i in range(70)).capitalize() + "." for p in range(paragraphs)]


def epub(path, title, author, seed):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pages = list(chapters(seed, 12, 14))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        ids = [f"c{i}" for i in range(1, len(pages) + 1)]
        z.writestr("OEBPS/content.opf", f'<?xml version="1.0" encoding="UTF-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">urn:sim:{seed}</dc:identifier><dc:title>{escape(title)}</dc:title><dc:creator>{escape(author)}</dc:creator><dc:language>en</dc:language><dc:subject>Fiction</dc:subject><dc:date>2020-01-01</dc:date><meta property="dcterms:modified">2020-01-01T00:00:00Z</meta><meta name="cover" content="cover"/></metadata><manifest><item id="cover" href="cover.jpg" media-type="image/jpeg" properties="cover-image"/><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
                   + "".join(f'<item id="{i}" href="{i}.xhtml" media-type="application/xhtml+xml"/>' for i in ids) + "</manifest><spine>" + "".join(f'<itemref idref="{i}"/>' for i in ids) + "</spine></package>")
        page = '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>{0}</title></head><body>{1}</body></html>'
        z.writestr("OEBPS/nav.xhtml", page.format("Contents", '<nav epub:type="toc"><ol>' + "".join(f'<li><a href="{i}.xhtml">{h}</a></li>' for i, (h, _) in zip(ids, pages)) + "</ol></nav>"))
        for i, (heading, text) in zip(ids, pages):
            z.writestr(f"OEBPS/{i}.xhtml", page.format(heading, f"<h1>{heading}</h1>" + "".join(f"<p>{p}</p>" for p in text)))
        z.writestr("OEBPS/cover.jpg", picture(title, seed, (600, 900)))


def pdf(path, title, author, seed):
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for heading, text in chapters(seed, 12, 4):
        words, lines = " ".join(text).split(), [heading, ""]
        lines += [" ".join(words[i:i + 11]) for i in range(0, len(words), 11)]
        stream = "BT /F1 13 Tf 60 780 Td 19 TL " + " ".join(f"({line}) '" for line in lines) + " ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    objects.append(f"<< /Title ({title}) /Author ({author}) >>")
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info {len(objects)} 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(out)


def books(root):
    # One book in two formats, and more in each folder of the library.
    folder = f"{root}/ebooks/Edie Quill/The Glass Causeway"
    epub(f"{folder}/The Glass Causeway.epub", "The Glass Causeway", "Edie Quill", 801)
    pdf(f"{folder}/The Glass Causeway.pdf", "The Glass Causeway", "Edie Quill", 801)
    for where, seed, title, author in (("ebooks", 802, "Notes from the Viaduct", "Edie Quill"), ("ebooks", 803, "A Ledger of Gulls", "Hugo Lathe"), ("ebooks", 804, "Nine Slate Roofs", "Iris Vane"),
                                       ("ebooks-second", 805, "The Second Shelf", "Greta Pell"), ("ebooks-second", 806, "Lamps for the Regatta", "Greta Pell")):
        epub(f"{root}/{where}/{author}/{title}/{title}.epub", title, author, seed)


def audiobooks(root):
    """An hour-long M4B with chapters, and a book of three MP3 files."""
    title, author = "The Lamp Keeper", "Celia Marchbank"
    folder = f"{root}/audiobooks/{author}/{title}"
    os.makedirs(folder, exist_ok=True)
    with open(f"{folder}/cover.jpg", "wb") as f:
        f.write(picture(title, 850, (600, 600)))
    meta = f"{folder}/chapters.txt"
    write(meta, f";FFMETADATA1\ntitle={title}\nalbum={title}\nartist={author}\nalbum_artist={author}\ncomposer=Jonah Thackery\ngenre=Fiction\n"
          + "".join(f"[CHAPTER]\nTIMEBASE=1/1\nSTART={c * 360}\nEND={(c + 1) * 360}\ntitle=Chapter {c + 1}\n" for c in range(10)))
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=22050:duration=3600", "-i", meta, "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
           "-c:a", "aac", "-b:a", "32k", "-movflags", "+faststart", "-f", "mp4", f"{folder}/{title}.m4b")
    os.remove(meta)
    title, author = "Three Bells", "Felix Amberley"
    folder = f"{root}/audiobooks/{author}/{title}"
    os.makedirs(folder, exist_ok=True)
    with open(f"{folder}/cover.jpg", "wb") as f:
        f.write(picture(title, 851, (600, 600)))
    for part in range(1, 4):
        ffmpeg("-f", "lavfi", "-i", f"sine=frequency={200 + 60 * part}:sample_rate=22050:duration=600", "-c:a", "libmp3lame", "-b:a", "32k", "-metadata", f"title=Part {part}",
               "-metadata", f"album={title}", "-metadata", f"artist={author}", "-metadata", f"track={part}/3", f"{folder}/{part:02d} - Part {part}.mp3")


def main(root):
    tmp = os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "samples")
    os.makedirs(tmp, exist_ok=True)
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        jobs = [pool.submit(feature, f"{root}/movies/The Long Tramway (2019)"), pool.submit(audiobooks, root), pool.submit(books, root)]
        clips = pool.submit(samples, tmp).result()
        jobs.append(pool.submit(shows, root, clips))
        jobs += [pool.submit(movie, root, clips, n) for n in range(MOVIES - 1)]
        for job in jobs:
            job.result()
    print(f"{sum(len(names) for _, _, names in os.walk(root))} files in {root}")


if __name__ == "__main__":
    main(sys.argv[1])
