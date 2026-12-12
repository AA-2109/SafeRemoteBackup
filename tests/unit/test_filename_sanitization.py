"""Unit: filename sanitization the upload route relies on.

The route runs werkzeug's secure_filename first, rejects an empty
result (M2), then routes by extension. These tests pin the combined
behaviour for hostile/odd names: traversal must never survive, and
the sanitized name must route where a user would expect.
"""
import os

import pytest
from werkzeug.utils import secure_filename

BASE = "/uploads"


@pytest.mark.parametrize("raw,expected", [
    ("photo.jpg", "photo.jpg"),
    ("PHOTO.JPG", "PHOTO.JPG"),            # case preserved for display
    ("my photo (1).jpg", "my_photo_1.jpg"),
    ("../../etc/passwd", "etc_passwd"),    # traversal stripped
    ("..\\..\\win.ini", "win.ini"),        # windows traversal stripped
    ("a/b/c.txt", "a_b_c.txt"),
    ("résumé.pdf", "resume.pdf"),          # accents folded
    ("файл.txt", "txt"),                   # non-ASCII stem dropped
    ("file:name?.txt", "filename.txt"),
    ("file|name.txt", "filename.txt"),
    ("  spaced.txt  ", "spaced.txt"),
    ("-leading.txt", "-leading.txt"),
    ("_under.txt", "under.txt"),
    ("file.", "file"),
    ("file..txt", "file..txt"),
    (".hidden.txt", "hidden.txt"),
    ("name\x00.txt", "name.txt"),          # NUL removed
    ("tab\tname.txt", "tab_name.txt"),
    ("emoji😀.png", "emoji.png"),
    ("photo.jpg ", "photo.jpg"),
    ("photo .jpg", "photo_.jpg"),
    ("a.b.c.d.txt", "a.b.c.d.txt"),
    ("archive.tar.gz", "archive.tar.gz"),
])
def test_secure_filename_output(raw, expected):
    assert secure_filename(raw) == expected


@pytest.mark.parametrize("raw", ["...", ".", "..", "", "   ", "😀😀", "///"])
def test_symbol_only_names_sanitize_to_empty(raw):
    # The route turns this into a per-file "invalid filename" error.
    assert secure_filename(raw) == ""


@pytest.mark.parametrize("raw,folder", [
    ("../../etc/photo.jpg", "photos"),
    ("..\\..\\evil\\song.mp3", "music"),
    ("my photo (1).jpg", "photos"),
    ("résumé.pdf", "documents"),
    ("archive.TAR.GZ", "archives"),
    (".tar.gz", "archives"),
    (".jpg", "unknown_format_files"),  # sanitizes to bare "jpg", no dot
    ("файл.txt", "unknown_format_files"),  # sanitizes to bare "txt"
    ("photo.jpg ", "photos"),
    ("noext", "unknown_format_files"),
])
def test_sanitized_name_routes_safely(utils_mod, raw, folder):
    safe = secure_filename(raw)
    assert "/" not in safe and "\\" not in safe
    assert utils_mod.get_folder_name_str(safe, base=BASE) == \
        os.path.join(BASE, folder)
