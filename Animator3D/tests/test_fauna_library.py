"""A biblioteca Hyper3D portada: catalogo medido e transferencia de clips.

Os GLB da biblioteca vivem no checkout do Vael (nao neste repo); os testes que
precisam deles ficam em `skip` quando o checkout nao esta ao lado. O catalogo
(`data/fauna/library.json`) e verificado contra os GLB sempre que existirem.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from animator3d import fauna_library


def vael_dir() -> Path:
    import os

    if value := os.environ.get("VAEL_DIR"):
        return Path(value)
    return Path(__file__).resolve().parents[3] / "Vael"


def clips_of(path: Path) -> dict[str, float]:
    """`nome -> segundos` por animação, lido do chunk binário (como o módulo)."""
    _version, chunks = fauna_library.read_glb(path)
    doc, binary = fauna_library.parts(chunks)
    out = {}
    for animation in doc.get("animations", []):
        longest = 0.0
        for channel in animation["channels"]:
            accessor = doc["accessors"][animation["samplers"][channel["sampler"]]["input"]]
            view = doc["bufferViews"][accessor["bufferView"]]
            start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
            stride = view.get("byteStride", 4)
            times = [
                struct.unpack_from("<f", binary, start + i * stride)[0]
                for i in range(accessor["count"])
            ]
            longest = max(longest, max(times))
        out[animation.get("name", "")] = round(longest, 2)
    return out


def test_catalogue_loads_with_labels_and_measurements() -> None:
    index = fauna_library.catalogue()
    sets = index["sets"]
    assert "library/lizard-0-9" in sets
    assert "library/canine-0-9" in sets
    for folder, entry in sets.items():
        assert entry["family"], folder
        assert entry["carrier"], folder
        assert entry["clips"], folder
        for name, clip in entry["clips"].items():
            assert clip["seconds"] > 0, name
            assert "label" in clip, name
    # O lagarto veio depois: 13 clips em dois conjuntos.
    lizard = [c for f, e in sets.items() if e["family"] == "lizard" for c in e["clips"]]
    assert len(lizard) == 13


def test_catalogue_matches_the_library_glbs_when_present() -> None:
    harvest = vael_dir() / "art/fauna/mcp/hyper3d"
    probe = harvest / "library/canine-0-9/base_basic_pbr.glb"
    if not probe.is_file():
        pytest.skip(f"biblioteca do Vael em falta ({harvest})")
    index = fauna_library.catalogue()
    checked = 0
    for folder, entry in index["sets"].items():
        path = harvest / folder / "base_basic_pbr.glb"
        if not path.is_file():
            continue
        on_disk = clips_of(path)
        assert set(on_disk) == set(entry["clips"]), folder
        for name, seconds in on_disk.items():
            assert abs(entry["clips"][name]["seconds"] - seconds) < 0.01, (folder, name)
        checked += 1
    assert checked >= 10, checked


def test_a_clip_crosses_to_another_rig_and_keeps_its_timing(tmp_path: Path) -> None:
    harvest = vael_dir() / "art/fauna/mcp/hyper3d"
    source = harvest / "library/canine-0-9/base_basic_pbr.glb"
    target = harvest / "backup/wolf/wolf_lod0.glb"
    if not source.is_file() or not target.is_file():
        pytest.skip(f"biblioteca/copia de seguranca do Vael em falta ({harvest})")
    before = clips_of(target)
    out = tmp_path / "wolf_clip.glb"
    fauna_library.import_clips(
        source,
        target,
        out,
        ["canine_000001=TestIdle"],
        replace=True,
    )
    after = clips_of(out)
    assert "TestIdle" in after, sorted(after)
    assert abs(after["TestIdle"] - 3.57) < 0.02
    for name, seconds in before.items():
        assert name in after, name
        assert abs(after[name] - seconds) < 0.02, name


def phases_of(path: Path, clip: str) -> list[float]:
    _version, chunks = fauna_library.read_glb(path)
    doc, binary = fauna_library.parts(chunks)
    rig = fauna_library.Rig(doc, binary)
    animation = next(a for a in doc["animations"] if a["name"] == clip)
    times, curves = fauna_library.sample_channels(rig, animation)
    moved = rig.pose(curves, len(times))
    phase, _ = fauna_library.swing_phases(
        rig,
        moved,
        (times - times[0]) / max(float(times[-1, 0] - times[0, 0]), 1e-9),
    )
    return phase


def test_a_gait_is_retimed_to_the_requested_pattern(tmp_path: Path) -> None:
    """`canine_000007` é uma pace (0 .71 .93 .49); no próprio rig, `:walk`
    põe as patas no padrão de passo (0 .5 .75 .25). Num rig de outra espécie
    a altura do corpo sintetizada pela malha mexe nas fases medidas — é por
    isso que o Vael só retima as marchas no rig certo."""
    harvest = vael_dir() / "art/fauna/mcp/hyper3d"
    source = harvest / "library/canine-0-9/base_basic_pbr.glb"
    if not source.is_file():
        pytest.skip("biblioteca do Vael em falta")
    plain = tmp_path / "plain.glb"
    walked = tmp_path / "walked.glb"
    fauna_library.import_clips(source, source, plain, ["canine_000007=TestWalk"], replace=True)
    fauna_library.import_clips(source, source, walked, ["canine_000007=TestWalk:walk"], replace=True)
    raw = phases_of(plain, "TestWalk")
    re = phases_of(walked, "TestWalk")
    # A origem é uma pace: as duas patas do lado esquerdo juntas.
    assert abs((raw[2] - raw[0] + 0.5) % 1.0 - 0.43) < 0.15, raw
    want = (0.0, 0.5, 0.75, 0.25)
    for phase, target_phase in zip(re, want):
        assert abs((phase - target_phase + 0.5) % 1.0 - 0.5) < 0.15, (re, want)
    assert re != raw
