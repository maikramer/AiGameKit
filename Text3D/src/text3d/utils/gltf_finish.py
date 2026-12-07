"""Finalização padrão de GLBs para o jogo (Round 2).

Pipeline canónico aplicado a todo output ``meshes/``:

1. Shade-smooth + NORMAL + tangents (MikkTSpace) via bpy quando há UVs.
2. ``gltf-transform dedup``  — remove buffers/imagens duplicadas.
3. ``gltf-transform prune --keep-attributes`` — limpa nós órfãos **sem**
   apagar TANGENT/NORMAL (prune default do CLI 4.x remove TANGENT).
4. KTX2 (``KHR_texture_basisu``) em **UASTC com supercompressão Zstandard**,
   para todos os mapas. Antes era híbrido (UASTC nas normais, ETC1S no resto);
   ETC1S produz supercompressão **BasisLZ**, que a Bevy 0.20 não implementa —
   o loader KTX2 dela só trata ZLIB e Zstandard, e a feature
   ``basis-universal`` entra só depois, a transcodificar o formato, portanto
   nunca é alcançada. Medido: um GLB ETC1S falha a carregar no Vael, o mesmo
   asset em UASTC+Zstd carrega com as texturas corretas. Custo: ~+55% de disco
   (bandit_lod0 2.3 -> 3.6 MB).
5. Meshopt — **preferir bpy 5.2+** (``export_meshopt_compression_enable``);
   fallback ``gltf-transform meshopt`` quando bpy/runtime indisponível ou quando
   o GLB já tem KTX2 (re-export bpy arrisca re-encodar texturas).

Cada passo é opcional via flag. Falhas em passos individuais são warnings;
não abortam (graceful degradation: GLB sai válido mesmo sem npx / sem libmeshoptimizer).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Locais usuais do binário ``ktx`` (KTX-Software) quando instalado via
# text3d extras / tarball user-local — gltf-transform uastc precisa dele no PATH.
_KTX_PATH_CANDIDATES = (
    Path.home() / ".local" / "bin",
    Path.home() / ".local" / "opt" / "KTX-Software" / "bin",
)


# Slots glTF que precisam de UASTC (detalhe direccional). Resto → ETC1S.
# Todos os slots: ver a nota sobre BasisLZ no docstring do módulo.
_KTX2_UASTC_SLOTS = "*"
# Nível de supercompressão Zstandard do KTX2 (1..22). 18 é o compromisso do
# gltf-transform entre tamanho e tempo de encode.
_KTX2_ZSTD_LEVEL = 18


@dataclass
class FinishResult:
    output_path: Path
    tangents_added: bool = False
    dedup_applied: bool = False
    prune_applied: bool = False
    ktx2_applied: bool = False
    # Mantido por compatibilidade com chamadores; o pipeline já não usa ETC1S.
    ktx2_etc1s_applied: bool = False
    ktx2_uastc_applied: bool = False
    meshopt_applied: bool = False
    meshopt_backend: str = ""  # "bpy" | "gltf-transform" | ""
    skipped_reason: str = ""

    def fully_optimized(self) -> bool:
        return self.dedup_applied and self.prune_applied and self.ktx2_applied and self.meshopt_applied


def _ensure_finish_path() -> None:
    """Garante ~/.local/bin (+ opt/KTX-Software) no PATH do processo actual."""
    parts = os.environ.get("PATH", "").split(os.pathsep)
    prepend: list[str] = []
    for cand in _KTX_PATH_CANDIDATES:
        s = str(cand)
        if cand.is_dir() and s not in parts and s not in prepend:
            prepend.append(s)
    if prepend:
        os.environ["PATH"] = os.pathsep.join([*prepend, *parts])


def _has_npx() -> bool:
    _ensure_finish_path()
    return shutil.which("npx") is not None


def _has_ktx() -> bool:
    """True quando o CLI ``ktx`` (KTX-Software) está no PATH — requisito do uastc."""
    _ensure_finish_path()
    return shutil.which("ktx") is not None


def _run_gltf_transform(
    subcmd: str,
    src: Path,
    dst: Path,
    extra_args: list[str] | None = None,
    *,
    timeout: int = 600,
) -> tuple[bool, str]:
    _ensure_finish_path()
    if subcmd == "uastc" and not _has_ktx():
        return (
            False,
            "ktx (KTX-Software) ausente no PATH — necessário para KTX2 (ETC1S/UASTC); "
            "instale https://github.com/KhronosGroup/KTX-Software/releases "
            "ou `./install.sh text3d` (extras)",
        )
    # Binário instalado evita `npx --yes` (resolve o pacote em cada invocação,
    # 1.5-3 s x 18-27 por asset). Só cai para npx se não houver binário.
    gt_bin = shutil.which("gltf-transform")
    if gt_bin:
        args = [gt_bin, subcmd, str(src), str(dst)]
    else:
        if not _has_npx():
            return False, "npx/gltf-transform ausentes no PATH"
        args = ["npx", "--yes", "@gltf-transform/cli", subcmd, str(src), str(dst)]
    if extra_args:
        args.extend(extra_args)
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as e:
        return False, str(e)
    except subprocess.TimeoutExpired:
        return False, f"gltf-transform {subcmd} timeout"
    if r.returncode != 0:
        snippet = (r.stderr or r.stdout or "")[-400:]
        if subcmd == "uastc" and ("command -v ktx" in snippet or "ktx" in snippet.lower()):
            return (
                False,
                f"gltf-transform {subcmd} precisa do CLI `ktx` (KTX-Software) no PATH — {snippet.strip()}",
            )
        return False, snippet
    return True, ""


_GLB_JSON_CACHE: dict[tuple[str, int, int], dict | None] = {}
_GLB_JSON_CACHE_MAX = 64


def _glb_json(path: Path) -> dict | None:
    """Lê só o chunk JSON do GLB (header + json_len), com cache por mtime/size.

    Antes lia o ficheiro inteiro (5-15 MB) por cada sonda de metadados; num
    asset há dezenas (`_glb_has_ktx2`, `_glb_has_meshopt`, `_glb_has_skins`,
    `_glb_vertex_attrs`, `glb_face_count`…), em disco externo.
    """
    try:
        p = Path(path)
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size)
        cached = _GLB_JSON_CACHE.get(key)
        if cached is not None or key in _GLB_JSON_CACHE:
            return cached
        with p.open("rb") as f:
            header = f.read(20)
            if len(header) < 20 or header[:4] != b"glTF":
                meta = None
            else:
                json_len = struct.unpack_from("<I", header, 12)[0]
                raw = f.read(json_len)
                meta = json.loads(raw) if len(raw) == json_len else None
        if len(_GLB_JSON_CACHE) >= _GLB_JSON_CACHE_MAX:
            _GLB_JSON_CACHE.clear()
        _GLB_JSON_CACHE[key] = meta
        return meta
    except Exception:
        return None


def _glb_has_ktx2(path: Path) -> bool:
    meta = _glb_json(path)
    if not meta:
        return False
    for img in meta.get("images", []):
        mime = str(img.get("mimeType") or "")
        if "ktx" in mime.lower():
            return True
    return False


def _glb_has_meshopt(path: Path) -> bool:
    meta = _glb_json(path)
    if not meta:
        return False
    used = set(meta.get("extensionsUsed") or [])
    return "EXT_meshopt_compression" in used or "KHR_meshopt_compression" in used


def _glb_has_skins(path: Path) -> bool:
    """True quando o GLB tem skinning (armature / JOINTS)."""
    meta = _glb_json(path)
    if not meta:
        return False
    return bool(meta.get("skins"))


def glb_mesh_totals(path: Path) -> tuple[int, int]:
    """``(faces, vertices)`` lidos do chunk JSON do GLB (sem bpy). ``(-1, -1)`` se ilegível."""
    meta = _glb_json(Path(path))
    if not meta:
        return -1, -1
    accessors = meta.get("accessors") or []
    faces = verts = 0
    for mesh in meta.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            idx = prim.get("indices")
            if idx is not None and idx < len(accessors):
                faces += int(accessors[idx].get("count", 0)) // 3
            pos = (prim.get("attributes") or {}).get("POSITION")
            if pos is not None and pos < len(accessors):
                verts += int(accessors[pos].get("count", 0))
    return faces, verts


def glb_face_count(path: Path) -> int:
    """Triângulos totais lidos do chunk JSON do GLB (sem bpy). ``-1`` se ilegível."""
    return glb_mesh_totals(path)[0]


def glb_v_per_tri(path: Path) -> float:
    """Vértices por triângulo — proxy barato para costuras/loops partidos."""
    faces, verts = glb_mesh_totals(path)
    if faces <= 0:
        return -1.0
    return verts / faces


# Tolerância aceite acima do alvo antes de desistir do caminho meshopt.
MESHOPT_SIMPLIFY_SLACK = 1.10
# Tecto de V/Tri do atlas preservado. Acima disto o custo em vértices das
# costuras originais supera o ganho de manter o atlas — compensa refazer o UV
# (xatlas empacota com muito menos costura).
#
# 1.39 (antes 1.35): o rebake por closest-point é sempre com perdas — em
# assets de pormenor fino (market_stall) media 38-50% da superfície com cor
# errada (aigamekit-lab debug texture-check), enquanto o atlas preservado é
# exacto por construção. Fidelidade > bytes: 1.39 ainda cumpre o invariante
# cap*1.15 (pior inflação observada no re-export) < 1.6 das regras LOD do
# GameAssets, e aceita meshes tipo market_stall (V/Tri 1.36 no meshopt).
MESHOPT_MAX_V_PER_TRI = 1.39
# Passes de refinamento do rácio (o simplificador subestima quando há costuras).
_MESHOPT_SIMPLIFY_PASSES = 3


def meshopt_simplify_glb(
    src: Path,
    dst: Path,
    *,
    target_faces: int,
    weld: bool = True,
) -> tuple[bool, int, str]:
    """Simplifica geometria com o meshoptimizer via ``gltf-transform simplify``.

    Ao contrário do Decimate COLLAPSE do bpy, o meshoptimizer trata as costuras
    de atributos (UV/normal) como fronteiras bloqueadas: o atlas do paint
    sobrevive intacto, sem os rasgos de textura que o COLLAPSE produz em rácios
    agressivos. Em troca existe um **piso de costuras** — o alvo pode não ser
    atingível e o caller precisa de rebake do atlas para descer abaixo dele.

    Args:
        src: GLB de entrada.
        dst: GLB de saída (só escrito em caso de sucesso).
        target_faces: Orçamento de triângulos.
        weld: Corre ``gltf-transform weld`` antes (recomendado pelo upstream).

    Returns:
        ``(ok, faces, erro)`` — ``ok`` é False quando o CLI falhou; ``faces`` é a
        contagem obtida (pode ficar acima de ``target_faces`` no piso de costuras).
    """
    src = Path(src)
    dst = Path(dst)
    n_before = glb_face_count(src)
    if n_before <= 0:
        return False, -1, "não foi possível contar faces do GLB"
    target = max(4, int(target_faces))
    if n_before <= target:
        return False, n_before, "mesh já abaixo do alvo"

    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="meshopt_simplify_") as tmpdir:
        tmp = Path(tmpdir)
        current = src
        if weld:
            welded = tmp / "welded.glb"
            ok, err = _run_gltf_transform("weld", current, welded)
            if not ok:
                return False, -1, f"weld: {err}"
            current = welded

        best: Path | None = None
        best_faces = -1
        ratio = target / float(n_before)
        for _ in range(_MESHOPT_SIMPLIFY_PASSES):
            out = tmp / "simplified.glb"
            ok, err = _run_gltf_transform(
                "simplify",
                current,
                out,
                ["--ratio", f"{max(1e-4, min(1.0, ratio)):.6f}", "--error", "1"],
            )
            if not ok:
                return False, -1, f"simplify: {err}"
            faces = glb_face_count(out)
            if faces <= 0:
                return False, -1, "GLB simplificado ilegível"
            keep = tmp / f"best_{faces}.glb"
            shutil.copy2(out, keep)
            best, best_faces = keep, faces
            if faces <= target:
                break
            # Piso de costuras: outra passagem com o mesmo rácio não desce mais.
            next_ratio = ratio * (target / float(faces))
            if next_ratio >= ratio * 0.95:
                break
            ratio = next_ratio

        if best is None or best_faces <= 0:
            return False, -1, "simplify não produziu resultado"
        shutil.copy2(best, dst)
        return True, best_faces, ""


def _glb_vertex_attrs(path: Path) -> set[str]:
    """Conjunto de attrs de vértice presentes em qualquer primitive do GLB."""
    meta = _glb_json(path)
    if not meta:
        return set()
    found: set[str] = set()
    for mesh in meta.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            attrs = prim.get("attributes") or {}
            found.update(str(k) for k in attrs)
    return found


def _recalc_tangents_inplace(glb_path: Path) -> bool:
    """Garante NORMAL+TANGENT no GLB via bpy (MikkTSpace), preservando normais.

    Só corre quando falta NORMAL ou TANGENT (com UVs): um GLB já completo não
    volta a passar por import/export bpy (3-10 s e re-encode de texturas). O
    shade-smooth só é aplicado quando o ficheiro não traz NORMAL (import flat);
    com normais existentes são preservadas. Devolve True se o export correu com
    UVs (tangents pedidos).
    """
    attrs = _glb_vertex_attrs(glb_path)
    if "NORMAL" in attrs and ("TANGENT" in attrs or "TEXCOORD_0" not in attrs):
        return False
    try:
        import bpy

        from aigamekit_shared.bpy_mesh import clear_scene, smooth_shade_scene
    except ImportError:
        log.debug("gltf_finish: bpy ausente — tangents não recalculados")
        return False

    clear_scene()
    try:
        from aigamekit_shared.bpy_mesh import import_gltf

        import_gltf(glb_path)
    except Exception as exc:
        log.warning("gltf_finish: import bpy falhou: %s", exc)
        return False

    mesh_objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    arm_objs = [o for o in bpy.context.scene.objects if o.type == "ARMATURE"]
    if not mesh_objs:
        return False

    # Anti V/Tri=3 só quando não há NORMAL no ficheiro (import flat). Com
    # normais, recalcular shade a 60° cria creases espúrias nos seams.
    if "NORMAL" not in attrs:
        smooth_shade_scene(mesh_objs)

    has_uv = False
    for m in mesh_objs:
        if m.data.uv_layers:
            has_uv = True
            try:
                m.data.calc_tangents()
            except Exception as exc:
                log.debug("calc_tangents falhou em %s: %s", m.name, exc)

    bpy.ops.object.select_all(action="DESELECT")
    for o in [*mesh_objs, *arm_objs]:
        o.select_set(True)
    bpy.context.view_layer.objects.active = arm_objs[0] if arm_objs else mesh_objs[0]

    props = bpy.ops.export_scene.gltf.get_rna_type().properties
    export_kwargs: dict = {
        "filepath": str(glb_path),
        "export_format": "GLB",
        "use_selection": True,
        "export_apply": False,
        "export_normals": True,
        "export_tangents": has_uv,
        "export_texcoords": True,
        "export_materials": "EXPORT",
        # JPEG intermédio: AUTO+PNG no downscale fazia lod1 > lod0 em bytes.
        "export_image_format": "JPEG",
        "export_animations": bool(arm_objs),
        "export_skins": bool(arm_objs),
    }
    # q92 em vez do default q75: o KTX2 final herdava o double-encode lossy.
    if "export_jpeg_quality" in props:
        export_kwargs["export_jpeg_quality"] = 92
    try:
        if "export_optimize_disable_viewport" in props:
            export_kwargs["export_optimize_disable_viewport"] = True
    except Exception:
        pass

    try:
        bpy.ops.export_scene.gltf(**export_kwargs)
    except Exception as exc:
        log.warning("gltf_finish: export bpy falhou: %s", exc)
        return False
    return has_uv


def _apply_meshopt_bpy(glb_in: Path, glb_out: Path) -> tuple[bool, str]:
    """Re-import + re-export com meshopt nativo (bpy 5.2+).

    Evitar quando o input já tem KTX2 — o roundtrip bpy pode re-encodar imagens.
    """
    try:
        import bpy

        from aigamekit_shared.bpy_mesh import (
            clear_scene,
            gltf_meshopt_export_kwargs,
            meshopt_runtime_available,
        )
    except ImportError:
        return False, "bpy ausente"

    if not meshopt_runtime_available():
        return (
            False,
            "libmeshoptimizer.so ausente — instale libmeshoptimizer-dev (Debian/Ubuntu)",
        )

    if _glb_has_ktx2(glb_in):
        return False, "input tem KTX2 — meshopt bpy arrisca re-encode; usar gltf-transform"

    clear_scene()
    try:
        from aigamekit_shared.bpy_mesh import import_gltf

        import_gltf(glb_in)
    except Exception as exc:
        return False, f"import falhou: {exc}"

    mesh_objs = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    arm_objs = [o for o in bpy.context.scene.objects if o.type == "ARMATURE"]
    if not mesh_objs:
        return False, "sem meshes"

    from aigamekit_shared.bpy_mesh import smooth_shade_scene

    attrs_in = _glb_vertex_attrs(glb_in)
    if "NORMAL" not in attrs_in:
        smooth_shade_scene(mesh_objs)
    for m in mesh_objs:
        if m.data.uv_layers:
            with contextlib.suppress(Exception):
                m.data.calc_tangents()

    bpy.ops.object.select_all(action="DESELECT")
    for o in [*mesh_objs, *arm_objs]:
        o.select_set(True)
    bpy.context.view_layer.objects.active = arm_objs[0] if arm_objs else mesh_objs[0]

    props = bpy.ops.export_scene.gltf.get_rna_type().properties
    export_kwargs: dict = {
        "filepath": str(glb_out),
        "export_format": "GLB",
        "use_selection": True,
        "export_apply": False,
        "export_normals": True,
        "export_tangents": True,
        "export_texcoords": True,
        "export_materials": "EXPORT",
        "export_image_format": "JPEG",
        "export_animations": bool(arm_objs),
        "export_skins": bool(arm_objs),
        **gltf_meshopt_export_kwargs(enable=True),
    }
    if "export_jpeg_quality" in props:
        export_kwargs["export_jpeg_quality"] = 92
    if "export_optimize_disable_viewport" in props:
        export_kwargs["export_optimize_disable_viewport"] = True

    try:
        bpy.ops.export_scene.gltf(**export_kwargs)
    except Exception as exc:
        return False, f"export meshopt falhou: {exc}"

    if not glb_out.is_file() or not _glb_has_meshopt(glb_out):
        return False, "export sem EXT_meshopt_compression"
    return True, ""


def gltf_transform_decompress(
    glb_in: Path,
    glb_out: Path,
) -> bool:
    """Descompressa um GLB (remove EXT_meshopt_compression).

    Em bpy ≥ 5.2 o importador já descodifica meshopt — esta função só é
    necessária para pipelines legados ou ferramentas sem bpy 5.2. Usa
    ``gltf-transform copy``; cai para cópia binária se ``npx`` ausente.
    """
    glb_in = Path(glb_in).resolve()
    glb_out = Path(glb_out).resolve()
    glb_out.parent.mkdir(parents=True, exist_ok=True)

    if not glb_in.is_file():
        return False

    if _has_npx():
        ok, err = _run_gltf_transform("copy", glb_in, glb_out)
        if ok:
            return True
        log.warning("gltf_finish: descompress falhou — %s", err)

    try:
        shutil.copy2(glb_in, glb_out)
    except OSError as exc:
        log.warning("gltf_finish: cópia fallback falhou: %s", exc)
        return False
    return False


def gltf_transform_finish(
    glb_in: Path,
    glb_out: Path,
    *,
    apply_tangents: bool = True,
    apply_dedup: bool = True,
    apply_prune: bool = True,
    apply_uastc: bool = True,
    apply_meshopt: bool = True,
    uastc_level: int = 2,
    uastc_rdo: float = 1.0,
    meshopt_level: str = "high",
) -> FinishResult:
    """Pipeline padrão de finalização de GLB.

    Ordem fixa: shade+tangents → dedup → prune(--keep-attributes) →
    uastc(todos os mapas, Zstandard) → meshopt. Cada passo é
    opcional. Quando ``glb_in == glb_out``, escreve in-place após pipeline em
    tempdir.

    ``prune`` **tem** de usar ``--keep-attributes true`` — sem isso o
    gltf-transform remove TANGENT (medido: goblin_lod0_animated).

    ``apply_uastc`` activa o bloco KTX2. ``apply_meshopt`` activa ``EXT_meshopt_compression``. Preferência:
    bpy 5.2+ nativo (quando runtime ``libmeshoptimizer`` OK e sem KTX2 no
    input do passo); senão ``@gltf-transform/cli meshopt``.
    """
    glb_in = Path(glb_in).resolve()
    glb_out = Path(glb_out).resolve()
    glb_out.parent.mkdir(parents=True, exist_ok=True)

    if not glb_in.is_file():
        return FinishResult(output_path=glb_out, skipped_reason=f"input ausente: {glb_in}")

    res = FinishResult(output_path=glb_out)

    with tempfile.TemporaryDirectory(prefix="gltf_finish_") as tdir:
        tmp = Path(tdir)
        current = tmp / "0.glb"
        shutil.copy2(glb_in, current)

        attrs_before = _glb_vertex_attrs(current)
        had_tangent = "TANGENT" in attrs_before

        if apply_tangents:
            attrs_now = _glb_vertex_attrs(current)
            need_tangents = "NORMAL" not in attrs_now or ("TANGENT" not in attrs_now and "TEXCOORD_0" in attrs_now)
            if need_tangents and "NORMAL" in attrs_now:
                # Só faltam as tangentes: MikkTSpace no gltf-transform, sem o
                # roundtrip do Blender — que reamostrava os clips a 24 fps (o walk
                # de 1,033 s saía com 1,000), deitava fora a animação de nós sem
                # skin (o balanço de um sino) e re-codificava as texturas.
                staged = tmp / "tangents.glb"
                ok_t, err_t = _run_gltf_transform("tangents", current, staged)
                if ok_t and "TANGENT" in _glb_vertex_attrs(staged):
                    current = staged
                    res.tangents_added = True
                    need_tangents = False
                    log.info("gltf_finish: tangentes MikkTSpace pelo gltf-transform (sem bpy)")
                else:
                    log.info("gltf_finish: gltf-transform tangents falhou (%s) — bpy", err_t)
            if need_tangents:
                # bpy 5.x sem KHR_texture_basisu falha o import de KTX2
                # ("Extension KHR_texture_basisu is not available") e o passe de
                # shade/tangents fica no-op — V/Tri≈3 e sem TANGENT. Descomprimir
                # para PNG antes; uastc mais abaixo volta a KTX2.
                if _glb_has_ktx2(current):
                    staged = tmp / "ktxdecompress.glb"
                    ok_d, err_d = _run_gltf_transform("ktxdecompress", current, staged)
                    if ok_d:
                        current = staged
                        log.info("gltf_finish: KTX2→PNG (ktxdecompress) antes de shade/tangents")
                    else:
                        log.warning("gltf_finish: ktxdecompress falhou — %s", err_d)

                ok = _recalc_tangents_inplace(current)
                res.tangents_added = ok or "TANGENT" in _glb_vertex_attrs(current)
            else:
                # Já tem NORMAL+TANGENT: não há roundtrip bpy nem re-encode.
                res.tangents_added = True

        steps: list[tuple[str, str, list[str] | None]] = []
        if apply_dedup:
            steps.append(("dedup", "dedup", None))
        if apply_prune:
            # keep-attributes: sem isto prune apaga TANGENT (gltf-transform 4.x).
            steps.append(("prune", "prune", ["--keep-attributes", "true"]))
        if apply_uastc:
            # UASTC + Zstandard em todos os mapas. O híbrido antigo mandava
            # albedo/MR/AO/emissive por ETC1S, cuja supercompressão BasisLZ a
            # Bevy não lê (ver docstring do módulo).
            steps.append(
                (
                    "uastc",
                    "uastc",
                    [
                        "--level",
                        str(uastc_level),
                        "--rdo",
                        str(uastc_rdo),
                        "--zstd",
                        str(_KTX2_ZSTD_LEVEL),
                        "--slots",
                        _KTX2_UASTC_SLOTS,
                    ],
                )
            )

        for idx, (label, subcmd, extra) in enumerate(steps, start=1):
            staged = tmp / f"{idx}.glb"
            ok, err = _run_gltf_transform(subcmd, current, staged, extra)
            if ok:
                current = staged
                if label == "dedup":
                    res.dedup_applied = True
                elif label == "prune":
                    res.prune_applied = True
                elif label == "uastc":
                    # Sem texturas o passo é no-op (ficheiro igual) — OK.
                    res.ktx2_uastc_applied = True
                    if _glb_has_ktx2(current):
                        res.ktx2_applied = True
                    # Texturas grayscale (ex.: AO) saem com DFD channelType
                    # RRRR — o Bevy fatia o payload UASTC pelo block size do
                    # BC4 e o transcode falha. Normalizar para RGB (1 byte).
                    try:
                        from aigamekit_shared.gltf_ktx2 import fix_glb_ktx2_dfd

                        n_fix = fix_glb_ktx2_dfd(current)
                        if n_fix:
                            log.info("gltf_finish: DFD UASTC normalizado em %d textura(s) (RRRR→RGB)", n_fix)
                    except Exception as exc:  # best-effort — não travar o finish
                        log.warning("gltf_finish: normalização DFD KTX2 falhou — %s", exc)
            else:
                log.warning("gltf_finish: passo %s falhou — %s", label, err)

        if apply_meshopt:
            staged = tmp / "meshopt.glb"
            bpy_ok, bpy_err = _apply_meshopt_bpy(current, staged)
            if bpy_ok:
                current = staged
                res.meshopt_applied = True
                res.meshopt_backend = "bpy"
            else:
                if bpy_err:
                    log.debug("gltf_finish: meshopt bpy skip — %s", bpy_err)
                # gltf-transform meshopt aplica KHR_mesh_quantization com volume
                # "mesh" e recentra o bbox (ex. Y∈[-1,1]). Em GLBs skinned isso
                # desloca a origem para o centro do personagem — pés deixam de
                # ficar em y=0 (medido: bandit_lod0 vs bandit_lod0_animated).
                if _glb_has_skins(current):
                    # Assets rigados saem SEM meshopt e falham a regra
                    # `compression: meshopt` das rules do GameAssets — é
                    # deliberado, os dois backends estão bloqueados:
                    #   * bpy recusa depois do KTX2 (re-encode de imagens) e o
                    #     uastc corre antes; aplicá-lo antes do uastc também não
                    #     serve — o uastc descomprime o EXT_meshopt_compression;
                    #   * gltf-transform recentra o bbox e tira os pés do y=0.
                    # `--quantization-volume scene` foi testado (2026-07-26) e
                    # NÃO evita o recentrar: npc_scout_lod0 saiu com
                    # `origin.y_min: -1.0` (lod0.yaml apanha, lod1.yaml não).
                    # Entregável 3x maior > entregável com os pés no ar.
                    log.warning(
                        "gltf_finish: meshopt gltf-transform omitido (GLB skinned) — "
                        "KHR_mesh_quantization desloca origem/pés (%s)",
                        bpy_err or "bpy indisponível",
                    )
                else:
                    ok, err = _run_gltf_transform("meshopt", current, staged, ["--level", meshopt_level])
                    if ok:
                        current = staged
                        res.meshopt_applied = True
                        res.meshopt_backend = "gltf-transform"
                    else:
                        log.warning("gltf_finish: passo meshopt falhou — %s", err)

        attrs_after = _glb_vertex_attrs(current)
        # Restaurar se prune/meshopt (legado / flags erradas) mataram attrs.
        # Só quando ainda não há KTX2 — roundtrip bpy após uastc re-encoda imagens.
        need_n = apply_tangents and "NORMAL" not in attrs_after
        need_t = (
            apply_tangents
            and "TANGENT" not in attrs_after
            and (had_tangent or res.tangents_added or "TEXCOORD_0" in attrs_after)
        )
        if (need_n or need_t) and not _glb_has_ktx2(current):
            log.warning(
                "gltf_finish: attrs perdidos após transform (N=%s T=%s) — a restaurar",
                "NORMAL" in attrs_after,
                "TANGENT" in attrs_after,
            )
            if _recalc_tangents_inplace(current):
                res.tangents_added = True
        elif need_t and _glb_has_ktx2(current):
            log.warning(
                "gltf_finish: TANGENT ausente após KTX2 — não dá para restaurar sem re-encode; "
                "verifique prune --keep-attributes"
            )

        shutil.copy2(current, glb_out)

    return res
