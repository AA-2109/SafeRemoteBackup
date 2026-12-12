"""Browse/download/delete support over the upload tree.

The tree layout is <upload_dir>/<category>/<filename>.  Every path
coming from a request is resolved and proven to stay inside that
tree before it is touched -- traversal attempts get a 404, never a
file.
"""
import os
from datetime import datetime, timezone

import utils


def resolve_upload_path(root, rel_path, categories=None,
                        require_file=True):
    """Resolve rel_path inside root, or return None.

    Rejects absolute paths, backslashes, dot segments, unknown
    categories, nested paths, and symlink escapes.
    """
    if not rel_path or "\\" in rel_path or "\x00" in rel_path:
        return None
    parts = rel_path.split("/")
    if len(parts) != 2 or any(part in ("", ".", "..") for part in parts):
        return None
    category, filename = parts
    if categories is not None and category not in categories:
        return None
    root_real = os.path.realpath(root)
    candidate = os.path.realpath(os.path.join(root_real, category, filename))
    if os.path.commonpath([root_real, candidate]) != root_real:
        return None
    if require_file and not os.path.isfile(candidate):
        return None
    return candidate


def _scan_tree(root, categories):
    """Yield (rel_path, category, name, size, mtime) for stored files."""
    for category in categories:
        folder = os.path.join(root, category)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.startswith(".upload-"):
                continue  # in-flight temp file, not a backup yet
            path = os.path.join(folder, name)
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            stat = os.stat(path)
            yield (f"{category}/{name}", category, name,
                   stat.st_size, stat.st_mtime)


def sync_index(root, categories, store):
    """Reconcile the SQLite index with the files actually on disk.

    First start with an existing tree indexes everything by hashing
    it.  Later syncs prune entries whose file vanished and index new
    arrivals.  If the tree contains duplicate content, the first
    copy is the indexed canonical one; extra copies stay browsable
    and get promoted if the canonical copy is deleted.
    Returns (added, pruned) counts.
    """
    on_disk = {rel: (size, mtime)
               for rel, _cat, _name, size, mtime
               in _scan_tree(root, categories)}
    indexed = {record.rel_path: record for record in store.list_files()}
    pruned = 0
    for rel_path in indexed:
        if rel_path not in on_disk:
            store.delete_file_by_rel(rel_path)
            pruned += 1
    known_hashes = {record.hash for rel, record in indexed.items()
                    if rel in on_disk}
    added = 0
    for rel_path, (size, mtime) in sorted(on_disk.items()):
        record = indexed.get(rel_path)
        if record is not None and record.size == size:
            continue
        digest = utils.hash_file(os.path.join(root, rel_path))
        if record is not None:
            # Content changed under us: re-index unless another file
            # already owns this hash.
            owner = store.get_file_by_hash(digest)
            if owner is not None and owner.rel_path != rel_path:
                store.delete_file_by_rel(rel_path)
                known_hashes.discard(record.hash)
                pruned += 1
            else:
                store.update_file(digest, rel_path, size, mtime)
                known_hashes.discard(record.hash)
                known_hashes.add(digest)
            continue
        if digest in known_hashes:
            continue  # duplicate copy; canonical entry already exists
        store.add_file(digest, rel_path, size, mtime)
        known_hashes.add(digest)
        added += 1
    return added, pruned


def list_categories(root, categories):
    """Per-category file counts and sizes for the /files page."""
    stats = {category: {"name": category, "count": 0, "size": 0}
             for category in categories}
    for _rel, category, _name, size, _mtime in _scan_tree(root, categories):
        stats[category]["count"] += 1
        stats[category]["size"] += size
    return [stats[category] for category in categories]


def list_files(root, categories, store, category=None):
    """Browsable files, newest first, with index metadata merged in."""
    indexed = {record.rel_path: record for record in store.list_files()}
    files = []
    for rel_path, cat, name, size, mtime in _scan_tree(root, categories):
        if category is not None and cat != category:
            continue
        record = indexed.get(rel_path)
        uploaded_at = record.uploaded_at if record else mtime
        files.append({
            "rel_path": rel_path,
            "category": cat,
            "name": name,
            "size": size,
            "uploaded_at": uploaded_at,
            "uploaded_display": datetime.fromtimestamp(
                uploaded_at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "hash": record.hash if record else None,
        })
    files.sort(key=lambda item: (-item["uploaded_at"], item["rel_path"]))
    return files


def delete_file(root, rel_path, categories, store):
    """Delete one stored file and its index entry.  True if deleted.

    The append-only upload log keeps its historical line.  A
    duplicate copy left behind is promoted into the index by the
    sync that follows.
    """
    path = resolve_upload_path(root, rel_path, categories)
    if path is None:
        return False
    os.unlink(path)
    store.delete_file_by_rel(rel_path)
    sync_index(root, categories, store)
    return True
