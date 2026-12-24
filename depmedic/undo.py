"""Write results into the real project, and take them back again."""
from __future__ import annotations

import base64
import json
from pathlib import Path

from . import DepmedicError

FOLDER = ".depmedic"
RECORD = "last-run.json"


def apply(root: Path, originals: dict[str, bytes], new: dict[str, bytes]) -> None:
    for path in new:
        if (root / path).read_bytes() != originals[path]:
            raise DepmedicError(f"{path} changed while depmedic was running, so it was left alone")
    folder = root / FOLDER
    folder.mkdir(exist_ok=True)
    (folder / ".gitignore").write_text("*\n")
    record = {path: {"before": base64.b64encode(originals[path]).decode(),
                     "after": base64.b64encode(data).decode()} for path, data in new.items()}
    (folder / RECORD).write_text(json.dumps(record))
    for path, data in new.items():
        (root / path).write_bytes(data)


def undo(root: Path) -> list[str]:
    record_path = root / FOLDER / RECORD
    if not record_path.is_file():
        raise DepmedicError("Nothing to undo here")
    record = {path: {k: base64.b64decode(v) for k, v in entry.items()}
              for path, entry in json.loads(record_path.read_text()).items()}
    for path, entry in record.items():
        full = root / path
        if not full.is_file() or full.read_bytes() != entry["after"]:
            raise DepmedicError(f"{path} was edited since the last run, so undo left everything alone")
    for path, entry in record.items():
        (root / path).write_bytes(entry["before"])
    record_path.unlink()
    return list(record)
