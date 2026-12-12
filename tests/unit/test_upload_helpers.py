"""Unit: upload filesystem helpers (index size accounting,
uploads.save_without_overwrite -- H5 atomic no-overwrite saves)."""
import io
import os

import pytest


class FakeUpload:
    """Minimal stand-in for a werkzeug FileStorage."""

    def __init__(self, data):
        self.stream = io.BytesIO(data)


# --- indexed size accounting (quota basis, replaces tree walk) -------------

def _indexed_total(app_mod, tmp_path):
    store = app_mod["store"]
    store.clear_all()
    categories = {"documents": {"txt"}, "unknown_format_files": set()}
    app_mod["files_module"].sync_index(str(tmp_path), categories, store)
    return store.total_size()


def test_indexed_size_empty_dir(app_mod, tmp_path):
    (tmp_path / "documents").mkdir()
    assert _indexed_total(app_mod, tmp_path) == 0


def test_indexed_size_sums_nested_files(app_mod, tmp_path):
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "a.txt").write_bytes(b"x" * 100)
    (docs / "b.txt").write_bytes(b"y" * 50)
    (docs / "c.txt").write_bytes(b"")
    assert _indexed_total(app_mod, tmp_path) == 150


def test_indexed_size_missing_dir_is_zero(app_mod, tmp_path):
    assert _indexed_total(app_mod, tmp_path / "nope") == 0


# --- _save_without_overwrite ---------------------------------------------------

def test_save_writes_content(app_mod, tmp_path):
    dest = app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"hello"), str(tmp_path), "note.txt")
    assert dest == str(tmp_path / "note.txt")
    assert (tmp_path / "note.txt").read_bytes() == b"hello"


def test_save_creates_missing_folder(app_mod, tmp_path):
    folder = tmp_path / "new" / "photos"
    dest = app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"img"), str(folder), "p.jpg")
    assert os.path.isfile(dest)


def test_save_collision_suffix_sequence(app_mod, tmp_path):
    names = []
    for i in range(4):
        dest = app_mod["uploads_module"].save_without_overwrite(
            FakeUpload(f"v{i}".encode()), str(tmp_path), "report.txt")
        names.append(os.path.basename(dest))
    assert names == ["report.txt", "report_1.txt",
                     "report_2.txt", "report_3.txt"]
    contents = [(tmp_path / n).read_bytes() for n in names]
    assert contents == [b"v0", b"v1", b"v2", b"v3"]  # nothing overwritten


def test_save_collision_multi_dot_name(app_mod, tmp_path):
    app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"1"), str(tmp_path), "archive.tar.gz")
    dest = app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"2"), str(tmp_path), "archive.tar.gz")
    assert os.path.basename(dest) == "archive.tar_1.gz"


def test_save_collision_no_extension(app_mod, tmp_path):
    app_mod["uploads_module"].save_without_overwrite(FakeUpload(b"1"), str(tmp_path), "README")
    dest = app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"2"), str(tmp_path), "README")
    assert os.path.basename(dest) == "README_1"


def test_save_empty_file(app_mod, tmp_path):
    dest = app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b""), str(tmp_path), "empty.bin")
    assert os.path.getsize(dest) == 0


def test_save_large_file_chunked(app_mod, tmp_path):
    data = os.urandom(300 * 1024)  # spans several 64 KiB chunks
    dest = app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(data), str(tmp_path), "big.bin")
    with open(dest, "rb") as f:
        assert f.read() == data


def test_save_leaves_no_temp_files(app_mod, tmp_path):
    app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"x"), str(tmp_path), "a.txt")
    app_mod["uploads_module"].save_without_overwrite(
        FakeUpload(b"y"), str(tmp_path), "a.txt")
    leftovers = [p for p in tmp_path.iterdir()
                 if p.name.startswith(".upload-")]
    assert leftovers == []


def test_save_rewinds_stream(app_mod, tmp_path):
    upload = FakeUpload(b"full-content")
    upload.stream.read(4)  # partially consumed before save
    dest = app_mod["uploads_module"].save_without_overwrite(
        upload, str(tmp_path), "a.txt")
    with open(dest, "rb") as f:
        assert f.read() == b"full-content"


def test_save_failure_cleans_temp_and_preserves_existing(app_mod, tmp_path):
    (tmp_path / "report.txt").write_bytes(b"original")

    class ExplodingStream(io.BytesIO):
        def read(self, size=-1):
            raise OSError("disk died mid-upload")

    upload = FakeUpload(b"")
    upload.stream = ExplodingStream(b"replacement")
    with pytest.raises(OSError):
        app_mod["uploads_module"].save_without_overwrite(
            upload, str(tmp_path), "report.txt")
    assert (tmp_path / "report.txt").read_bytes() == b"original"
    assert [p.name for p in tmp_path.iterdir()] == ["report.txt"]
