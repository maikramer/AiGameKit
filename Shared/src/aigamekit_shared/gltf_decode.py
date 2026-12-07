"""Decode GLB extensions that bpy's glTF importer cannot read.

Blender's importer rejects GLBs whose ``extensionsRequired`` contain
unsupported entries. Two cases matter for the pipeline:

* ``KHR_texture_basisu`` (KTX2/BasisU textures) — never supported by bpy;
  decoded to PNG via ``@gltf-transform/cli ktxdecompress``.
* ``EXT_meshopt_compression`` — native import only on bpy 5.2+; older bpy
  needs ``@gltf-transform/cli copy`` (read decodes meshopt, write strips it).

``KHR_mesh_quantization`` imports fine natively and is left untouched.
"""

from __future__ import annotations

import json
import logging
import shutil
import struct
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

log = logging.getLogger(__name__)

EXT_BASISU = "KHR_texture_basisu"
EXT_MESHOPT = "EXT_meshopt_compression"

_GLTF_TRANSFORM_TIMEOUT_S = 300


def glb_extensions(path: str | Path) -> tuple[list[str], list[str]]:
    """Return ``(extensionsUsed, extensionsRequired)`` from a GLB header.

    Lightweight binary parse of the first (JSON) chunk — no bpy required.
    Returns ``([], [])`` for non-GLB files (e.g. ``.gltf`` text) or on
    parse errors.
    """
    p = Path(path)
    try:
        with p.open("rb") as fh:
            header = fh.read(12)
            if len(header) < 12 or header[:4] != b"glTF":
                return [], []
            chunk_header = fh.read(8)
            if len(chunk_header) < 8:
                return [], []
            chunk_len, chunk_type = struct.unpack("<I4s", chunk_header)
            if chunk_type != b"JSON":
                return [], []
            doc = json.loads(fh.read(chunk_len).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return [], []
    used = [str(e) for e in doc.get("extensionsUsed", [])]
    required = [str(e) for e in doc.get("extensionsRequired", [])]
    return used, required


_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".ktx2": "image/ktx2"}


