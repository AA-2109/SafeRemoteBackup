"""Unit: extension -> folder routing (utils.get_folder_name_str)."""
import os

import pytest

BASE = "/uploads"

# Every extension configured in settings.folders_dict.
ROUTING = [
    ("photos", ["jpg", "jpeg", "png", "gif", "bmp", "heic"]),
    ("videos", ["mp4", "avi", "mkv", "mov"]),
    ("documents", ["pdf", "doc", "docx", "txt", "xls", "xlsx"]),
    ("logs", ["log"]),
    ("configuration", ["cfg", "ini", "conf"]),
    ("books", ["epub", "fb2"]),
    ("music", ["mp3", "aac", "m4a", "flac", "wav", "alac"]),
    ("archives", ["zip", "rar", "tar", "tar.bz", "tar.bz2", "tar.gz"]),
]
ALL_EXTENSIONS = [(folder, ext) for folder, exts in ROUTING for ext in exts]


@pytest.mark.parametrize("folder,ext", ALL_EXTENSIONS)
def test_every_configured_extension_routes(utils_mod, folder, ext):
    result = utils_mod.get_folder_name_str(f"file.{ext}", base=BASE)
    assert result == os.path.join(BASE, folder)


@pytest.mark.parametrize("folder,ext", ALL_EXTENSIONS)
def test_extension_matching_is_case_insensitive(utils_mod, folder, ext):
    result = utils_mod.get_folder_name_str(f"FILE.{ext.upper()}", base=BASE)
    assert result == os.path.join(BASE, folder)


@pytest.mark.parametrize("filename,folder", [
    ("Photo.JpG", "photos"),
    ("movie.MkV", "videos"),
    ("backup.Tar.Gz", "archives"),
    ("backup.TAR.BZ2", "archives"),
    ("song.FLAC", "music"),
    ("book.EPUB", "books"),
])
def test_mixed_case_extensions(utils_mod, filename, folder):
    assert utils_mod.get_folder_name_str(filename, base=BASE) == \
        os.path.join(BASE, folder)


@pytest.mark.parametrize("filename", [
    "README",                 # no extension
    "file.",                  # trailing dot, empty extension
    "file.unknownext",        # unconfigured extension
    "file.gz",                # gz alone is not configured (only tar.gz)
    "file.bz2",               # bz2 alone is not configured
    "file.tar.xz",            # multi-part but not configured
    "file.jpg.exe",           # last extension wins
    ".hidden",                # dotfile without extension
    "jpg",                    # extension-looking name, no dot
    "file. jpg",              # space after dot
    "file.jpg ",              # trailing space (sanitizer strips it first)
    "file..unknownext",
    "",
])
def test_unknown_or_missing_extension(utils_mod, filename):
    assert utils_mod.get_folder_name_str(filename, base=BASE) == \
        os.path.join(BASE, "unknown_format_files")


@pytest.mark.parametrize("filename,folder", [
    ("archive.tar.gz", "archives"),     # multi-part beats single-part
    ("archive.tar.bz2", "archives"),
    ("archive.tar.bz", "archives"),
    ("a.b.c.tar.gz", "archives"),
    (".tar.gz", "archives"),
    ("tar.gz", "archives"),      # bare multi-part name, no stem
    ("tar.bz2", "archives"),
    ("photo.backup.jpg", "photos"),     # only last extension matters
    ("notes.txt.log", "logs"),
    ("config.ini.bak", "unknown_format_files"),
    (".hidden.txt", "documents"),
    ("file..txt", "documents"),
])
def test_multi_part_and_dotted_names(utils_mod, filename, folder):
    assert utils_mod.get_folder_name_str(filename, base=BASE) == \
        os.path.join(BASE, folder)


def test_custom_folders_and_base_are_honoured(utils_mod):
    folders = {"images": {"png"}, "unknown_format_files": set()}
    assert utils_mod.get_folder_name_str(
        "x.png", folders=folders, base="/data") == "/data/images"
    assert utils_mod.get_folder_name_str(
        "x.jpg", folders=folders, base="/data") == \
        "/data/unknown_format_files"


def test_multi_part_extension_in_custom_config(utils_mod):
    folders = {"backups": {"sql.gz"}, "unknown_format_files": set()}
    assert utils_mod.get_folder_name_str(
        "db.sql.gz", folders=folders, base="/d") == "/d/backups"
    assert utils_mod.get_folder_name_str(
        "db.gz", folders=folders, base="/d") == "/d/unknown_format_files"


def test_defaults_come_from_settings(utils_mod, settings_mod):
    result = utils_mod.get_folder_name_str("photo.jpg")
    assert result == os.path.join(settings_mod.path_to_upload, "photos")
