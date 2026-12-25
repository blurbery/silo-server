"""Deletes the book's EPUB and scans twice, with the 24-hour hold passed in between."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "lib"))
from simkit import Sim

sim = Sim()
file_id = sim.data["files"]["epub"]


def rows():
    return sim.psql(f"SELECT missing_since IS NOT NULL FROM media_files WHERE id = {file_id}")


os.remove(sim.psql(f"SELECT file_path FROM media_files WHERE id = {file_id}")[0][0])
sim.scan("Ebooks")
sim.note(f"after the first scan the EPUB's row is marked missing: {rows()}")
places = f"SELECT count(*) FROM ebook_reader_progress WHERE content_id = '{sim.item('The Glass Causeway')}'"
sim.note(f"saved places in the book then: {sim.psql(places)[0][0]}")
sim.psql(f"UPDATE media_files SET missing_since = missing_since - interval '25 hours' WHERE id = {file_id}")
sim.scan("Ebooks")
sim.note(f"after the second scan the EPUB's row is gone: {not rows()}; saved places in the book: {sim.psql(places)[0][0]}")