def embed_external_resources(src: str | Path, dst: str | Path) -> bool:
    """Write ``dst``: the GLB ``src`` with every image it references by ``uri``
    (``../_textures/stone.png``) moved into its binary chunk.

    A GLB whose textures live next to it stops working once it is copied to a
    temporary folder: the importer resolves the uri against the new place and
    the material comes out without images (the LODs of the pool's carved props
    lost all their textures that way). Pure Python, no gltf-transform.

    Returns False (and writes nothing) when ``src`` has no external image or
    is not a GLB; raises ``FileNotFoundError`` for an image that is missing.
    """
    src, dst = Path(src), Path(dst)
    data = src.read_bytes()
    if data[:4] != b"glTF":
        return False
    version = struct.unpack_from("<I", data, 4)[0]
    chunks: list[tuple[bytes, bytes]] = []
    offset = 12
    while offset + 8 <= len(data):
        length, kind = struct.unpack_from("<I4s", data, offset)
        chunks.append((kind, data[offset + 8 : offset + 8 + length]))
        offset += 8 + length
    doc = json.loads(next(body for kind, body in chunks if kind == b"JSON"))
    external = [image for image in doc.get("images", []) if "uri" in image and not image["uri"].startswith("data:")]
    if not external:
        return False
    if any("uri" in buffer for buffer in doc.get("buffers", [])):
        return False  # an external .bin: not a layout this helper rewrites
    binary = bytearray(next((body for kind, body in chunks if kind == b"BIN\0"), b""))
    if not doc.get("buffers"):
        doc["buffers"] = [{"byteLength": 0}]
    from urllib.parse import unquote

    for image in external:
        path = (src.parent / unquote(image["uri"])).resolve()
        payload = path.read_bytes()
        binary.extend(b"\0" * (-len(binary) % 4))
        doc.setdefault("bufferViews", []).append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(payload)})
        binary.extend(payload)
        image["bufferView"] = len(doc["bufferViews"]) - 1
        image["mimeType"] = image.get("mimeType") or _MIME.get(path.suffix.lower(), "image/png")
        del image["uri"]
    binary.extend(b"\0" * (-len(binary) % 4))
    doc["buffers"][0]["byteLength"] = len(binary)
    text = json.dumps(doc, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    body = struct.pack("<I4s", len(text), b"JSON") + text + struct.pack("<I4s", len(binary), b"BIN\0") + bytes(binary)
    dst.write_bytes(struct.pack("<4sII", b"glTF", version, 12 + len(body)) + body)
    return True


@contextmanager
def self_contained_glb(path: str | Path) -> Iterator[Path]:
    """Yield ``path``, or a temporary copy of it with its external images
    embedded (see :func:`embed_external_resources`), safe to move or copy."""
    src = Path(path).expanduser().resolve()
    with tempfile.TemporaryDirectory(prefix="glb_embed_") as tmpdir:
        embedded = Path(tmpdir) / src.name
        if embed_external_resources(src, embedded):
            log.info("gltf_decode: %s — imagens externas embutidas", src.name)
            yield embedded
        else:
            yield src


def run_gltf_transform(subcmd: str, src: Path, dst: Path) -> tuple[bool, str]:
    """Run ``npx @gltf-transform/cli <subcmd> src dst``.

    Returns:
        ``(success, error_message)`` — error message empty on success.
    """
    if shutil.which("npx") is None:
        return False, "npx not on PATH (Node.js required for gltf-transform decode)"
    try:
        r = subprocess.run(
            ["npx", "--yes", "@gltf-transform/cli", subcmd, str(src), str(dst)],
            capture_output=True,
            text=True,
            timeout=_GLTF_TRANSFORM_TIMEOUT_S,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return False, f"gltf-transform {subcmd} failed: {exc}"
    if r.returncode != 0:
        return False, f"gltf-transform {subcmd} rc={r.returncode}: {(r.stderr or '')[-300:]}"
    if not dst.is_file():
        return False, f"gltf-transform {subcmd} produced no output"
    return True, ""


def bpy_decode_subcommand(path: str | Path) -> str | None:
    """Pick the ``@gltf-transform/cli`` subcommand needed before bpy import.

    Returns:
        ``"ktxdecompress"`` when KTX2/BasisU textures are present (also
        strips meshopt as a side effect), ``"copy"`` when only meshopt
        needs decoding on an older bpy, or ``None`` when the file imports
        natively.
    """
    used, required = glb_extensions(path)
    exts = set(used) | set(required)
    if EXT_BASISU in exts:
        return "ktxdecompress"
    if EXT_MESHOPT in exts:
        try:
            from aigamekit_shared.bpy_mesh import gltf_import_supports_meshopt

            if gltf_import_supports_meshopt():
                return None
        except ImportError:
            pass
        return "copy"
    return None


@contextmanager
def bpy_readable_glb(path: str | Path) -> Iterator[Path]:
    """Yield a path bpy's glTF importer can read (KTX2- and meshopt-aware).

    Decodes to a temp GLB via ``@gltf-transform/cli`` only when needed.
    Falls back to the original path (with a warning) when npx or the
    decode step is unavailable, so the importer's own error surfaces.
    """
    src = Path(path).expanduser().resolve()
    subcmd = bpy_decode_subcommand(src)
    if subcmd is None:
        yield src
        return

    with tempfile.NamedTemporaryFile(suffix=".glb", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        ok, err = run_gltf_transform(subcmd, src, tmp_path)
        if ok:
            log.info("gltf_decode: %s via gltf-transform %s (%s)", src.name, subcmd, tmp_path.name)
            yield tmp_path
        else:
            log.warning("gltf_decode: %s — importing original %s", err, src.name)
            yield src
    finally:
        tmp_path.unlink(missing_ok=True)
