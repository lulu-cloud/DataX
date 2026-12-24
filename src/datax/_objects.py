"""Content-addressed files. Neither lookup nor recovery replaces existing bytes."""

import os
import re
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile


class IntegrityError(Exception):
    """Published bytes are missing or do not match a committed reference."""


def digest(data: bytes) -> str:
    return sha256(data).hexdigest()


def verified(directory: Path, name: str) -> bytes:
    if not re.fullmatch("[a-f0-9]{64}", name):
        raise IntegrityError("invalid object digest")
    path = directory / name
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise IntegrityError(f"unexpected object type: {name}")
        data = path.read_bytes()
    except FileNotFoundError as exc:
        raise IntegrityError(f"missing object: {name}") from exc
    if digest(data) != name:
        raise IntegrityError(f"corrupt object: {name}")
    return data


def sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def archive(directory: Path, name: str, raw: bytes) -> None:
    target = directory / name
    if not target.exists():
        with NamedTemporaryFile(dir=directory, prefix=".stage-") as temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
            # Same filesystem, atomic create-only. A competing link cannot replace an object.
            try:
                os.link(temp.name, target)
            except FileExistsError:
                pass
    verified(directory, name)


@dataclass(frozen=True)
class Audit:
    orphans: tuple[str, ...]
    missing: tuple[str, ...]
    corrupt: tuple[str, ...]


def audit(directory: Path, expected: set[str]) -> Audit:
    present = {item.name for item in directory.iterdir()}
    corrupt = []
    for name in sorted(present & expected):
        try:
            verified(directory, name)
        except IntegrityError:
            corrupt.append(name)
    return Audit(
        tuple(sorted(present - expected)), tuple(sorted(expected - present)), tuple(corrupt)
    )
