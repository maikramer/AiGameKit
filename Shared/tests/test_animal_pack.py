"""Animal cache integrity and a byte-exact native animation payload."""

import hashlib
import io
import json
import struct

import pytest

from aigamekit_shared import animal_pack


def test_fetch_rejects_corruption_and_reuses_verified_file(monkeypatch, tmp_path):
    content = b"fixture"
    lock = {
        "base_url": "https://example.invalid/",
        "animals": {"fox": {"file": "Fox.glb", "sha256": hashlib.sha256(content).hexdigest()}},
    }
    monkeypatch.setattr(animal_pack, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(animal_pack, "catalog", lambda: lock)
    monkeypatch.setattr(animal_pack, "urlopen", lambda *a, **kw: io.BytesIO(b"bad"))
    with pytest.raises(ValueError, match="checksum"):
        animal_pack.fetch_animal("fox")
    assert not list((tmp_path / animal_pack.PACK).iterdir())
    monkeypatch.setattr(animal_pack, "urlopen", lambda *a, **kw: io.BytesIO(content))
    path = animal_pack.fetch_animal("fox")
    monkeypatch.setattr(animal_pack, "urlopen", lambda *a, **kw: pytest.fail("unexpected download"))
    assert animal_pack.fetch_animal("fox") == path


def test_native_clip_alias_preserves_samples_and_other_tracks(monkeypatch, tmp_path):
    chunk = json.dumps({"animations": [{"name": "Arm|Walk"}, {"name": "Arm|Eating"}]}).encode()
    chunk += b" " * (-len(chunk) % 4)
    binary = struct.pack("<I4s", 4, b"BIN\0") + bytes(range(4))
    data = struct.pack("<4sIII4s", b"glTF", 2, 20 + len(chunk) + len(binary), len(chunk), b"JSON") + chunk + binary
    src, dst = tmp_path / "fox.glb", tmp_path / "result.glb"
    src.write_bytes(data)
    monkeypatch.setattr(
        animal_pack, "catalog", lambda: {"animals": {"fox": {"sha256": hashlib.sha256(data).hexdigest()}}}
    )
    assert animal_pack.native_clips(src, dst, "fox", ["walk"])
    result = dst.read_bytes()
    length = struct.unpack_from("<I", result, 12)[0]
    assert json.loads(result[20 : 20 + length])["animations"] == [{"name": "Animator3D_Walk"}, {"name": "Arm|Eating"}]
    assert result[20 + length :] == binary
