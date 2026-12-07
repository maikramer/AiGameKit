"""Pinned CC0 quadruped motion sources, fetched independently per animal."""

from __future__ import annotations

import hashlib
import json
import os
import struct
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from .quaternius_fetch import cache_dir

PACK = "quaternius-animals"


@lru_cache
def catalog() -> dict:
    resource = files("aigamekit_shared").joinpath("data", PACK + ".lock.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def fetch_animal(species: str) -> Path:
    lock = catalog()
    entry = lock["animals"][species]
    path = cache_dir() / PACK / entry["file"]
    expected = entry["sha256"]
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == expected:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
    try:
        with urlopen(lock["base_url"] + entry["file"], timeout=60) as response:
            payload = response.read()
        if hashlib.sha256(payload).hexdigest() != expected:
            raise ValueError(f"Unexpected checksum for {entry['file']}")
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def native_clips(input_path: Path, output_path: Path, species: str, clips: list[str] | None) -> bool:
    """On an unmodified library GLB only rename tracks, preserving authored samples."""
    entry = catalog()["animals"][species]
    if input_path.suffix.lower() != ".glb" or output_path.suffix.lower() != ".glb":
        return False
    data = input_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        return False
    length = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20 : 20 + length])
    names = {track["name"].rsplit("|", 1)[-1].lower() for track in doc["animations"]}
    selected = {name.lower() for name in clips} if clips else names
    if selected - names:
        raise ValueError(f"Unknown clips for {species}: {', '.join(sorted(selected - names))}")
    for track in doc["animations"]:
        name = track["name"].rsplit("|", 1)[-1]
        if name.lower() in selected:
            track["name"] = "Animator3D_" + name
    chunk = json.dumps(doc, separators=(",", ":")).encode()
    chunk += b" " * (-len(chunk) % 4)
    tail = data[20 + length :]
    header = struct.pack("<4sIII4s", b"glTF", 2, 20 + len(chunk) + len(tail), len(chunk), b"JSON")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + chunk + tail)
    return True
