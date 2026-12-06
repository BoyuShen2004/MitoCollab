"""Undo records for multi-plane saves, held under the working TIFF's write lock."""
import os
import tempfile
from pathlib import Path

import numpy as np

from core.data_root import apply_owned_file_mode, assert_owned
from .cellable_port.label_state import LabelMetadataStore


def journal_path(mask):
    return mask.with_name(mask.name + ".pending-save.npz")


def _sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _metadata_files(mask):
    primary = mask.parent / "metadata" / LabelMetadataStore.sidecar_path(mask.name)
    return primary, primary.with_name(primary.name + ".bak")


def prepare(mask, axis, originals):
    """Publish a complete rollback record before touching any working pixels."""
    assert_owned(mask, what="batch label mask")
    target = journal_path(mask)
    items = {str(index): plane for index, plane in originals.items()}
    items.update(axis=axis, inode=mask.stat().st_ino)
    for key, path in zip(("primary", "backup"), _metadata_files(mask)):
        if path.exists():
            items[key] = np.frombuffer(path.read_bytes(), dtype=np.uint8)
    with tempfile.NamedTemporaryFile(dir=mask.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with tmp_path.open("wb") as handle:
            np.savez_compressed(handle, **items)
            handle.flush()
            os.fsync(handle.fileno())
        apply_owned_file_mode(tmp_path)
        os.replace(tmp_path, target)
        _sync_directory(mask.parent)
    finally:
        tmp_path.unlink(missing_ok=True)


def finish(mask):
    journal_path(mask).unlink()
    _sync_directory(mask.parent)


def sync_metadata(mask):
    for path in _metadata_files(mask):
        with path.open("rb") as handle:
            os.fsync(handle.fileno())
    _sync_directory(mask.parent / "metadata")


def recover(mask):
    """Idempotent, including if another worker dies during rollback itself."""
    import tifffile
    from .cellable_port.labels_3d import forget_summary
    from .visualization.slice_io import drop_file

    assert_owned(mask, what="batch label mask")
    with np.load(journal_path(mask), allow_pickle=False) as archive:
        if int(archive["inode"]) != mask.stat().st_ino:
            raise OSError("Pending batch save belongs to a different working mask.")
        mm = tifffile.memmap(mask, mode="r+")
        planes = np.moveaxis(mm, int(archive["axis"]), 0)
        for key in archive.files:
            if key.isdecimal():
                planes[int(key)] = archive[key]
        mm.flush()
        for key, path in zip(("primary", "backup"), _metadata_files(mask)):
            if key not in archive:
                path.unlink(missing_ok=True)
                continue
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                tmp_path = Path(tmp.name)
                try:
                    tmp.write(archive[key].tobytes())
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    apply_owned_file_mode(tmp_path)
                    os.replace(tmp_path, path)
                finally:
                    tmp_path.unlink(missing_ok=True)
        if (mask.parent / "metadata").is_dir():
            _sync_directory(mask.parent / "metadata")
    # Give caches in other workers a fresh file revision too.
    os.utime(mask, None)
    drop_file(mask)
    forget_summary(mask)
    finish(mask)
