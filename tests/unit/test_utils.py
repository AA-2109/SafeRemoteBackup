"""Unit: utils.create_folders / hash_file / update_logfile."""
import hashlib
import re
from datetime import datetime

import pytest


# --- create_folders --------------------------------------------------------

def test_create_folders_creates_tree(utils_mod, tmp_path):
    base = tmp_path / "uploads"
    utils_mod.create_folders(["photos", "videos"], str(base))
    assert (base / "photos").is_dir()
    assert (base / "videos").is_dir()


def test_create_folders_is_idempotent(utils_mod, tmp_path):
    base = tmp_path / "uploads"
    utils_mod.create_folders(["photos"], str(base))
    (base / "photos" / "keep.jpg").write_bytes(b"x")
    utils_mod.create_folders(["photos"], str(base))  # must not raise/wipe
    assert (base / "photos" / "keep.jpg").read_bytes() == b"x"


def test_create_folders_empty_list_creates_base_only(utils_mod, tmp_path):
    base = tmp_path / "deep" / "uploads"
    utils_mod.create_folders([], str(base))
    assert base.is_dir()
    assert list(base.iterdir()) == []


# --- hash_file -------------------------------------------------------------

def test_hash_file_sha256_known_vector(utils_mod, tmp_path):
    path = tmp_path / "abc.bin"
    path.write_bytes(b"abc")
    assert utils_mod.hash_file(str(path)) == \
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_hash_file_empty_file(utils_mod, tmp_path):
    path = tmp_path / "empty"
    path.write_bytes(b"")
    assert utils_mod.hash_file(str(path)) == hashlib.sha256(b"").hexdigest()


def test_hash_file_large_file_chunked(utils_mod, tmp_path):
    data = b"A" * (1024 * 1024 + 123)  # spans many 8 KiB chunks
    path = tmp_path / "big.bin"
    path.write_bytes(data)
    assert utils_mod.hash_file(str(path)) == hashlib.sha256(data).hexdigest()


def test_hash_file_explicit_algo(utils_mod, tmp_path):
    path = tmp_path / "abc.bin"
    path.write_bytes(b"abc")
    assert utils_mod.hash_file(str(path), algo="sha512") == \
        hashlib.sha512(b"abc").hexdigest()


def test_hash_file_missing_file_raises(utils_mod, tmp_path):
    with pytest.raises(FileNotFoundError):
        utils_mod.hash_file(str(tmp_path / "nope.bin"))


def test_hash_file_unknown_algo_raises(utils_mod, tmp_path):
    path = tmp_path / "abc.bin"
    path.write_bytes(b"abc")
    with pytest.raises((ValueError, TypeError)):
        utils_mod.hash_file(str(path), algo="not-a-hash")


# --- update_logfile ----------------------------------------------------------

LOG_LINE = re.compile(
    r"^(?P<ts>\S+) -- (?P<path>.+) -- (?P<hash>[0-9a-f]{64})$")


def test_log_line_format(utils_mod, tmp_path):
    target = tmp_path / "photo.jpg"
    target.write_bytes(b"jpeg-bytes")
    log = tmp_path / "upload_log.log"
    utils_mod.update_logfile(str(target), log_path=str(log))
    lines = log.read_text().splitlines()
    assert len(lines) == 1
    match = LOG_LINE.match(lines[0])
    assert match, lines[0]
    assert match.group("path") == str(target)
    assert match.group("hash") == hashlib.sha256(b"jpeg-bytes").hexdigest()
    # ISO-8601 with UTC offset, parseable.
    parsed = datetime.fromisoformat(match.group("ts"))
    assert parsed.tzinfo is not None
    assert parsed.utcoffset().total_seconds() == 0


def test_log_appends_not_truncates(utils_mod, tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"a")
    log = tmp_path / "upload_log.log"
    log.write_text("previous line\n")
    utils_mod.update_logfile(str(target), log_path=str(log))
    utils_mod.update_logfile(str(target), log_path=str(log))
    lines = log.read_text().splitlines()
    assert lines[0] == "previous line"
    assert len(lines) == 3


def test_log_creates_parent_directories(utils_mod, tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"a")
    log = tmp_path / "nested" / "dir" / "upload_log.log"
    utils_mod.update_logfile(str(target), log_path=str(log))
    assert log.is_file()


def test_log_missing_target_raises_and_writes_nothing(utils_mod, tmp_path):
    log = tmp_path / "upload_log.log"
    with pytest.raises(FileNotFoundError):
        utils_mod.update_logfile(str(tmp_path / "ghost.txt"),
                                 log_path=str(log))
    assert not log.exists() or log.read_text() == ""
