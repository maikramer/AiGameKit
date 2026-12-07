"""Operações Blender (bpy) — importação, inspeção, keyframes e exportação."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any


def _bpy():
    import bpy

    return bpy


def clear_scene() -> None:
    """Remove todos os dados da cena (fábrica limpa para importação)."""
    bpy = _bpy()
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _decompress_meshopt_glb(src: Path) -> Path:
    """Legacy helper: decompress EXT_meshopt for bpy < 5.2.

    bpy 5.2+ imports meshopt natively — returns ``src`` unchanged.
    Older bpy: ``gltf-transform copy`` to a tmpfile when ``npx`` is available.
    """
    try:
        from aigamekit_shared.bpy_mesh import gltf_import_supports_meshopt

        if gltf_import_supports_meshopt():
            return src
    except ImportError:
        pass

    import shutil as _sh
    import subprocess as _sp
    import tempfile as _tf

    if _sh.which("npx") is None:
        return src
    with _tf.NamedTemporaryFile(suffix=".glb", delete=False) as _tmp:
        out = Path(_tmp.name)
    try:
        r = _sp.run(
            ["npx", "--yes", "@gltf-transform/cli", "copy", str(src), str(out)],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (FileNotFoundError, _sp.TimeoutExpired):
        return src
    if r.returncode != 0 or not out.is_file():
        return src
    return out


def import_asset(path: Path) -> list[str]:
    """Importa GLB/GLTF ou FBX. Devolve nomes de objectos de topo criados."""
    bpy = _bpy()
    path = path.expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(path)

    suffix = path.suffix.lower()
    before = {o.name for o in bpy.context.scene.objects}

    if suffix in {".glb", ".gltf"}:
        # bpy < 5.2: decompress meshopt via gltf-transform. 5.2+: native import.
        path = _decompress_meshopt_glb(path)
        try:
            from aigamekit_shared.bpy_mesh import import_gltf

            import_gltf(path)
        except Exception:
            # Fallback: import directo (sem strip) se Shared indisponível.
            bpy.ops.import_scene.gltf(filepath=str(path), bone_heuristic="TEMPERANCE")
    elif suffix == ".fbx":
        bpy.ops.import_scene.fbx(filepath=str(path))
    else:
        raise ValueError(f"Formato não suportado: {suffix} (usa .glb, .gltf ou .fbx)")

    after = {o.name for o in bpy.context.scene.objects}
    new_names = sorted(after - before)
    return new_names


def list_armatures() -> list[Any]:
    bpy = _bpy()
    return [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]


def inspect_scene() -> dict[str, Any]:
    """Resumo da cena: armatures, meshes, bounds, acções, intervalo de frames."""
    bpy = _bpy()
    from mathutils import Vector

    armatures = list_armatures()
    actions = list(bpy.data.actions)
    out: dict[str, Any] = {
        "blender_version": ".".join(str(x) for x in bpy.app.version),
        "frame_start": int(bpy.context.scene.frame_start),
        "frame_end": int(bpy.context.scene.frame_end),
        "fps": float(bpy.context.scene.render.fps),
        "armatures": [],
        "actions": [],
        "meshes": [],
        "mesh_totals": {"vertex_count": 0, "face_count": 0},
        "world_bounds": None,
    }
    for arm in armatures:
        bone_names = [b.name for b in arm.data.bones]
        ad = arm.animation_data
        nla_n = len(ad.nla_tracks) if ad else 0
        active = ad.action.name if ad and ad.action else None
        out["armatures"].append(
            {
                "name": arm.name,
                "bone_count": len(bone_names),
                "bones": bone_names,
                "bones_sample": bone_names[:32],
                "nla_track_count": nla_n,
                "active_action": active,
            }
        )

    world_corners: list = []
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        data = obj.data
        nv = len(data.vertices)
        nf = len(data.polygons)
        out["mesh_totals"]["vertex_count"] += nv
        out["mesh_totals"]["face_count"] += nf
        out["meshes"].append(
            {
                "name": obj.name,
                "vertex_count": nv,
                "face_count": nf,
                "vertex_groups": len(obj.vertex_groups),
            }
        )
        for c in obj.bound_box:
            world_corners.append(obj.matrix_world @ Vector(c))

    if world_corners:
        xs = [v.x for v in world_corners]
        ys = [v.y for v in world_corners]
        zs = [v.z for v in world_corners]
        mn = [min(xs), min(ys), min(zs)]
        mx = [max(xs), max(ys), max(zs)]
        out["world_bounds"] = {
            "min": mn,
            "max": mx,
            "center": [(mn[i] + mx[i]) / 2 for i in range(3)],
            "size": [mx[i] - mn[i] for i in range(3)],
            "max_extent": max(mx[i] - mn[i] for i in range(3)),
        }

    for act in actions:
        out["actions"].append(
            {
                "name": act.name,
                "frame_range": (int(act.frame_range[0]), int(act.frame_range[1])),
            }
        )
    return out


def ensure_action(armature_name: str, action_name: str) -> Any:
    """Cria ou reutiliza uma acção no armature."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        raise ValueError(f"Armature não encontrado: {armature_name!r}")

    if arm.animation_data is None:
        arm.animation_data_create()
    if arm.animation_data.action is None or arm.animation_data.action.name != action_name:
        act = bpy.data.actions.get(action_name) or bpy.data.actions.new(name=action_name)
        arm.animation_data.action = act
    return arm.animation_data.action


def _is_action_on_nla(arm: Any, act: Any) -> bool:
    if arm.animation_data is None:
        return False
    for track in arm.animation_data.nla_tracks:
        for strip in track.strips:
            if strip.action == act:
                return True
    return False


def normalize_armature_before_animation(armature_name: str) -> None:
    """Se a action activa já está num strip NLA (ex.: reimport GLB), limpa o duplicado activo."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.animation_data is None:
        return
    act = arm.animation_data.action
    if act is None:
        return
    if _is_action_on_nla(arm, act):
        arm.animation_data.action = None


def stash_if_needed_for_action(armature_name: str, next_action_name: str) -> None:
    """Antes de atribuir uma nova Action: empurra a actual para NLA se for substituída."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.animation_data is None:
        return
    act = arm.animation_data.action
    if act is None:
        return
    if act.name == next_action_name:
        return
    if _is_action_on_nla(arm, act):
        arm.animation_data.action = None
        return
    push_active_action_to_nla(armature_name)


def push_active_action_to_nla(armature_name: str) -> None:
    """Empurra a Action activa para um novo track NLA (Blender 5.x: strips.new(name, start, action))."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.animation_data is None:
        return
    act = arm.animation_data.action
    if act is None:
        return
    ad = arm.animation_data
    track = ad.nla_tracks.new()
    track.name = act.name
    f0 = int(act.frame_range[0])
    track.strips.new(act.name, f0, act)


def finalize_current_action_to_nla(armature_name: str) -> None:
    """No fim dos keyframes: garante que o clip actual está em NLA e remove action activa duplicada."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.animation_data is None:
        return
    act = arm.animation_data.action
    if act is None:
        return
    if _is_action_on_nla(arm, act):
        arm.animation_data.action = None
        return
    push_active_action_to_nla(armature_name)
    arm.animation_data.action = None


@contextlib.contextmanager
def isolated_clip_pose(armature_name: str):
    """Bake one action from rest without sampling older clips on the NLA stack."""
    from mathutils import Matrix

    arm = _bpy().data.objects[armature_name]
    ad = arm.animation_data_create()
    previous = ad.use_nla
    ad.use_nla = False
    try:
        identity = Matrix.Identity(4)
        for bone in arm.pose.bones:
            bone.matrix_basis = identity
        yield
    finally:
        ad.use_nla = previous


def count_nla_tracks(armature_name: str) -> int:
    """Número de tracks NLA (cada um exporta como uma animação glTF separada)."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.animation_data is None:
        return 0
    return len(arm.animation_data.nla_tracks)


def clear_armature_animations(armature_name: str) -> None:
    """Remove todas as animações do armature e Actions em bpy.data (modo --no-append)."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None:
        return
    if arm.animation_data is not None:
        for t in list(arm.animation_data.nla_tracks):
            arm.animation_data.nla_tracks.remove(t)
        arm.animation_data.action = None
    for act in list(bpy.data.actions):
        bpy.data.actions.remove(act)


def _ensure_pose_mode(armature_name: str) -> None:
    """Garante que o armature está activo e em modo POSE."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        raise ValueError(f"Armature não encontrado: {armature_name!r}")
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    if bpy.context.object is not arm or bpy.context.object.mode != "POSE":
        bpy.ops.object.mode_set(mode="POSE")


def _get_pose_bone(armature_name: str, bone_name: str):
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        raise ValueError(f"Armature não encontrado: {armature_name!r}")
    pb = arm.pose.bones.get(bone_name)
    if pb is None:
        raise ValueError(f"Osso não encontrado: {bone_name!r}")
    return pb


def _rotation_data_path(pb: Any) -> str:
    if pb.rotation_mode == "QUATERNION":
        return "rotation_quaternion"
    if pb.rotation_mode == "AXIS_ANGLE":
        return "rotation_axis_angle"
    return "rotation_euler"


def _set_pose_bone_rotation(pb: Any, euler_xyz: tuple[float, float, float]) -> None:
    from mathutils import Euler

    if pb.rotation_mode == "QUATERNION":
        pb.rotation_quaternion = Euler(euler_xyz, "XYZ").to_quaternion()
        return
    if pb.rotation_mode == "AXIS_ANGLE":
        quat = Euler(euler_xyz, "XYZ").to_quaternion()
        axis, angle = quat.to_axis_angle()
        pb.rotation_axis_angle = (angle, axis.x, axis.y, axis.z)
        return
    pb.rotation_euler = euler_xyz


def insert_pose_keyframe(armature_name: str, bone_name: str, frame: int) -> None:
    """Insere keyframe de rotação euler no osso (modo pose)."""
    _ensure_pose_mode(armature_name)
    pb = _get_pose_bone(armature_name, bone_name)
    pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)


def set_bone_rotation_euler(armature_name: str, bone_name: str, euler: tuple[float, float, float]) -> None:
    pb = _get_pose_bone(armature_name, bone_name)
    _set_pose_bone_rotation(pb, euler)


def pick_demo_bone(armature_name: str) -> str | None:
    """Escolhe um osso para demo (preferência por nomes comuns)."""
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        return None
    prefs = (
        "spine",
        "Spine",
        "spine_01",
        "mixamorig:Spine",
        "mixamorig_Spine",
        "root",
        "Root",
        "mixamorig:Hips",
        "mixamorig_Hips",
    )
    names = [b.name for b in arm.pose.bones]
    for p in prefs:
        if p in names:
            return p
    return names[0] if names else None


def wave_idle_keyframes(
    armature_name: str,
    bone_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 60,
    amplitude_rad: float = 0.35,
    action_name: str = "Animator3D_WaveIdle",
) -> None:
    """Animação simples: oscilação em X da rotação do osso (idle de teste)."""
    import math

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end

    bpy = _bpy()
    _ensure_pose_mode(armature_name)
    pb = _get_pose_bone(armature_name, bone_name)

    steps = max(2, frame_end - frame_start + 1)
    for i in range(steps):
        t = i / (steps - 1) if steps > 1 else 0.0
        frame = frame_start + i
        a = amplitude_rad * math.sin(t * math.pi * 2)
        # frame_set avalia a cena e reseta a pose; o euler TEM de ser definido depois.
        bpy.context.scene.frame_set(frame)
        _set_pose_bone_rotation(pb, (a, 0.0, 0.0))
        pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    finalize_current_action_to_nla(armature_name)


def _name_side(name: str) -> str | None:
    """Side ('r'/'l') from a bone name when it labels one (Mixamo Right/Left,
    `*.R`/`*.L`, `*_r`). None when unlabeled (caller falls back to geometry).
    Name beats geometry because a rig facing -Z puts its Right bones on -X,
    which the x-sign heuristic mislabels as left (hero swung the wrong arm)."""
    n = name.lower()
    if "right" in n:
        return "r"
    if "left" in n:
        return "l"
    for tok in (".r", "_r", "-r", " r"):
        if n.endswith(tok):
            return "r"
    for tok in (".l", "_l", "-l", " l"):
        if n.endswith(tok):
            return "l"
    return None


def _identify_root_layout(root_kids: list) -> tuple[object | None, list[tuple[object, str]]]:
    """Detect humanoid layout: one central spine + two lateral leg branches.

    Returns (spine_candidate, [(child, 'r'|'l'), ...]) for identified legs.
    Works even when leg branches have small lateral offset (|x| < 0.15),
    common in UniRig and similar generic-named skeletons.
    """
    if len(root_kids) < 3:
        return None, []

    by_abs_x = sorted(root_kids, key=lambda c: abs(c.bone.head_local.x))
    spine_candidate = by_abs_x[0]
    laterals = by_abs_x[1:]

    # Need at least one positive-x and one negative-x child (symmetric pair).
    pos = [c for c in laterals if c.bone.head_local.x > 0.02]
    neg = [c for c in laterals if c.bone.head_local.x < -0.02]
    if not pos or not neg:
        return None, []

    # Verify spine candidate leads to a hub (branching skeleton above).
    cursor = spine_candidate
    has_hub = False
    for _ in range(10):
        if len(cursor.children) >= 2:
            has_hub = True
            break
        if len(cursor.children) == 1:
            cursor = cursor.children[0]
        else:
            break
    if not has_hub:
        return None, []

    # Side by bone name when labeled; geometry x-sign only as fallback.
    pairs: list[tuple[object, str]] = []
    for c in pos + neg:
        side = _name_side(c.bone.name) or ("r" if c.bone.head_local.x > 0 else "l")
        pairs.append((c, side))
    return spine_candidate, pairs


def _classify_bone_chains(armature_name: str) -> dict[str, list[str]]:
    """Classifica ossos em cadeias funcionais por posicao/hierarquia.

    Suporta hierarquias profundas (hub nao-raiz, patas na cauda, dedos nas asas).
    Retorna dict com chaves: body, spine, tail, neck, wing_r, wing_l,
    wing_r_fingers, wing_l_fingers, leg_r, leg_l, arm_r, arm_l.
    """
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        return {}

    bones = arm.pose.bones
    if not bones:
        return {}

    root = bones[0]
    chains: dict[str, list[str]] = {"body": [root.name]}

    def _linear_until_branch(start):
        """Segue cadeia linear ate ramificacao (>=2 filhos) ou ponta."""
        chain = [start.name]
        cursor = start
        while len(cursor.children) == 1:
            cursor = cursor.children[0]
            chain.append(cursor.name)
        return chain, cursor

    def _collect_all(start) -> list[str]:
        out = [start.name]
        for c in start.children:
            out.extend(_collect_all(c))
        return out

    def _find_first_hub(start):
        """Encontra o primeiro hub (>=2 filhos) descendo pela cadeia."""
        cursor = start
        path = []
        while cursor:
            path.append(cursor)
            if len(cursor.children) >= 2:
                return path, cursor
            if len(cursor.children) == 1:
                cursor = cursor.children[0]
            else:
                break
        return path, None

    def _bone_name_suggests_leg(pb) -> bool:
        n = pb.name.lower()
        return any(
            s in n
            for s in (
                "leg",
                "foot",
                "thigh",
                "knee",
                "ankle",
                "toe",
                "calf",
                "shin",
                "pata",
                "femur",
                "tibia",
            )
        )

    def _bone_name_suggests_wing(pb) -> bool:
        n = pb.name.lower()
        return any(s in n for s in ("wing", "feather", "alula", "patag"))

    def _lateral_branch_is_leg(sc, hub_z: float) -> bool:
        """Pernas costumam estar abaixo do hub; asas ligam-se ao dorso (z semelhante ou maior)."""
        if _bone_name_suggests_wing(sc):
            return False
        if _bone_name_suggests_leg(sc):
            return True
        hz = sc.bone.head_local.z
        # Margem generosa: pernas penduradas / anca abaixo do tronco no espaco local.
        return hz < hub_z - 0.04

    def _merge_leg_chain(side: str, sc) -> None:
        key = "leg_r" if side == "r" else "leg_l"
        legs_key = "legs_r" if side == "r" else "legs_l"
        # Recolher a cadeia linear DESTA pata (não a sub-árvore inteira).
        # _collect_all fundia todas as patas vizinhas numa só cadeia —
        # inviável para aracnídeos (8 patas) e insetos (6 patas).
        sub, _tip = _linear_until_branch(sc)
        # Pata principal (leg_r/leg_l) = primeira detetada; usada por
        # humanoid.py e consumidores antigos que só leem 2 cadeias.
        if key not in chains:
            chains[key] = list(sub)
        # Lista de patas individuais (legs_r/legs_l): uma sub-lista por pata.
        chains.setdefault(legs_key, []).append(list(sub))

    def _merge_arm_chain(side: str, sc) -> None:
        key = "arm_r" if side == "r" else "arm_l"
        sub = _collect_all(sc)
        if key in chains:
            chains[key].extend(sub)
        else:
            chains[key] = sub

    def _classify_hub_children(hub, hub_path_names: list[str]):
        """Classifica filhos de um hub por posicao espacial.

        When legs were already detected at root level (humanoid layout),
        lateral branches at the upper hub are classified as arms, not wings.
        """
        _has_legs = "leg_r" in chains or "leg_l" in chains
        kids = list(hub.children)
        center_z = hub.bone.head_local.z

        # Sort by |x| so we can pick the most central child as head/neck.
        by_abs_x = sorted(kids, key=lambda c: abs(c.bone.head_local.x))
        head_candidate = by_abs_x[0] if by_abs_x else None

        for sc in kids:
            sx = sc.bone.head_local.x
            sz = sc.bone.head_local.z

            if sc is head_candidate and abs(sx) < 0.12:
                if sz > center_z - 0.05:
                    neck_linear, _neck_tip = _linear_until_branch(sc)
                    chains["neck"] = neck_linear
                    continue
                else:
                    tail_chain, tail_hub = _linear_until_branch(sc)
                    chains["tail"] = tail_chain
                    if tail_hub and len(tail_hub.children) >= 2:
                        _classify_tail_hub(tail_hub)
                    continue

            if abs(sx) < 0.12 and sz <= center_z:
                tail_chain, tail_hub = _linear_until_branch(sc)
                chains.setdefault("tail", tail_chain)
                if tail_hub and len(tail_hub.children) >= 2:
                    _classify_tail_hub(tail_hub)
            elif abs(sx) > 0.03:
                # Name-labeled side beats geometry (rig facing -Z flips x-sign).
                side = _name_side(sc.bone.name) or ("r" if sx > 0 else "l")
                if _lateral_branch_is_leg(sc, center_z):
                    _merge_leg_chain(side, sc)
                elif _has_legs:
                    _merge_arm_chain(side, sc)
                else:
                    _classify_wing(sc, "wing_r" if side == "r" else "wing_l")

    def _classify_wing(start, key: str):
        """Separa asa em tronco principal (3-4 ossos) e dedos."""
        main_chain, tip = _linear_until_branch(start)
        chains[key] = main_chain
        if tip and len(tip.children) >= 2:
            fingers = []
            for fc in tip.children:
                fingers.extend(_collect_all(fc))
            chains[f"{key}_fingers"] = fingers

    def _classify_tail_hub(hub):
        """Classifica filhos do hub da cauda (patas tipicamente)."""
        for sc in hub.children:
            sx = sc.bone.head_local.x
            if abs(sx) > 0.05:
                _merge_leg_chain("r" if sx > 0 else "l", sc)

    # Procurar primeiro hub a partir da raiz
    rz = root.bone.head_local.z
    root_kids = list(root.children)

    # Artrópodes / aracnídeos (6–10 membros radiais a sair diretamente da raiz,
    # e.g. escorpião com 8 patas + 2 pinças + cauda): classificar por geometria
    # canónica em vez de confiar em nomes arbitrários ou no layout humanoide.
    arthropod = _classify_arthropod_root_chains(arm, root)
    if arthropod is not None:
        return arthropod

    # Humanoid heuristic: when root has 3+ children and two form a left/right
    # pair (symmetric about x≈0) with the third being roughly centered, the
    # lateral pair are legs even if |x| < 0.15.
    spine_candidate, lateral_pairs = _identify_root_layout(root_kids)

    for sc, side in lateral_pairs:
        _merge_leg_chain(side, sc)

    for child in root_kids:
        if any(child is sc for sc, _ in lateral_pairs):
            continue

        cx = child.bone.head_local.x
        if abs(cx) > 0.15:
            side = _name_side(child.bone.name) or ("r" if cx > 0 else "l")
            if _lateral_branch_is_leg(child, rz):
                _merge_leg_chain(side, child)
            else:
                _classify_wing(child, "wing_r" if side == "r" else "wing_l")
            continue

        path_to_hub, hub = _find_first_hub(child)
        spine_names = [b.name for b in path_to_hub]

        if hub and len(hub.children) >= 2:
            chains["spine"] = spine_names
            _classify_hub_children(hub, spine_names)
        else:
            chains.setdefault("spine", spine_names)

    # Pós-classificação: dedos (filhos do hand) e acessórios de cabeça (filhos
    # de Head que não pescoço). Estes não tinham chain própria e ficavam rígidos.
    chains = _recover_quadruped_chains(arm, chains)
    _extract_fingers(arm, chains)
    _extract_head_accessories(arm, chains)

    return chains


def _classify_arthropod_root_chains(arm: Any, root: Any) -> dict[str, Any] | None:
    """Classificação geométrica para artrópodes/aracnídeos com membros radiais na raiz.

    Activa-se quando a raiz tem ≥5 filhos diretos e ≥6 cadeias lineares multi-osso
    (insetos de 6 patas, aranhas/caranguejos/escorpiões de 8 patas + pinças + cauda).
    Classifica estritamente por geometria canónica (X = lateral, Y = frente/trás,
    Z = cima), ignorando nomes arbitrários ``LegLeft*``/``LegRight*`` gerados por
    ordem par/ímpar no Rigging3D e descartando stubs de carapaça de 1 osso.

    Retorna dict com chaves: ``body``, ``legs_r`` (+X, frente→trás), ``legs_l``
    (-X, frente→trás), ``leg_r``, ``leg_l``, e opcionalmente ``pincers_r``,
    ``pincers_l``, ``tail``. Retorna ``None`` fora do caso artrópode.
    """
    from mathutils import Vector

    root_kids = list(root.children)
    if len(root_kids) < 5:
        return None

    def _linear(start_pb: Any) -> list[Any]:
        out = [start_pb]
        cur = start_pb
        while len(cur.children) == 1:
            cur = cur.children[0]
            out.append(cur)
        return out

    # Só considerar cadeias multi-osso (≥2); stubs de 1 osso ficam fixos à carapaça.
    multi_chains = [_linear(c) for c in root_kids]
    multi_chains = [c for c in multi_chains if len(c) >= 2]
    if len(multi_chains) < 6:
        return None

    pbones = arm.pose.bones
    zs = [z for pb in pbones for z in (pb.bone.head_local.z, pb.bone.tail_local.z)]
    xs = [x for pb in pbones for x in (pb.bone.head_local.x, pb.bone.tail_local.x)]
    ys = [y for pb in pbones for y in (pb.bone.head_local.y, pb.bone.tail_local.y)]
    h = max(max(zs) - min(zs), 1e-4)
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    max_lat = max(max(abs(x) for x in xs), 1e-4)
    body_len = max(span_x, span_y, 1e-4)

    # 1) Cauda dorsal na linha média (ex.: 7 segmentos do escorpião).
    tail_chain: list[Any] | None = None
    best_tail_score = -1.0
    for c in multi_chains:
        if len(c) < 3:
            continue
        base_x = abs(c[0].bone.head_local.x)
        max_x = max(max(abs(b.bone.head_local.x), abs(b.bone.tail_local.x)) for b in c)
        if base_x > 0.18 * max_lat or max_x > 0.28 * max_lat:
            continue
        max_z = max(max(b.bone.head_local.z, b.bone.tail_local.z) for b in c)
        rise = max_z - c[0].bone.head_local.z
        score = rise + 0.05 * len(c)
        if rise > 0.15 * h and score > best_tail_score:
            best_tail_score = score
            tail_chain = c

    laterals = [c for c in multi_chains if c is not tail_chain]
    if len(laterals) < 6:
        return None

    # 2) Sinal longitudinal de frente (canónico = -Y; se a cauda estiver em -Y, frente = +Y).
    fwd_y = -1.0
    if tail_chain is not None:
        tail_base_y = tail_chain[0].bone.head_local.y
        mean_lat_y = sum(c[0].bone.head_local.y for c in laterals) / len(laterals)
        fwd_y = -1.0 if tail_base_y >= mean_lat_y else 1.0

    # 3) Separar pinças/pedipalpos (par dianteiro horizontal elevado que estende
    #    para a frente) de patas ambulatórias (descem do joelho para o chão).
    legs_r_raw: list[list[Any]] = []
    legs_l_raw: list[list[Any]] = []
    pincer_cands: dict[str, list[tuple[float, list[Any]]]] = {"r": [], "l": []}

    for c in laterals:
        # Lado decidido estritamente pelo sinal X geométrico dos segmentos externos.
        outer_xs = [b.bone.head_local.x for b in c[1:]] + [c[-1].bone.tail_local.x]
        mean_x = sum(outer_xs) / max(len(outer_xs), 1)
        side = "r" if mean_x >= 0.0 else "l"

        base_z = c[0].bone.head_local.z
        knee_z = max(b.bone.head_local.z for b in c)
        tip_z = min(c[-1].bone.head_local.z, c[-1].bone.tail_local.z)
        descend = knee_z - tip_z
        fwd_reach = (c[-1].bone.tail_local.y - c[0].bone.head_local.y) * fwd_y
        lat_reach = abs(c[-1].bone.head_local.x) - abs(c[0].bone.head_local.x)

        # Pinça: fica elevada (não mergulha abaixo do quadril) e projeta-se para a frente.
        is_pincer = (
            tip_z >= base_z - 0.03 * h and descend < 0.10 * h and fwd_reach > 0.14 * body_len and fwd_reach > lat_reach
        )
        if is_pincer:
            pincer_cands[side].append((c[0].bone.head_local.y * fwd_y, c))
        else:
            (legs_r_raw if side == "r" else legs_l_raw).append(c)

    # Confirmar pinças como par bilateral (ou pelo menos dianteiras elevadas) se sobrarem >=4 patas.
    pincers: dict[str, list[str]] = {}
    if len(legs_r_raw) + len(legs_l_raw) >= 4:
        for side in ("r", "l"):
            if pincer_cands[side]:
                pincer_cands[side].sort(key=lambda item: item[0], reverse=True)
                pincers[f"pincers_{side}"] = [b.name for b in pincer_cands[side][0][1]]
                # Qualquer excedente volta para as patas.
                for _, extra in pincer_cands[side][1:]:
                    (legs_r_raw if side == "r" else legs_l_raw).append(extra)
    else:
        for side in ("r", "l"):
            for _, cand in pincer_cands[side]:
                (legs_r_raw if side == "r" else legs_l_raw).append(cand)

    if len(legs_r_raw) < 2 or len(legs_l_raw) < 2:
        return None
    if len(legs_r_raw) < 3 and len(legs_l_raw) < 3 and not pincers:
        return None

    # 4) Ordenar patas estritamente da FRENTE para TRÁS ao longo de forward (fwd_y).
    def _fwd_proj(chain: list[Any]) -> float:
        p0 = Vector(chain[0].bone.head_local)
        pt = Vector(chain[-1].bone.head_local)
        return (0.6 * p0.y + 0.4 * pt.y) * fwd_y

    legs_r_raw.sort(key=_fwd_proj, reverse=True)
    legs_l_raw.sort(key=_fwd_proj, reverse=True)

    out: dict[str, Any] = {
        "body": [root.name],
        "legs_r": [[b.name for b in c] for c in legs_r_raw],
        "legs_l": [[b.name for b in c] for c in legs_l_raw],
        "leg_r": [b.name for b in legs_r_raw[0]],
        "leg_l": [b.name for b in legs_l_raw[0]],
    }
    if tail_chain is not None:
        out["tail"] = [b.name for b in tail_chain]
    out.update(pincers)
    return out


def _arthropod_forward(arm_obj: Any, chains: dict[str, Any]):
    """Direção horizontal de frente para artrópodes (cauda/traseiras → pinças/dianteiras)."""
    from mathutils import Vector

    legs_r = chains.get("legs_r", [])
    legs_l = chains.get("legs_l", [])
    if len(legs_r) < 3 and len(legs_l) < 3 and not (chains.get("pincers_r") or chains.get("pincers_l")):
        return None
    bones = arm_obj.data.bones
    tail = chains.get("tail", [])
    pincers = [chains[k] for k in ("pincers_r", "pincers_l") if chains.get(k)]

    # Pinças (frente) vs cauda (trás) dão o eixo longitudinal sem ambiguidade.
    if pincers and tail and tail[0] in bones:
        p_front = sum((Vector(bones[p[-1]].tail_local) for p in pincers if p[-1] in bones), Vector()) / len(pincers)
        p_back = Vector(bones[tail[0]].head_local)
        axis = p_front - p_back
        axis.z = 0.0
        if axis.length > 1e-4:
            return axis.normalized()

    # Sem pinças: usar base da cauda vs centroide das patas.
    all_legs = legs_r + legs_l
    if tail and tail[0] in bones and all_legs:
        leg_center = sum((Vector(bones[lg[0]].head_local) for lg in all_legs if lg and lg[0] in bones), Vector())
        leg_center /= max(len(all_legs), 1)
        axis = leg_center - Vector(bones[tail[0]].head_local)
        axis.z = 0.0
        if axis.length > 1e-4:
            return axis.normalized()

    return Vector((0.0, -1.0, 0.0))


def canonicalize_creature_facing(armature_name: str, facing: str = "auto") -> dict[str, Any]:
    """Rodar a cena para a frente canónica glTF (+Z ⇒ −Y no Blender).

    O classificador de cadeias e o gerador de gait assumem o modelo de frente
    para −Y do Blender (lateral = X). Criaturas do Hunyuan3D chegam
    frequentemente "de lado" (focinho em ±X do glTF) — as patas saem
    embaralhadas (cauda vira perna, pata sem classe nenhuma) e o walk anima
    1 pata só (lobo/escorpião 2026-09). Roda edit bones + mesh data (não os
    objectos) para `bone.head_local` — espaço que o classificador lê — ver o
    modelo canónico; o GLB exportado já sai com a frente certa e não precisa
    de bake de yaw a jusante.

    Args:
        armature_name: nome do objecto armature.
        facing: eixo glTF em que o focinho aponta HOJE no ficheiro de entrada:
            ``+x``/``-x``/``+z``/``-z``, ou ``auto`` — eixo horizontal
            comprido da bbox e sinal pela cauda levantada (a cadeia cuja
            ponta fica na zona mais alta do corpo aponta para trás).

    Returns:
        Dict com ``facing`` (efectiva), ``rotated_deg`` e ``method``
        (``already-canonical``/``explicit``/``auto``).
    """
    bpy = _bpy()
    import math

    from mathutils import Matrix, Vector

    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        return {"facing": facing, "rotated_deg": 0.0, "method": "no-armature"}

    meshes = [o for o in bpy.data.objects if o.type == "MESH" and o.data]

    def _world_bbox() -> tuple[Vector, Vector]:
        # bound_box pode vir stale/normalizado com modifier de armature;
        # ler os vértices do mesh data (foreach_get, O(1) em bpy).
        import numpy as np

        mn = np.array([1e9, 1e9, 1e9])
        mx = np.array([-1e9, -1e9, -1e9])
        for mo in meshes:
            n = len(mo.data.vertices)
            if n < 1000:
                continue  # helpers de debug (icospheres do rig) não são o corpo
            co = np.empty(n * 3, dtype=np.float32)
            mo.data.vertices.foreach_get("co", co)
            pts = co.reshape(-1, 3)
            mn = np.minimum(mn, pts.min(axis=0))
            mx = np.maximum(mx, pts.max(axis=0))
        if mn[0] > mx[0]:
            # Fallback para rigs sintéticos sem malha: usar bounds dos ossos.
            bpts = np.array(
                [p for b in arm.data.bones for p in (tuple(b.head_local), tuple(b.tail_local))],
                dtype=np.float32,
            )
            if len(bpts):
                mn = bpts.min(axis=0)
                mx = bpts.max(axis=0)
        return Vector(mn.tolist()), Vector(mx.tolist())

    theta = 0.0
    method = "explicit"
    f = (facing or "auto").lower()
    if f in ("+y", "-y", "y"):
        # Eixo vertical glTF: nada a fazer, mas aceita por conveniência.
        return {"facing": f, "rotated_deg": 0.0, "method": "already-canonical"}
    if f in ("+x", "-x", "+z", "-z"):
        # glTF (x,y,z) → Blender (x,-z,y): frente canónica = Blender −Y.
        # glTF+z (Blender −y) já é canónico → 0; glTF−z (Blender +y) → 180;
        # glTF+x (Blender +x) → −90; glTF−x → +90.
        theta = {"+x": -90.0, "-x": 90.0, "+z": 0.0, "-z": 180.0}[f]
    else:
        mn, mx = _world_bbox()
        span_x, span_y = mx.x - mn.x, mx.y - mn.y
        if span_y >= span_x:
            # Já comprido no eixo da frente (±Y): canónico para classificação.
            chains = _classify_bone_chains(armature_name)
            axis = _quadruped_forward(arm, chains)
            if axis is None:
                axis = _arthropod_forward(arm, chains)
            if axis is None or axis.y <= 0.0:
                return {"facing": "-y", "rotated_deg": 0.0, "method": "already-canonical"}
            theta = 180.0
            method = "auto"
        else:
            method = "auto"
            theta = -90.0  # default: focinho em +X do Blender → −Y
            # Sinal pela cauda levantada: cadeia linear cujo pico sobe acima
            # do dorso pertence à traseira. Usar a BASE/ARCO da cadeia relativo
            # ao centro do corpo (não `ponta - base`): a cauda do escorpião
            # encurva-se PARA A FRENTE sobre o dorso, pelo que `ponta - base`
            # invertia o sinal e rodava o escorpião de costas (-90° em vez de +90°).
            pbones = arm.pose.bones
            if pbones:
                zs = [pb.bone.head_local.z for pb in pbones] + [pb.bone.tail_local.z for pb in pbones]
                z0, z1 = min(zs), max(zs)
                cx = 0.5 * (mn.x + mx.x)

                best_rise = 0.0
                back_dir = 0.0
                for pb in pbones:
                    parent = pb.parent
                    if parent is not None and len(parent.children) == 1:
                        continue  # só inícios de cadeia (raiz ou ramificação)
                    chain_pts = [Vector(pb.bone.head_local)]
                    cursor = pb
                    while len(cursor.children) == 1:
                        cursor = cursor.children[0]
                        chain_pts.append(Vector(cursor.bone.head_local))
                    chain_pts.append(Vector(cursor.bone.tail_local))
                    if len(chain_pts) < 3:
                        continue
                    d = chain_pts[-1] - chain_pts[0]
                    if d.length <= 1e-4:
                        continue
                    max_z = max(p.z for p in chain_pts)
                    rise = max_z - chain_pts[0].z
                    if rise > 0.10 * max(z1 - z0, 1e-6) and rise > best_rise:
                        best_rise = rise
                        base_off = chain_pts[0].x - cx
                        arch_off = max((p.x - cx for p in chain_pts), key=abs)
                        if abs(base_off) > 0.12 * max(span_x, 1e-4):
                            back_dir = base_off
                        elif abs(arch_off) > 0.12 * max(span_x, 1e-4):
                            back_dir = arch_off
                        else:
                            back_dir = d.x
                if back_dir > 0:  # cauda está em +X ⇒ focinho em −X
                    theta = 90.0

    if abs(theta) < 1e-6:
        return {"facing": "-y", "rotated_deg": 0.0, "method": method}

    rot = Matrix.Rotation(math.radians(theta), 4, "Z")
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    for eb in arm.data.edit_bones:
        eb.transform(rot, roll=True)
    bpy.ops.object.mode_set(mode="OBJECT")
    for mo in meshes:
        mo.data.transform(rot)

    return {"facing": "-y", "rotated_deg": theta, "method": method}


def _recover_quadruped_chains(arm: Any, chains: dict[str, list[str]]) -> dict[str, list[str]]:
    """Pós-passe funcional para rigs de quadrúpedes auto-gerados.

    O layout primário assume membros laterais óbvios (humanoides/asas). Patas
    de quadrúpedes nascem quase na linha média (dianteiras saem do tronco) e
    os rigs procedurais usam nomes genéricos (`bone_25..28`, dedos como
    `RightHandFinger*`) — as cadeias caem em tail/neck/wing erradas ou ficam
    sem classe nenhuma, e o gait anima 1 pata só (lobo/escorpião 2026-09).

    Teste funcional, não anatómico: cadeia linear cuja PONTA chega perto do
    chão = pata (par pelo sinal lateral X); ponta que sobe ao topo = cauda;
    ponta a meia altura à frente (quando falta neck) = pescoço. Ordena as
    patas por proximidade à raiz (traseiras primeiro) para o trot diagonal
    de `_gait_phases`.

    Assume lateral = X (modelo canónico; correr
    [`canonicalize_creature_facing`][] antes em rigs "de lado").
    """
    from mathutils import Vector

    pbones = arm.pose.bones
    if not pbones:
        return chains

    root = pbones[0]

    def _linear(start_pb: Any) -> tuple[list[str], Any]:
        chain = [start_pb.name]
        cursor = start_pb
        while len(cursor.children) == 1:
            cursor = cursor.children[0]
            chain.append(cursor.name)
        return chain, cursor

    def _flat() -> set[str]:
        out: set[str] = set()
        for v in chains.values():
            if isinstance(v, list) and v and isinstance(v[0], str):
                out.update(v)
            elif isinstance(v, list):
                for sub in v:
                    if isinstance(sub, list):
                        out.update(sub)
        return out

    # Chão pelas CABEÇAS (juntas — as caudas das patas mergulham abaixo do
    # chão visual); teto por cabeças+caudas (ponta da cauda estende acima).
    z_floor = min(pb.bone.head_local.z for pb in pbones)
    z_ceil = max(z for pb in pbones for z in (pb.bone.head_local.z, pb.bone.tail_local.z))
    h = max(z_ceil - z_floor, 1e-6)
    ground_z = z_floor + max(0.12 * h, 0.02)
    top_z = z_ceil - 0.10 * h

    legs: dict[str, list[list[str]]] = {"r": [], "l": []}
    tail_best: tuple[float, list[str]] | None = None
    neck_best: tuple[float, list[str]] | None = None
    consumed: dict[str, str] = {}  # key anatómica → novo destino

    def _tip_z(names: list[str]) -> float | None:
        tip = pbones.get(names[-1])
        if tip is None:
            return None
        return max(tip.bone.tail_local.z, tip.bone.head_local.z)

    # 1) Multi-pata existente (legs_r/legs_l): manter o que chega ao chão,
    #    expulsar caudas classificadas como perna pelo layout humanoide.
    for side in ("r", "l"):
        for sub in chains.get(f"legs_{side}", []):
            if not sub or _tip_z(list(sub)) is None:
                continue
            tz = _tip_z(list(sub)) or 0.0
            if tz <= ground_z:
                legs[side].append([str(b) for b in sub])
            elif tz >= top_z:
                start = pbones.get(sub[0])
                rise = tz - (start.bone.head_local.z if start else 0.0)
                if tail_best is None or rise > tail_best[0]:
                    tail_best = (rise, [str(b) for b in sub])

    seen = {frozenset(c) for lst in legs.values() for c in lst}

    # 2) Cadeias roubadas por chaves anatómicas + as que nunca receberam classe.
    stolen_keys = ("neck", "tail", "wing_r", "wing_l", "leg_r", "leg_l")
    candidates: list[tuple[list[str], str]] = []  # (chain, origem)
    for key in stolen_keys:
        v = chains.get(key)
        if isinstance(v, list) and v and isinstance(v[0], str):
            start = pbones.get(v[0])
            if start is not None:
                chain, _tip = _linear(start)
                if frozenset(chain) not in seen:
                    candidates.append((chain, key))
    classified = _flat()
    for pb in pbones:
        if pb.name in classified:
            continue
        parent = pb.parent
        if parent is None or parent.name in classified:
            chain, _tip = _linear(pb)
            if len(chain) >= 3 and frozenset(chain) not in seen:
                candidates.append((chain, "unclassified"))

    # 3) Destino funcional de cada cadeia: chão = pata, topo = cauda,
    #    meia altura órfã = pescoço/cabeça disfarçado.
    for chain, origin in candidates:
        tz = _tip_z(chain)
        start = pbones.get(chain[0])
        if tz is None or start is None:
            continue
        tip = pbones.get(chain[-1])
        if tz <= ground_z:
            lateral = tip.bone.head_local.x if abs(tip.bone.head_local.x) > 0.02 else start.bone.head_local.x
            legs["r" if lateral > 0 else "l"].append(chain)
            seen.add(frozenset(chain))
            if origin in stolen_keys:
                consumed[origin] = "legs"
        elif tz >= top_z and not (origin == "neck" and tip.children):
            # A high branching head can carry both ears and front legs.
            rise = tz - start.bone.head_local.z
            if tail_best is None or rise > tail_best[0]:
                tail_best = (rise, chain)
            if origin in stolen_keys:
                consumed[origin] = "tail"
        elif origin == "neck" or (
            origin == "wing_l" and (chains.get("neck") is None or consumed.get("neck") == "legs")
        ):
            if neck_best is None or tz > neck_best[0]:
                neck_best = (tz, chain)
            consumed[origin] = "neck"

    # 4) Aplicar: limpar as chaves cujo conteúdo mudou de destino, escrever
    #    legs (traseiras primeiro = fases do trot diagonal) e cauda/pescoço.
    if legs["r"] or legs["l"] or tail_best is not None:
        for origin in consumed:
            chains.pop(origin, None)
        root_z = Vector(root.bone.head_local)
        # A paw may cross the centreline, and imported left/right names can
        # describe the wrong limb. Pair the attachments at each end of the
        # trunk, then compare lateral positions within each pair.
        distinct = {tuple(leg): leg for side_legs in legs.values() for leg in side_legs}
        if len(distinct) == 4:

            def attachment(leg: list[str]) -> Vector:
                return (
                    (pbones[leg[0]].bone.head_local + pbones[leg[1]].bone.head_local) * 0.5
                    if len(leg) > 1
                    else pbones[leg[0]].bone.head_local
                )

            by_depth = sorted(distinct.values(), key=lambda leg: attachment(leg).y)
            legs = {"r": [], "l": []}
            for pair in (by_depth[:2], by_depth[2:]):
                left, right = sorted(pair, key=lambda leg: attachment(leg).x)
                legs["l"].append(left)
                legs["r"].append(right)
        for side in ("r", "l"):
            uniq: list[list[str]] = []
            seen_side: set[frozenset] = set()
            for c in legs[side]:
                fs = frozenset(c)
                if fs not in seen_side:
                    seen_side.add(fs)
                    uniq.append(c)
            uniq.sort(key=lambda c: (Vector(pbones.get(c[0]).bone.head_local) - root_z).length)
            chains[f"legs_{side}"] = uniq
            if uniq:
                chains[f"leg_{side}"] = list(uniq[0])
            else:
                chains.pop(f"leg_{side}", None)
        if tail_best is not None:
            chains["tail"] = tail_best[1]
        if neck_best is not None and not chains.get("neck"):
            chains["neck"] = neck_best[1]
        # O braço humanoide que sobrou (wing sem ser pata/cauda/pescoço) não
        # deve levar flap de asa ao pescoço/cabeça do quadrúpede.
        if chains.get("neck") and chains.get("wing_l") and set(chains["wing_l"]) == set(chains["neck"]):
            chains.pop("wing_l")

    return chains


def _extract_fingers(arm: Any, chains: dict[str, list[str]]) -> None:
    """Extrai cadeias de dedos como filhos do bone 'hand' em cada braço.

    Os dedos já estão em arm_r/arm_l (via _collect_all interno), mas sem chain
    própria ficavam rígidos. Aqui criamos fingers_r/fingers_l com todas as
    sub-cadeias que ramificam do hand.
    """

    def _all_descendants(pb: Any) -> list[str]:
        out = [pb.name]
        for c in pb.children:
            out.extend(_all_descendants(c))
        return out

    for side in ("r", "l"):
        arm_chain = chains.get(f"arm_{side}", [])
        if len(arm_chain) < 4:
            continue
        hand_name = arm_chain[3]  # shoulder/upper/fore/hand
        hand_pb = arm.pose.bones.get(hand_name)
        if hand_pb is None:
            continue
        fingers: list[str] = []
        for child in hand_pb.children:
            fingers.extend(_all_descendants(child))
        if fingers:
            chains[f"fingers_{side}"] = fingers


def _extract_head_accessories(arm: Any, chains: dict[str, list[str]]) -> None:
    """Extrai acessórios de cabeça (chapéu, cabelo, orelhas) como filhos de Head.

    Head é tipicamente o último bone do chain 'neck'. Os seus filhos que não
    sejam o pescoço (já classificado) são acessórios.
    """

    def _all_descendants(pb: Any) -> list[str]:
        out = [pb.name]
        for c in pb.children:
            out.extend(_all_descendants(c))
        return out

    neck_chain = chains.get("neck", [])
    if not neck_chain:
        return
    head_name = neck_chain[-1]
    head_pb = arm.pose.bones.get(head_name)
    if head_pb is None:
        return
    accessories: list[str] = []
    classified = set(neck_chain)
    for side in ("l", "r"):
        for leg in chains.get(f"legs_{side}", []):
            classified.update(leg)
    for child in head_pb.children:
        if child.name in classified:
            continue
        accessories.extend(name for name in _all_descendants(child) if name not in classified)
    if accessories:
        chains["head_accessories"] = accessories


def rename_bones_from_chains(armature_name: str) -> dict[str, list[str]]:
    bpy = _bpy()
    arm = bpy.data.objects.get(armature_name)
    if arm is None or arm.type != "ARMATURE":
        return {}

    chains = _classify_bone_chains(armature_name)
    if not chains:
        return {}

    # Naming canónico humanoide = Quaternius/UE5 (igual ao Rigging3D), para o
    # retarget do pack Quaternius mapear 1:1. Cadeias de criatura (tail/wing)
    # mantêm nomes descritivos próprios.
    _CHAIN_NAMES: dict[str, list[str]] = {
        "body": ["pelvis"],
        "spine": ["spine_01", "spine_02", "spine_03", "spine_04", "spine_05"],
        "neck": ["neck_01", "neck_02", "neck_03"],
        "head": ["Head"],
        "leg_r": ["thigh_r", "calf_r", "foot_r", "ball_r"],
        "leg_l": ["thigh_l", "calf_l", "foot_l", "ball_l"],
        "arm_r": ["clavicle_r", "upperarm_r", "lowerarm_r", "hand_r"],
        "arm_l": ["clavicle_l", "upperarm_l", "lowerarm_l", "hand_l"],
        "tail": ["Tail", "Tail1", "Tail2", "Tail3", "Tail4", "Tail5", "Tail6", "Tail7"],
        "wing_r": ["RightWing", "RightWing1", "RightWing2", "RightWing3"],
        "wing_l": ["LeftWing", "LeftWing1", "LeftWing2", "LeftWing3"],
        "wing_r_fingers": ["RightWingFinger1", "RightWingFinger2", "RightWingFinger3"],
        "wing_l_fingers": ["LeftWingFinger1", "LeftWingFinger2", "LeftWingFinger3"],
        "fingers_r": ["RightHandFinger1", "RightHandFinger2", "RightHandFinger3"],
        "fingers_l": ["LeftHandFinger1", "LeftHandFinger2", "LeftHandFinger3"],
        "head_accessories": ["HeadAccessory1", "HeadAccessory2", "HeadAccessory3"],
    }

    renamed: dict[str, str] = {}

    for chain_key, bone_names in chains.items():
        # legs_r/legs_l são listas de listas (multi-leg); o rename opera sobre
        # bone names planos, não sub-listas. Saltar (as patas mantêm os nomes
        # já atribuídos pelo Rigging3D ou pelo chain leg_r/leg_l principal).
        if chain_key in ("legs_r", "legs_l"):
            continue
        name_pool = _CHAIN_NAMES.get(chain_key, [])
        for ci, old_name in enumerate(bone_names):
            if name_pool:
                new_name = name_pool[ci] if ci < len(name_pool) else f"{name_pool[-1]}_{ci}"
            else:
                # Chain sem pool de nomes (e.g. leg_l/leg_r extras): preservar.
                continue
            bone = arm.pose.bones.get(old_name) if old_name else None
            if bone is None:
                continue
            if old_name.startswith("bone_"):
                # Colisão (nome canónico já ocupado por outra cadeia — ex. 2.ª
                # pata num quadrúpede): preservar o nome original; o runtime
                # consome clips, não nomes canónicos.
                if new_name in arm.pose.bones:
                    continue
                bone.name = new_name
                renamed[old_name] = new_name

    if renamed:
        updated_chains: dict[str, list[str]] = {}
        for chain_key, bone_names in chains.items():
            # legs_r/legs_l são listas de listas (multi-leg); o rename opera
            # sobre bone names, não sub-listas. Preservar a estrutura.
            if chain_key in ("legs_r", "legs_l"):
                updated_chains[chain_key] = [[renamed.get(b, b) for b in leg] for leg in bone_names]
            else:
                updated_chains[chain_key] = [renamed.get(b, b) for b in bone_names]
        return updated_chains

    return chains


# ---------------------------------------------------------------------------
# Generic rig-aware rotation axes
#
# Procedural clips used to write rotations on hardcoded local euler indices
# (X=hip/body, Z=knee, Y=wings). That only works if every bone happens to share
# the same local orientation — which auto-rigs (UniRig) do not. The result was
# knees/arms bending on the wrong axis ("strange" joints).
#
# Instead we derive, per bone, which *local* euler component rotates the bone
# about the desired *world* axis, plus the sign. The "swing" axis (forward/back
# pendulum, and joint flexion) is `bonedir × forward`: for a leg pointing down
# this is the mediolateral axis, but for an arm pointing sideways it is the
# vertical axis — exactly what natural swing requires. "yaw" is rotation about
# world up (used for turning / spine twist).
# ---------------------------------------------------------------------------

_WORLD_UP = (0.0, 0.0, 1.0)


def _quadruped_forward(arm_obj: Any, chains: dict[str, list]):
    """Longitudinal axis between paired limb attachments in canonical rig space."""
    from mathutils import Vector

    left, right = chains.get("legs_l", []), chains.get("legs_r", [])
    if len(left) != 2 or len(right) != 2:
        return None
    bones = arm_obj.data.bones
    axis = Vector((0.0, 0.0, 0.0))
    for pair in (left, right):
        a, b = sorted((bones[leg[0]].head_local for leg in pair), key=lambda point: point.y)
        axis += b - a
    axis.z = 0.0
    if axis.length < 1e-4:
        return None
    neck, body = chains.get("neck") or chains.get("spine"), chains.get("body")
    # Without a trunk landmark the facing contract is Blender -Y.
    if not neck or not body or axis.dot(bones[neck[-1]].tail_local - bones[body[0]].head_local) <= 0:
        axis.negate()
    return axis.normalized()


def _detect_forward(arm_obj: Any, chains: dict[str, list[str]]):
    """Horizontal forward direction of the rig (toes point forward). Falls back
    to -Y (Blender front), which is also the glTF-import convention."""
    from mathutils import Vector

    axis = _quadruped_forward(arm_obj, chains)
    if axis is not None:
        return axis
    axis = _arthropod_forward(arm_obj, chains)
    if axis is not None:
        return axis
    fwd = Vector((0.0, 0.0, 0.0))
    for key in ("leg_r", "leg_l"):
        names = chains.get(key, [])
        if len(names) >= 3:
            foot = arm_obj.data.bones.get(names[2])
            if foot is not None:
                d = foot.tail_local - foot.head_local
                d.z = 0.0
                if d.length > 1e-4:
                    fwd += d.normalized()
    if fwd.length < 1e-4:
        return Vector((0.0, -1.0, 0.0))
    return fwd.normalized()


def _resolve_bone_axes(arm_obj: Any, bone_name: str, forward: Any) -> dict | None:
    """Map world swing/yaw rotations to this bone's local euler index + sign."""
    from mathutils import Vector

    b = arm_obj.data.bones.get(bone_name)
    if b is None:
        return None
    rot = b.matrix_local.to_3x3()
    cols = [rot.col[0], rot.col[1], rot.col[2]]

    bonedir = b.tail_local - b.head_local
    if bonedir.length < 1e-6:
        bonedir = cols[1].copy()
    bonedir = bonedir.normalized()

    swing = bonedir.cross(forward)
    if swing.length < 1e-4:
        swing = Vector((1.0, 0.0, 0.0))
    swing = swing.normalized()

    def best(target) -> tuple[int, float]:
        dots = [cols[i].dot(target) for i in range(3)]
        k = max(range(3), key=lambda i: abs(dots[i]))
        return k, (1.0 if dots[k] >= 0.0 else -1.0)

    # swing: pendulum/flexion (bonedir × forward). medio: rotation about the
    # world mediolateral (X) axis — the real forward/back swing for a limb that
    # has been brought down to the side. lift: rotation about the world forward
    # axis — raises/lowers a limb in the frontal plane (arm adduction). yaw:
    # rotation about world up (turn/twist).
    return {
        "swing": best(swing),
        "medio": best(Vector((1.0, 0.0, 0.0))),
        "lift": best(Vector((0.0, 1.0, 0.0))),
        "yaw": best(Vector(_WORLD_UP)),
    }


def _build_axes_map(arm_obj: Any, chains: dict[str, list[str]], forward: Any, keys: tuple[str, ...]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for key in keys:
        val = chains.get(key, [])
        # legs_r/legs_l são listas de listas (uma sub-lista por pata individual).
        # Achatar para iterar os bone names.
        if val and isinstance(val[0], list):
            flat = [bn for leg in val for bn in leg]
        else:
            flat = val
        for bn in flat:
            ax = _resolve_bone_axes(arm_obj, bn, forward)
            if ax is not None:
                out[bn] = ax
    return out


def _key_humanoid_bone(
    pb: Any,
    axes: dict,
    frame: int,
    *,
    swing: float = 0.0,
    bend: float = 0.0,
    yaw: float = 0.0,
    medio: float = 0.0,
    lift: float = 0.0,
) -> None:
    """Set a bone's pose for one frame from a zero baseline (deterministic, no
    residual cross-talk). `swing` = forward(+)/back(-) about the bone's natural
    pendulum axis; `bend` = flexion(+, tail back); `medio` = forward/back about
    the world mediolateral axis (arm pendulum once lowered); `lift` = raise(+)/
    lower(-) in the frontal plane (arm adduction); `yaw` = turn about world up."""
    e = [0.0, 0.0, 0.0]
    si, ss = axes["swing"]
    e[si] += ss * (swing - bend)
    if medio:
        mi, ms = axes["medio"]
        e[mi] += ms * medio
    if lift:
        li, ls = axes["lift"]
        e[li] += ls * lift
    yi, ys = axes["yaw"]
    e[yi] += ys * yaw
    _set_pose_bone_rotation(pb, (e[0], e[1], e[2]))
    pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)


def _gait_phases(n_legs_per_side: int) -> list[float]:
    """Phase offsets (em fracções de ciclo) para N patas de um lado.

    Suporte multi-pata para aracnídeos (8) e insetos (6):
    - 1 pata/lado (bípede): [0.0] — a outra perna está anti-fase via lado oposto.
    - 2 patas/lado (quadrúpede): [0.0, 0.5] — trot diagonal.
    - 3 patas/lado (inseto hexápode): [0.0, 0.5, 0.5] — trípede alternado
      (R1+R3+L2 em fase, R2+L1+L3 anti-fase).
    - 4 patas/lado (aracnídeo): [0.0, 0.5, 0.5, 0.0] — tetrapod alternado.

    O lado oposto (legs_l) é sempre anti-fase do lado direito, pelo que basta
    definir o pattern dum lado e somar 0.5 para o outro.
    """
    if n_legs_per_side <= 1:
        return [0.0]
    if n_legs_per_side == 2:
        return [0.0, 0.5]
    if n_legs_per_side == 3:
        return [0.0, 0.5, 0.5]
    # 4+ patas/lado: alternar em 2 grupos (tetrapod). Generaliza para N par.
    return [0.0 if i % 2 == 0 else 0.5 for i in range(n_legs_per_side)]


def _split_front_hind_legs(
    arm_obj: Any,
    chains: dict[str, list],
    forward: Any,
) -> tuple[dict[str, list], dict[str, list]]:
    """Classifica as patas de ``legs_r``/``legs_l`` em DIANTEIRAS vs TRASEIRAS.

    Critério anatómico: projeção do anexo da pata (head do 1.º osso) no eixo
    forward do rig — dianteiras têm maior projeção (perto do pescoço/ombro),
    traseiras menor (perto da pelvis/cauda). Devolve ``(front, hind)`` com
    ``{"r": [leg, ...], "l": [leg, ...]}`` ordenados (dianteiras primeiro
    dentro de cada lado). Rigs com 1 pata/lado ficam tudo em ``front``
    (sem noção frente/trás); com N ímpar por lado, o sobrante vai para trás.
    """
    fx = float(getattr(forward, "x", 0.0))
    fy = float(getattr(forward, "y", 0.0))
    front: dict[str, list] = {"r": [], "l": []}
    hind: dict[str, list] = {"r": [], "l": []}

    def proj(names: list) -> float:
        b = arm_obj.data.bones.get(names[0]) if names else None
        if b is None:
            return 0.0
        h = b.head_local
        return float(h.x) * fx + float(h.y) * fy

    for side in ("r", "l"):
        legs = list(chains.get(f"legs_{side}", []) or [])
        if not legs:
            main = chains.get(f"leg_{side}", [])
            if main:
                legs = [main]
        ordered = sorted(legs, key=proj, reverse=True)
        n = len(ordered)
        if n >= 2:
            front[side] = ordered[: n // 2]
            hind[side] = ordered[n // 2 :]
        else:
            front[side] = ordered
    return front, hind


def _gallop_phases(front: dict[str, list], hind: dict[str, list]) -> dict[tuple[str, ...], float] | None:
    """Fases do GALOPE TRANSVERSO para 2+2 patas — None fora desse caso.

    Traseiras arrancam em sequência rápida (Δ0.10), dianteiras a meio ciclo
    (Δ0.10 entre si), suspensão no último quarto — o walk fica com o trot
    diagonal (legível às velocidades de jogo) e o run ganha o gait assimétrico
    real dos quadrúpedes. Aracnídeos/insetos (>2 patas/lado) devolvem None e
    mantêm o gait alternado.
    """
    if len(front["r"]) == len(front["l"]) == len(hind["r"]) == len(hind["l"]) == 1:
        return {
            tuple(hind["r"][0]): 0.0,
            tuple(hind["l"][0]): 0.10,
            tuple(front["r"][0]): 0.50,
            tuple(front["l"][0]): 0.60,
        }
    return None


def _ik_leg_cycle(
    arm_obj: Any,
    leg: list[str],
    *,
    forward: Any,
    frame_start: int,
    total: int,
    cycles: float,
    phase: float,
    stride: float,
    lift: float,
    gain: float = 1.0,
    stance: float = 0.5,
    ground_paw: bool = False,
) -> None:
    """Anima uma pata por IK de dois ossos ao longo do corpo.

    Porquê IK e não FK: em rigs auto-gerados (SkinTokens) os ossos têm
    orientações/roll arbitrários — o mapeamento "eixo local mais próximo do
    swing" degrada e a pata marcha em DIAGONAL (lobo: pata dianteira com mais
    deslocamento lateral que frontal; passada "de caranguejo"). Aqui o ciclo
    define o ALVO do pé — frente/trás no eixo forward do corpo, com lift no
    swing e contacto no stance — e o solver analítico (2 ossos + pole, o mesmo
    do passe IK) coloca a junta. A passada é sagital por construção,
    independentemente dos eixos locais dos ossos.

    Args:
        leg: cadeia da pata (upper, lower, foot?, toe?).
        forward: direção forward do rig (espaço armature, horizontal).
        stride: amplitude frente/trás do pé (metros).
        lift: altura máxima do pé no swing (metros).
        gain: multiplicador de passada (traseiras mais drive).
        stance: fração do ciclo com a pata em apoio.
        ground_paw: ancora o alvo e a orientação da pata no espaço do armature.
    """
    import math as _math

    import numpy as np
    from mathutils import Quaternion, Vector

    from . import ik as _ik

    if len(leg) < 2:
        return
    upper, lower = leg[0], leg[1]
    foot = leg[2] if len(leg) > 2 else None
    pb_u = arm_obj.pose.bones.get(upper)
    pb_l = arm_obj.pose.bones.get(lower)
    b_up = arm_obj.data.bones.get(upper)
    b_lo = arm_obj.data.bones.get(lower)
    if pb_u is None or pb_l is None or b_up is None or b_lo is None:
        return
    pb_u.rotation_mode = "QUATERNION"
    pb_l.rotation_mode = "QUATERNION"

    # Alvo de repouso = tornozelo no REST (espaço armature). Os "elos" EFETIVOS
    # são os OFFSETS entre heads (não os comprimentos dos ossos): os auto-rigs
    # do SkinTokens têm ossos DESCONECTADOS (gap tail→head do filho) — usar os
    # comprimentos dava um alcance irreal, o solver gerava joelhos impossíveis
    # e o pé disparava de lado. Com os offsets, o alcance fecha com o rest.
    b_foot = arm_obj.data.bones.get(foot) if foot else None
    p0 = Vector(b_foot.head_local) if b_foot is not None else Vector(b_lo.tail_local)
    r1 = b_up.matrix_local.to_quaternion()
    r2 = b_lo.matrix_local.to_quaternion()
    o1_local = r1.inverted() @ (Vector(b_lo.head_local) - Vector(b_up.head_local))
    o2_local = r2.inverted() @ (p0 - Vector(b_lo.head_local))
    l1 = float(o1_local.length)
    l2 = float(o2_local.length)
    if l1 < 1e-4 or l2 < 1e-4:
        return
    o1_dir = o1_local.normalized()
    o2_dir = o2_local.normalized()
    prev_quat = arm_obj.data.bones[upper].parent
    rp = prev_quat.matrix_local.to_quaternion() if prev_quat is not None else Quaternion()

    chain = _ik.TwoBoneChain("leg", upper, lower, foot)
    lim = _ik.load_limits().roles.get("leg", _ik.ChainLimit())
    pole_v = _ik._resolve_pole(arm_obj, chain, lim, forward)
    fwd = Vector((forward.x, forward.y, 0.0))
    if fwd.length < 1e-6:
        fwd = Vector((0.0, -1.0, 0.0))
    fwd.normalize()
    # Plano de dobra SAGITAL: remove a componente lateral do pole (rigs
    # auto-gerados têm o "joelho" de rest fora do plano sagital — o plano de
    # dobra inclina e o pé deriva de lado ao longo do ciclo). Mantém o sinal
    # frente/trás da dobra de rest.
    lat_u = Vector((-fwd.y, fwd.x, 0.0))
    pole_v = pole_v - lat_u * pole_v.dot(lat_u)
    if pole_v.length < 1e-4:
        pole_v = -fwd
    pole_v.normalize()
    # Tudo expresso no frame do PAI do quadril (corpo): o corpo oscila
    # (yaw/lean/bob) e alvos fixos no MUNDO faziam o quadril afastar-se
    # lateralmente do alvo — o IK esticava a pata de lado. Com alvos
    # body-relative a passada é sagital no referencial do corpo.
    body_pb = pb_u.parent
    if body_pb is not None:
        r_body_rest = body_pb.bone.matrix_local.to_quaternion()
        p_local = r_body_rest.inverted() @ (p0 - Vector(body_pb.bone.head_local))
        fwd_local = r_body_rest.inverted() @ fwd
        up_local = r_body_rest.inverted() @ Vector((0.0, 0.0, 1.0))
        pole_local = r_body_rest.inverted() @ pole_v
    else:
        p_local, fwd_local, up_local, pole_local = p0, fwd, Vector((0.0, 0.0, 1.0)), pole_v
    r1_arr = np.array([r1.w, r1.x, r1.y, r1.z], dtype=float)
    rp_arr = np.array([rp.w, rp.x, rp.y, rp.z], dtype=float)
    bpy = _bpy()

    def _n(v: Any) -> np.ndarray:
        return np.array([v.x, v.y, v.z], dtype=float)

    def _nq(q: Any) -> np.ndarray:
        return np.array([q.w, q.x, q.y, q.z], dtype=float)

    def _mq(q: np.ndarray) -> Quaternion:
        return Quaternion((float(q[0]), float(q[1]), float(q[2]), float(q[3])))

    prev: dict[str, Quaternion] = {}
    for fi in range(total):
        t = fi / max(total - 1, 1)
        frame = frame_start + fi
        bpy.context.scene.frame_set(frame)
        bpy.context.view_layer.update()
        phi = (t * cycles + phase) % 1.0
        # Stance recedes at ground speed. Swing lifts and advances the paw.
        if phi < stance:
            w = phi / stance
            s = 0.5 * stride * gain * (1.0 - 2.0 * w)
            h = 0.0
        else:
            w = (phi - stance) / (1.0 - stance)
            s = stride * gain * (_smoothstep01(w) - 0.5)
            h = lift * _math.sin(_math.pi * w) ** 2
        if body_pb is not None:
            wb = body_pb.matrix.to_quaternion()
            b_pos = Vector(body_pb.matrix.translation)
        else:
            wb = Quaternion()
            b_pos = Vector((0.0, 0.0, 0.0))
        if ground_paw:
            # An in-place treadmill step is expressed in armature space.
            # A shoulder roll must not drag the planted pad with the chest.
            target_v = p0 + fwd * s + Vector((0.0, 0.0, h))
        else:
            target_v = b_pos + (wb @ p_local) + (wb @ fwd_local) * s + (wb @ up_local) * h
        pole_frame_v = wb @ pole_local
        pole_frame = np.array([pole_frame_v.x, pole_frame_v.y, pole_frame_v.z], dtype=float)
        root_v = Vector(pb_u.matrix.translation)
        knee_new = _ik.two_bone_knee_position(_n(root_v), _n(target_v), l1, l2, pole_frame)
        knee_new_v = Vector((float(knee_new[0]), float(knee_new[1]), float(knee_new[2])))
        # AIM ABSOLUTO a partir do REST (não arco-mínimo incremental): a pose de
        # repouso destes rigs é esquiçada — arcos incrementais acumulavam twist
        # fora do plano e o pé derivava lateralmente. Aqui a direção-alvo é
        # exata e o twist segue o rest (sem drift).
        wp = pb_u.parent.matrix.to_quaternion() if pb_u.parent else Quaternion()
        wp_arr = _nq(wp)
        w1_rest_cur = _mq(_ik.q_mul(_ik.q_mul(wp_arr, _ik.q_conj(rp_arr)), r1_arr))
        dir1_rest = w1_rest_cur @ o1_dir
        d1 = knee_new_v - root_v
        d1.normalize()
        q1 = _ik.rotation_between(_n(dir1_rest), _n(d1))
        w1_mq = _mq(_ik.q_mul(q1, _nq(w1_rest_cur)))
        w2_rest_cur = w1_mq @ r1.inverted() @ r2
        dir2_rest = w2_rest_cur @ o2_dir
        d2 = target_v - knee_new_v
        d2.normalize()
        q2 = _ik.rotation_between(_n(dir2_rest), _n(d2))
        w2_mq = _mq(_ik.q_mul(q2, _nq(w2_rest_cur)))
        # B1 = R1⁻¹·Rp·Wp⁻¹·W1n ; B2 = R2⁻¹·R1·W1n⁻¹·W2n (identidade de cadeia
        # — ver docs/findings/ANIMATOR_IK_LIMITS_FINDINGS.md).
        basis1_mq = r1.inverted() @ rp @ wp.inverted() @ w1_mq
        basis2_mq = r2.inverted() @ r1 @ w1_mq.inverted() @ w2_mq
        rotations = [(upper, basis1_mq), (lower, basis2_mq)]
        if ground_paw and b_foot is not None:
            # Hold the distal paw in its rest orientation. Otherwise long hocks/toes swing sideways past the IK end.
            r3 = b_foot.matrix_local.to_quaternion()
            rotations.append((b_foot.name, r3.inverted() @ r2 @ w2_mq.inverted() @ r3))
        for bone, basis in rotations:
            pq = prev.get(bone)
            if pq is not None and basis.dot(pq) < 0.0:
                basis.negate()
            prev[bone] = basis.copy()
            arm_obj.pose.bones[bone].rotation_mode = "QUATERNION"
            arm_obj.pose.bones[bone].rotation_quaternion = basis
            arm_obj.pose.bones[bone].keyframe_insert(data_path="rotation_quaternion", frame=frame)


def _locomotion_cycle(
    arm_obj: Any,
    chains: dict[str, list[str]],
    forward: Any,
    *,
    frame_start: int,
    total: int,
    cycles: float,
    hip_amp: float,
    knee_swing: float,
    knee_stance: float,
    ankle_amp: float,
    arm_amp: float,
    arm_decay: float,
    arm_adduct: float,
    body_lean: float,
    spine_twist: float,
    body_bob: float = 0.0,
    leg_phase_by_leg: dict[tuple[str, ...], float] | None = None,
    spine_flex_amp: float = 0.0,
    bob_freq: float = 2.0,
    bob_phase: float = 0.0,
) -> None:
    """Shared walk/run engine: anatomically-correct hip swing + knee flexion +
    contralateral arm swing, all on rig-resolved axes.

    ``leg_phase_by_leg`` (galope): fases EXPLÍCITAS por pata — ignoram a
    anti-fase de lado (o galope transverso tem ambos os pares do mesmo lado a
    ~0.1 de distância, não 0.5). ``spine_flex_amp``: flexão/estiramento da
    espinha a 1× ciclo (recolha/estiramento do galope). ``bob_freq``/``bob_phase``:
    o bob do quadrúpede trotador tem 2 dips/ciclo (default); o galope tem 1
    arco de voo/ciclo (``bob_freq=1.0``, desfasado para o pico na suspensão).
    """
    import math

    bpy = _bpy()
    axes = _build_axes_map(
        arm_obj,
        chains,
        forward,
        ("body", "spine", "neck", "leg_r", "leg_l", "legs_r", "legs_l", "arm_r", "arm_l"),
    )
    two_pi = math.pi * 2.0
    # Primitivos de movimento orgânico (noise + easing) — eliminam o aspecto
    # "robótico" de ciclos perfeitamente periódicos.
    from ._motion import fbm, shaped_cos

    def hip_swing(phi: float) -> float:
        # +forward at heel-strike (phi=0), -back at toe-off (phi=0.5).
        # shaped_cos desacelera nos picos (weight shift natural) vs cos puro.
        return hip_amp * shaped_cos(phi)

    def knee_flex(phi: float, cushion: float = 1.0) -> float:
        # Slight cushion in stance, large flexion mid-swing to clear the ground.
        # Stance onset envolvido em smoothstep para evitar joelho "duro".
        if phi < 0.5:
            w = phi / 0.5
            return knee_stance * cushion * (0.5 - 0.5 * math.cos(w * two_pi)) * _smoothstep01(w)
        w = (phi - 0.5) / 0.5
        return knee_swing * math.sin(w * math.pi)

    def anim_leg(names: list[str], phase: float, gain: float = 1.0, cushion: float = 1.0) -> None:
        for ci, bn in enumerate(names):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb is None or ax is None:
                continue
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                phi = (t * cycles + phase) % 1.0
                bpy.context.scene.frame_set(frame)
                # Jitter orgânico por stride (±1% no hip, ±0.5% no knee).
                noise_hip = hip_amp * 0.01 * fbm(t * cycles, seed=ci)
                if ci == 0:  # hip
                    _key_humanoid_bone(pb, ax, frame, swing=hip_swing(phi) * gain + noise_hip)
                elif ci == 1:  # knee
                    _key_humanoid_bone(
                        pb,
                        ax,
                        frame,
                        bend=knee_flex(phi, cushion),
                        swing=(hip_swing(phi) + noise_hip) * 0.12,
                    )
                elif ci == 2:  # ankle/foot: counter-rotate (shaped_cos) to stay roughly flat
                    _key_humanoid_bone(pb, ax, frame, swing=-ankle_amp * shaped_cos(phi))
                elif ci == 3:  # toe: curl during push-off (phi em ~0.6-0.8 = stance final)
                    # Toe planta no chão no contato, curl para cima no push-off,
                    # relaxa no swing. Onset suavizado com smoothstep.
                    if 0.5 < phi < 1.0:
                        w = (phi - 0.5) / 0.5
                        push = math.sin(w * math.pi) * _smoothstep01(w)
                    else:
                        push = 0.0
                    _key_humanoid_bone(pb, ax, frame, bend=0.35 * push)

    def anim_arm(names: list[str], phase: float, side: float) -> None:
        # Bring the arm down from the A-pose to the side (constant adduction via
        # the frontal axis), then swing it forward/back about the world
        # mediolateral axis — an arm left pointing sideways can't pendulum.
        # Phase lag subtil: braços seguem as pernas com ~0.05 de delay (overlapping action).
        for ci, bn in enumerate(names[:3]):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb is None or ax is None:
                continue
            scale = max(0.3, 1.0 - ci * arm_decay)
            adduct = arm_adduct if ci < 2 else arm_adduct * 0.4
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                # Lag: braço segue a perna com 0.05 de fase (whip natural).
                phi = (t * cycles + phase + 0.05 * (ci + 1)) % 1.0
                bpy.context.scene.frame_set(frame)
                # Jitter orgânico no braço (±1.5%).
                noise_arm = arm_amp * scale * 0.015 * fbm(t * cycles, seed=ci + 10)
                _key_humanoid_bone(
                    pb,
                    ax,
                    frame,
                    medio=arm_amp * scale * shaped_cos(phi) + noise_arm,
                    lift=side * adduct,
                )

    def anim_spine() -> None:
        for ci, bn in enumerate(chains.get("spine", [])):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb is None or ax is None:
                continue
            scale = max(0.3, 1.0 - ci * 0.2)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                phi = (t * cycles) % 1.0
                bpy.context.scene.frame_set(frame)
                # Flexão 1× ciclo (galope): recolhe na compressão, estica no
                # estiramento — a espinha é a mola do galope.
                flex = spine_flex_amp * scale * math.cos(phi * two_pi)
                _key_humanoid_bone(
                    pb,
                    ax,
                    frame,
                    swing=body_lean * scale + flex,
                    yaw=spine_twist * scale * shaped_cos(phi),
                )

    # Hips: gentle forward lean + a real vertical bob (translate the root bone
    # along world up). Two dips per stride, lowest at foot contact.
    # Bob com jitter orgânico para strides não-idênticos.
    for bn in chains.get("body", []):
        pb = arm_obj.pose.bones.get(bn)
        ax = axes.get(bn)
        if pb is None or ax is None:
            continue
        ui, us = ax["yaw"]  # local axis aligned with world up
        for fi in range(total):
            t = fi / max(total - 1, 1)
            frame = frame_start + fi
            phi = (t * cycles) % 1.0
            bpy.context.scene.frame_set(frame)
            _key_humanoid_bone(
                pb,
                ax,
                frame,
                swing=body_lean * 0.5 + body_lean * 0.2 * math.cos(phi * two_pi * 2),
            )
            if body_bob > 0.0:
                # Jitter no bob (±10%) para cada stride variar ligeiramente.
                bob_noise = 1.0 + 0.1 * fbm(t * cycles, seed=99)
                loc = [0.0, 0.0, 0.0]
                loc[ui] = us * (-body_bob * math.cos(phi * two_pi * bob_freq + bob_phase) * bob_noise)
                pb.location = (loc[0], loc[1], loc[2])
                pb.keyframe_insert(data_path="location", frame=frame)

    anim_spine()
    # Multi-leg gait: iterar todas as patas individuais (legs_r/legs_l) com
    # phase offset por pata. Bípedes (1 pata/lado) caem no gateio anti-fase
    # atual. Aracnídeos/insetos usam trot/tétrpod alternado.
    legs_r = chains.get("legs_r", [])
    legs_l = chains.get("legs_l", [])
    if legs_r or legs_l:
        # Papel anatómico por pata: traseiras têm mais drive (impulso),
        # dianteiras mais cushion (travão/amortecimento).
        front, hind = _split_front_hind_legs(arm_obj, chains, forward)
        four_beat_walk = leg_phase_by_leg is None and len(legs_r) == len(legs_l) == 2
        if four_beat_walk:
            # Touchdowns: hind-right, fore-right, hind-left, fore-left.
            leg_phase_by_leg = {
                tuple(hind["r"][0]): 0.0,
                tuple(front["r"][0]): 0.75,
                tuple(hind["l"][0]): 0.5,
                tuple(front["l"][0]): 0.25,
            }
        roles: dict[tuple[str, ...], tuple[float, float]] = {}
        for leg in front["r"] + front["l"]:
            roles[tuple(leg)] = (0.95, 1.15)  # (gain hip, cushion knee)
        for leg in hind["r"] + hind["l"]:
            roles[tuple(leg)] = (1.12, 0.9)

        def _anim_role(leg: list[str], phase: float) -> None:
            from mathutils import Vector as _V

            gain, _cushion = roles.get(tuple(leg), (1.0, 1.0))
            # Passada/trajetória do pé derivadas do hip_amp e do comprimento da
            # pata (walk ~0.45 rad → ~45% do comprimento; run amplia).
            leg_len = 0.5
            if len(leg) >= 2:
                b0 = arm_obj.data.bones.get(leg[0])
                b1 = arm_obj.data.bones.get(leg[1])
                if b0 is not None and b1 is not None:
                    leg_len = float((_V(b0.tail_local) - _V(b0.head_local)).length) + float(
                        (_V(b1.tail_local) - _V(b1.head_local)).length
                    )
            _ik_leg_cycle(
                arm_obj,
                leg,
                forward=forward,
                frame_start=frame_start,
                total=total,
                cycles=cycles,
                phase=phase,
                stride=hip_amp * leg_len * 1.2,
                lift=hip_amp * leg_len * 0.4,
                gain=gain,
                stance=0.65 if four_beat_walk else 0.5,
                ground_paw=len(legs_r) == len(legs_l) == 2,
            )

        if leg_phase_by_leg is not None:
            # Galope: fases EXPLÍCITAS por pata (sem anti-fase de lado).
            for leg in legs_r + legs_l:
                ph = leg_phase_by_leg.get(tuple(leg))
                if ph is not None:
                    _anim_role(leg, phase=ph)
        else:
            n = max(len(legs_r), len(legs_l), 1)
            phases = _gait_phases(n)
            for i, leg in enumerate(legs_r):
                _anim_role(leg, phase=phases[min(i, len(phases) - 1)])
            for i, leg in enumerate(legs_l):
                ph = phases[min(i, len(phases) - 1)] + 0.5  # lado oposto: anti-fase
                _anim_role(leg, phase=ph % 1.0)
    else:
        # Fallback: pata principal (leg_r/leg_l) para rigs sem legs_r/legs_l.
        anim_leg(chains.get("leg_r", []), phase=0.0)
        anim_leg(chains.get("leg_l", []), phase=0.5)
    # Arms swing opposite the same-side leg (contralateral). `side` lowers each
    # arm to its own side: arm_r points +X (adduct about +Y), arm_l points -X.
    anim_arm(chains.get("arm_r", []), phase=0.5, side=1.0)
    anim_arm(chains.get("arm_l", []), phase=0.0, side=-1.0)


def _legacy_secondary_motion(
    arm_obj: Any,
    chains: dict[str, list[str]],
    *,
    frame_start: int,
    total: int,
    cycles: float,
    wing_amp: float,
    tail_amp: float,
) -> None:
    """Sinusoidal flap/sway for non-humanoid chains (wings, tail). Humanoid hero
    rigs have none of these, so this is a no-op for the player."""
    import math

    bpy = _bpy()

    def _sway(bone_names: list[str], axis: int, amp: float, *, phase_step: float, decay: float):
        for ci, bname in enumerate(bone_names):
            pb = arm_obj.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.25, 1.0 - ci * decay) if decay > 0 else 1.0
            phase = ci * phase_step
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                angle = amp * scale * math.sin(t * math.pi * 2 * cycles + phase)
                bpy.context.scene.frame_set(frame)
                euler = list(pb.rotation_euler)
                euler[axis] = angle
                _set_pose_bone_rotation(pb, tuple(euler))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    if "wing_r" in chains:
        _sway(chains["wing_r"], 1, wing_amp, phase_step=0.25, decay=0.15)
    if "wing_l" in chains:
        _sway(chains["wing_l"], 1, -wing_amp, phase_step=0.25, decay=0.15)
    if "tail" in chains:
        _sway(chains["tail"], 2, tail_amp, phase_step=0.4, decay=0.1)
    # Acessórios de cabeça (chapéu/cabelo/orelhas): sway subtil faseado com a
    # respiração. Amplitude muito baixa para não ser perturbadora.
    if "head_accessories" in chains:
        _sway(chains["head_accessories"], 0, 0.05, phase_step=0.3, decay=0.2)
    # Dedos: curl de repouso subtil (semi-fechados), estático no idle.
    for side in ("r", "l"):
        fkey = f"fingers_{side}"
        if fkey in chains:
            _sway(chains[fkey], 0, 0.04, phase_step=0.5, decay=0.1)


def turn_in_place_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 32,
    direction: float = 1.0,
    turn_amp: float = 0.45,
    step_amp: float = 0.06,
    action_name: str = "Animator3D_Turn",
) -> dict[str, list[str]]:
    """Pivot/lean toward `direction` (+1 left / -1 right): mostly torso + head
    twist with a light foot shuffle. Loops back to neutral, so it reads as a
    turn-in-place on its own and as a curve-lean when blended additively over a
    walk. The engine applies the actual heading change."""
    import math

    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "turn",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        direction=direction,
        turn_amp=turn_amp,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "turn",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        direction=direction,
        turn_amp=turn_amp,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm_obj = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    forward = _detect_forward(arm_obj, chains)
    axes = _build_axes_map(
        arm_obj,
        chains,
        forward,
        ("body", "spine", "neck", "leg_r", "leg_l", "legs_r", "legs_l", "arm_r", "arm_l"),
    )
    two_pi = math.pi * 2.0
    d = 1.0 if direction >= 0 else -1.0

    def twist(t: float) -> float:
        # shaped_sin (sin³) faz o twist linger no pico em vez de velocidade constante.
        from ._motion import shaped_sin

        return d * turn_amp * shaped_sin(t)

    for fi in range(total):
        t = fi / max(total - 1, 1)
        frame = frame_start + fi
        bpy.context.scene.frame_set(frame)
        body_yaw = twist(t)

        for bn in chains.get("body", []):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb and ax:
                _key_humanoid_bone(pb, ax, frame, yaw=body_yaw * 0.5)

        for ci, bn in enumerate(chains.get("spine", [])):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb and ax:
                scale = max(0.3, 1.0 - ci * 0.18)
                _key_humanoid_bone(pb, ax, frame, yaw=body_yaw * scale)

        for ci, bn in enumerate(chains.get("neck", [])):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb and ax:
                _key_humanoid_bone(pb, ax, frame, yaw=body_yaw * 0.4)

        # Feet shuffle: the leg on the turn side steps, the other pivots.
        # Multi-leg: iterar todas as patas (legs_r/legs_l) com pequeno offset
        # por pata para o shuffle não ser em sincronia total.
        step = step_amp * math.sin(t * two_pi)
        legs_r = chains.get("legs_r", [])
        legs_l = chains.get("legs_l", [])
        if legs_r or legs_l:
            for leg_idx, names in enumerate(legs_r):
                # Offset subtil por pata para evitar movimento em bloco.
                leg_step = step * (1.0 - leg_idx * 0.1)
                for ci, bn in enumerate(names):
                    pb = arm_obj.pose.bones.get(bn)
                    ax = axes.get(bn)
                    if pb is None or ax is None:
                        continue
                    if ci == 0:
                        _key_humanoid_bone(pb, ax, frame, swing=leg_step * 1.0 * d)
                    elif ci == 1:
                        lift = max(0.0, leg_step * d)
                        _key_humanoid_bone(pb, ax, frame, bend=lift * 0.8)
            for leg_idx, names in enumerate(legs_l):
                leg_step = step * (1.0 - leg_idx * 0.1)
                for ci, bn in enumerate(names):
                    pb = arm_obj.pose.bones.get(bn)
                    ax = axes.get(bn)
                    if pb is None or ax is None:
                        continue
                    if ci == 0:
                        _key_humanoid_bone(pb, ax, frame, swing=leg_step * -1.0 * d)
                    elif ci == 1:
                        lift = max(0.0, leg_step * -1.0 * d)
                        _key_humanoid_bone(pb, ax, frame, bend=lift * 0.8)
        else:
            # Fallback: pata principal (leg_r/leg_l).
            for leg_key, sgn in (("leg_r", 1.0), ("leg_l", -1.0)):
                names = chains.get(leg_key, [])
                for ci, bn in enumerate(names):
                    pb = arm_obj.pose.bones.get(bn)
                    ax = axes.get(bn)
                    if pb is None or ax is None:
                        continue
                    if ci == 0:
                        _key_humanoid_bone(pb, ax, frame, swing=step * sgn * d)
                    elif ci == 1:
                        lift = max(0.0, step * sgn * d)
                        _key_humanoid_bone(pb, ax, frame, bend=lift * 0.8)

        # Arms counter-swing slightly for balance.
        for arm_key, sgn in (("arm_r", -1.0), ("arm_l", 1.0)):
            for ci, bn in enumerate(chains.get(arm_key, [])):
                pb = arm_obj.pose.bones.get(bn)
                ax = axes.get(bn)
                if pb is None or ax is None:
                    continue
                scale = max(0.3, 1.0 - ci * 0.1)
                _key_humanoid_bone(pb, ax, frame, swing=0.12 * scale * math.sin(t * two_pi) * sgn)

    finalize_current_action_to_nla(armature_name)
    return chains


def _quadruped_legs(arm):
    from mathutils import Vector

    # SkinTokens may call a foreleg an arm, or leave it unnamed. Each leg
    # branches from the torso and descends towards a paw through a single chain.
    candidates = []
    for bone in arm.pose.bones:
        if not bone.parent or len(bone.parent.children) < 2:
            continue
        chain = [bone]
        while len(chain[-1].children) == 1:
            chain.append(chain[-1].children[0])
        if len(chain) < 2:
            continue
        head = arm.matrix_world @ bone.bone.head_local
        knee = arm.matrix_world @ chain[1].bone.head_local
        paw = arm.matrix_world @ chain[-1].bone.head_local
        reach = head.z - paw.z
        if head.z > knee.z and reach > 0 and abs(paw.y - head.y) < reach * 1.4:
            candidates.append((head, reach, chain))
    if len(candidates) < 4:
        raise ValueError("Quadruped rig needs four descending leg chains")
    # Separate the shoulder and hip pairs along the body's longitudinal axis,
    # then choose the outermost leg on each side if an extra branch was inferred.
    candidates.sort(key=lambda c: c[0].y)
    split = max(range(2, len(candidates) - 1), key=lambda i: candidates[i][0].y - candidates[i - 1][0].y)
    lateral = Vector((1, 0, 0))
    legs = []
    for front, group in ((True, candidates[:split]), (False, candidates[split:])):
        ordered = sorted(group, key=lambda c: c[0].x)
        for right, (_, _, chain) in ((False, ordered[0]), (True, ordered[-1])):
            axes = [(arm.matrix_world @ b.bone.matrix_local).to_quaternion().inverted() @ lateral for b in chain[:2]]
            legs.append((front, right, chain, axes))

    return legs


def anchor_quadruped_shoulders(armature_name: str) -> None:
    """Keep front limbs on the chest when SkinTokens attaches them to a neck joint."""
    bpy = _bpy()
    arm = bpy.data.objects[armature_name]
    front = [chain[0] for is_front, _, chain, _ in _quadruped_legs(arm) if is_front]
    hub = front[0].parent
    if hub is None or front[1].parent != hub or not hub.parent or not hub.name.lower().startswith("neck"):
        return
    chest, shoulders = hub.parent.name, [p.name for p in front]
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    for name in shoulders:
        shoulder = arm.data.edit_bones[name]
        shoulder.use_connect = False
        shoulder.parent = arm.data.edit_bones[chest]
    bpy.ops.object.mode_set(mode="OBJECT")


def _quadruped_head(arm, legs):
    """Find the branch from the shoulder girdle to the muzzle in canonical world space."""
    front = [chain[0] for is_front, _, chain, _ in legs if is_front]
    ancestors = {b.name for b in front[1].parent_recursive}
    shoulder = next((b for b in front[0].parent_recursive if b.name in ancestors), None)
    if shoulder is None:
        raise ValueError("Quadruped forelegs need a common trunk")
    feet = {b.name for leg in front for b in [leg, *leg.children_recursive]}
    points = {b.name: arm.matrix_world @ b.bone.head_local for b in arm.pose.bones}
    origin = points[shoulder.name]
    # The end of an ear can be higher than the muzzle. Prefer forward reach.
    candidates = [b for b in shoulder.children_recursive if b.name not in feet and points[b.name].y < origin.y]
    if not candidates:
        raise ValueError("Quadruped rig needs a head branch ahead of its shoulders")
    muzzle = min(candidates, key=lambda b: points[b.name].y + 0.25 * abs(points[b.name].x - origin.x))
    path = []
    bone = muzzle
    while bone != shoulder:
        path.append(bone)
        bone = bone.parent
    return list(reversed(path))


def _quadruped_secondary(arm, legs, head_path, motion):
    """Optional ear pair or tail chain. Use attachments, never SkinTokens IDs."""
    if motion not in {"listen", "stalk"}:
        return []
    world = arm.matrix_world

    def point(b):
        return world @ b.bone.head_local

    # Ears rise separately from the skull. A spare nub on that same joint
    # should not take the place of an ear which actually reaches upwards.
    if motion == "listen":
        for skull in reversed(head_path):
            branches = []
            for child in skull.children:
                tip = max([child, *child.children_recursive], key=lambda b: (world @ b.bone.tail_local).z)
                end = world @ tip.bone.tail_local
                rise = end.z - point(child).z
                if rise > 0:
                    branches.append((end.x - point(skull).x, rise, child))
            ears = []
            for side in (-1, 1):
                group = [b for x, rise, b in sorted(branches, key=lambda item: -item[1]) if x * side > 0]
                if group:
                    ears.append((group[0], side))
            if len(ears) == 2:
                return ears
        return []
    hips = [point(chain[0]).y for front, _, chain, _ in legs if not front]
    shoulders = [point(chain[0]).y for front, _, chain, _ in legs if front]
    hip = sum(hips) / len(hips)
    span = hip - sum(shoulders) / len(shoulders)
    leg_names = {b.name for _, _, chain, _ in legs for b in chain}
    tips = [b for b in arm.pose.bones if not b.children and b.name not in leg_names and point(b).y > hip + span * 0.45]
    if not tips:
        return []
    tip = max(tips, key=lambda b: point(b).y)
    tail = [b for b in [tip, *tip.parent_recursive] if point(b).y > hip]
    return [(b, i / max(1, len(tail) - 1)) for i, b in enumerate(reversed(tail))]


def _plant_grazing_forelegs(arm, legs, frame):
    """Tip the trunk over the hips, then solve shoulder/elbow to each planted hoof."""
    from math import sqrt

    from mathutils import Quaternion, Vector

    world = arm.matrix_world
    update = _bpy().context.view_layer.update
    front = [chain for is_front, _, chain, _ in legs if is_front]
    hind = [chain for is_front, _, chain, _ in legs if not is_front]
    hips = {p.name for chain in hind for p in chain[0].parent_recursive}
    ancestors = {p.name for p in front[1][0].parent_recursive}
    trunk = [p for p in front[0][0].parent_recursive if p.name in ancestors and p.name not in hips]
    if not trunk or min(map(len, front)) < 3:
        return  # A rigid torso or a one-link foreleg can only graze from the neck.
    spine = trunk[-1]
    rest = (world @ spine.bone.matrix_local).to_quaternion()
    spine.rotation_mode = "QUATERNION"
    spine.rotation_quaternion = Quaternion(rest.inverted() @ Vector((1, 0, 0)), 0.37)
    spine.keyframe_insert(data_path="rotation_quaternion", frame=frame)
    update()

    def aim(joint, source, target):
        basis = (world @ joint.matrix).to_quaternion()
        turn = source.rotation_difference(target)
        joint.rotation_mode = "QUATERNION"
        joint.rotation_quaternion = joint.rotation_quaternion @ basis.inverted() @ turn @ basis
        joint.keyframe_insert(data_path="rotation_quaternion", frame=frame)
        update()

    for chain in front:
        # Some rigs include a lateral clavicle before the weight-bearing limb.
        start = (
            1
            if len(chain) >= 4
            and abs((world @ chain[1].head - world @ chain[0].head).x)
            > abs((world @ chain[1].head - world @ chain[0].head).z)
            else 0
        )
        upper, elbow, hoof = chain[start], chain[start + 1], chain[-1]
        a, b, c = (world @ j.head for j in (upper, elbow, hoof))
        target = world @ hoof.bone.head_local
        direction = target - a
        distance = direction.length
        if distance < 1e-5:
            continue
        direction.normalize()
        first, second = (b - a).length, (c - b).length
        projected = (first**2 - second**2 + distance**2) / (2 * distance)
        pole = Vector((0, 1, 0))  # Foreleg elbows fold toward the hindquarters.
        pole -= direction * pole.dot(direction)
        desired = a + direction * projected + pole.normalized() * sqrt(max(0.0, first**2 - projected**2))
        aim(upper, b - a, desired - a)
        b, c = world @ elbow.head, world @ hoof.head
        aim(elbow, c - b, target - b)
        hoof.rotation_mode = "QUATERNION"
        current = (world @ hoof.matrix).to_quaternion()
        hoof.rotation_quaternion = (
            hoof.rotation_quaternion @ current.inverted() @ (world @ hoof.bone.matrix_local).to_quaternion()
        )
        hoof.keyframe_insert(data_path="rotation_quaternion", frame=frame)
        update()


def quadruped_keyframes(
    armature_name: str,
    *,
    frame_start: int,
    frame_end: int,
    motion: str,
    action_name: str,
) -> None:
    """Swing the four weight-bearing limbs of a side-profile rig in canonical glTF +Z."""
    import math

    from mathutils import Quaternion, Vector

    bpy = _bpy()
    arm = bpy.data.objects[armature_name]
    legs = _quadruped_legs(arm)
    head = _quadruped_head(arm, legs) if motion in {"graze", "watch", "listen", "stalk"} else []
    secondary = _quadruped_secondary(arm, legs, head, motion)
    up = Vector((0, 0, 1))
    secondary_axes = [(arm.matrix_world @ b.bone.matrix_local).to_quaternion().inverted() @ up for b, _ in secondary]
    # Use the proximal neck and a distal head joint. Express rotations in
    # each rest basis so left-facing and right-facing source rigs share poses.
    head = [head[0], head[len(head) // 2]] if len(head) > 1 else head
    head_axes = [(arm.matrix_world @ b.bone.matrix_local).to_quaternion().inverted() for b in head]

    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    with isolated_clip_pose(armature_name):
        if motion == "graze":
            _plant_grazing_forelegs(arm, legs, frame_start)
        for frame in range(frame_start, frame_end + 1):
            t = (frame - frame_start) / (frame_end - frame_start)
            wave = math.tau * t
            if head:
                if motion == "graze":
                    pitch, yaw = 1.68 + 0.09 * math.cos(wave * 2), 0.14 * math.sin(wave)
                elif motion == "stalk":
                    pitch, yaw = 0.18 + 0.025 * math.cos(wave * 2), 0.045 * math.sin(wave)
                else:
                    lift = -0.26 if motion == "watch" else -0.14
                    pitch, yaw = lift + 0.045 * math.cos(wave * 2), 0.34 * math.sin(wave) ** 3
                for bone, basis in zip(head, head_axes, strict=True):
                    bone.rotation_mode = "QUATERNION"
                    bone.rotation_quaternion = Quaternion(basis @ Vector((0, 0, 1)), yaw / len(head)) @ Quaternion(
                        basis @ Vector((1, 0, 0)), pitch / len(head)
                    )
                    bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
            for (bone, offset), axis in zip(secondary, secondary_axes, strict=True):
                if motion == "listen":
                    # Separate the two listening beats by a third of the cycle.
                    peak = (0.5 + 0.5 * math.cos(wave - (2.1 if offset < 0 else 0.0))) ** 4
                    angle = offset * (0.07 + 0.44 * peak)
                else:
                    angle = (0.04 + 0.04 * offset) * math.sin(wave - 1.6 * offset)
                bone.rotation_mode = "QUATERNION"
                bone.rotation_quaternion = Quaternion(axis, angle)
                bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
            if motion in {"graze", "watch", "listen"}:
                continue
            for front, right, chain, axes in legs:
                if motion == "stalk":
                    phase = math.tau * (t + (0.0 if front == right else 0.5) + 0.13 * front)
                    swing = 0.24 * math.sin(phase)
                    bend = 0.14 + 0.20 * max(0.0, math.cos(phase))
                elif motion == "jump":
                    tuck = math.sin(math.pi * t) ** 2
                    swing, bend = (0.34 if front else -0.57) * tuck, (0.25 if front else 0.72) * tuck
                else:
                    offset = (
                        (0.0 if front == right else 0.5) if motion == "walk" else (0.0 if front else 0.5) + 0.1 * right
                    )
                    phase = math.tau * (2 * t + offset)
                    swing = (0.34 if motion == "walk" else 0.55) * math.sin(phase)
                    bend = (0.26 if motion == "walk" else 0.47) * max(0.0, math.cos(phase))
                for bone, axis, angle in zip(chain[:2], axes, (swing, bend), strict=True):
                    bone.rotation_mode = "QUATERNION"
                    bone.rotation_quaternion = Quaternion(axis, angle)
                    bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
    finalize_current_action_to_nla(armature_name)


def bird_keyframes(
    armature_name: str,
    *,
    frame_start: int,
    frame_end: int,
    motion: str,
    action_name: str,
    four_wings: bool = False,
) -> None:
    """Bake independent shoulder and mid-wing movement on each weight-bearing wing."""
    from mathutils import Quaternion, Vector

    from .wings import prepare_wings, stroke

    bpy = _bpy()
    arm = bpy.data.objects[armature_name]
    wings = prepare_wings(arm, four_wings=four_wings)
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    scene = bpy.context.scene
    scene.frame_start, scene.frame_end = frame_start, frame_end
    with isolated_clip_pose(armature_name):
        for frame in range(frame_start, frame_end + 1):
            t = (frame - frame_start) / (frame_end - frame_start)
            for wing in wings:
                lift, sweep, bend, tip_sweep = stroke(t, motion, insect=four_wings, hind=wing.hind, side=wing.side)
                for name, pitch, yaw in ((wing.shoulder, lift, sweep), (wing.middle, bend, tip_sweep)):
                    bone = arm.pose.bones[name]
                    rest = bone.bone.matrix_local.to_quaternion()
                    fold = Quaternion(Vector((0, 0, 1)), wing.side * yaw)
                    flap = Quaternion(Vector((0, 1, 0)), -wing.side * pitch)
                    bone.rotation_mode = "QUATERNION"
                    bone.rotation_quaternion = rest.inverted() @ fold @ flap @ rest
                    bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
    finalize_current_action_to_nla(armature_name)


def swim_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 25,
    amplitude: float = 0.55,
    action_name: str = "Animator3D_Swim",
) -> None:
    """Bake one lateral body wave on a fish facing canonical glTF +Z (Blender -Y)."""
    import math

    from mathutils import Quaternion, Vector

    bpy = _bpy()
    arm = bpy.data.objects[armature_name]
    # The wave travels along the body regardless of bone names or hierarchy.
    # Subtract the parent's rest-space yaw to avoid multiplying the amplitude
    # on a long chain. Neighbouring fin rays follow the same local body segment.
    bones = list(arm.pose.bones)
    midpoints = {b.name: arm.matrix_world @ ((b.bone.head_local + b.bone.tail_local) * 0.5) for b in bones}
    if len(bones) < 2:
        raise ValueError("Swimming needs at least two bones along the body")
    nose = min(p.y for p in midpoints.values())
    length = max(p.y for p in midpoints.values()) - nose
    if length < 1e-6:
        raise ValueError("Swimming needs a longitudinal skeleton facing glTF +Z")
    positions = {name: (p.y - nose) / length for name, p in midpoints.items()}
    up = Vector((0, 0, 1))
    axes = {b.name: (arm.matrix_world @ b.bone.matrix_local).to_quaternion().inverted() @ up for b in bones}
    # Short paired branches just behind the head are pectorals. Require a
    # sibling on the opposite side so midline and caudal rays stay on the wave.
    fins = {}
    for parent in bones:
        pair = {}
        for child in parent.children:
            if child.children or positions[child.name] > 0.45:
                continue
            lateral = (arm.matrix_world @ child.bone.head_local).x - midpoints[parent.name].x
            if abs(lateral) > 0.025 * length:
                side = 1 if lateral > 0 else -1
                if side not in pair or abs(lateral) > pair[side][0]:
                    pair[side] = (abs(lateral), child)
        if len(pair) == 2:
            for side, (_, fin) in pair.items():
                basis = (arm.matrix_world @ fin.bone.matrix_local).to_quaternion().inverted()
                fins[fin.name] = side, basis @ Vector((0, 1, 0))
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    scene = bpy.context.scene
    scene.frame_start, scene.frame_end = frame_start, frame_end
    with isolated_clip_pose(armature_name):
        for frame in range(frame_start, frame_end + 1):
            phase = math.tau * (frame - frame_start) / (frame_end - frame_start)
            yaw = {name: amplitude * t**1.6 * math.sin(phase - 3.0 * t) for name, t in positions.items()}
            for bone in bones:
                relative = yaw[bone.name] - (yaw[bone.parent.name] if bone.parent else 0.0)
                bone.rotation_mode = "QUATERNION"
                bone.rotation_quaternion = Quaternion(axes[bone.name], relative)
                if bone.name in fins:
                    side, roll_axis = fins[bone.name]
                    # Wider sculling while holding station; fins tuck during fast swimming.
                    spread = 0.08 + (0.18 if amplitude < 0.3 else 0.06) * math.sin(phase + side * 0.45)
                    bone.rotation_quaternion = bone.rotation_quaternion @ Quaternion(roll_axis, side * spread)
                bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
    finalize_current_action_to_nla(armature_name)


def breathe_idle_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 120,
    breath_amp: float = 0.04,
    wing_amp: float = 0.18,
    tail_amp: float = 0.12,
    neck_amp: float = 0.08,
    cycles: float = 2.0,
    action_name: str = "Animator3D_BreatheIdle",
) -> dict[str, list[str]]:
    """Animacao idle multi-osso: respiracao, asas, cauda, pescoco.

    Amplitudes moderadas; decaimento por profundidade para evitar cascata.
    """
    import math

    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "idle",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        cycles=cycles,
        breath_amp=breath_amp,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "idle",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        cycles=cycles,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _anim_chain(
        bone_names: list[str],
        axis: int,
        amp: float,
        freq: float,
        phase_step: float = 0.4,
        secondary_axis: int | None = None,
        secondary_amp: float = 0.0,
        max_bones: int | None = None,
        decay: float = 0.0,
    ):
        from ._motion import fbm, shaped_sin

        names = bone_names[:max_bones] if max_bones else bone_names
        for ci, bname in enumerate(names):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.2, 1.0 - ci * decay) if decay > 0 else 1.0
            phase = ci * phase_step
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                # shaped_sin (sin³) segura no pico — respiração não-metronómica.
                angle = amp * scale * shaped_sin(t + phase / (math.pi * 2), freq=freq)
                # Micro-noise orgânico (±0.5% do amp) para cada bone variar.
                angle += amp * scale * 0.005 * fbm(t * freq, seed=ci)
                bpy.context.scene.frame_set(frame)
                euler = list(pb.rotation_euler)
                euler[axis] = angle
                if secondary_axis is not None:
                    euler[secondary_axis] = secondary_amp * scale * shaped_sin(
                        t + phase / (math.pi * 2), freq=freq * 0.5
                    ) + secondary_amp * scale * 0.003 * fbm(t * freq, seed=ci + 50)
                _set_pose_bone_rotation(pb, tuple(euler))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    if "body" in chains:
        _anim_chain(chains["body"], axis=0, amp=breath_amp, freq=cycles)

    if "spine" in chains:
        _anim_chain(
            chains["spine"],
            axis=0,
            amp=breath_amp * 0.7,
            freq=cycles,
            phase_step=0.2,
            secondary_axis=2,
            secondary_amp=breath_amp * 0.3,
        )

    if "tail" in chains:
        _anim_chain(
            chains["tail"],
            axis=2,
            amp=tail_amp,
            freq=cycles,
            phase_step=0.5,
            secondary_axis=0,
            secondary_amp=tail_amp * 0.2,
            decay=0.1,
        )

    if "neck" in chains:
        _anim_chain(
            chains["neck"],
            axis=0,
            amp=neck_amp,
            freq=cycles * 0.8,
            phase_step=0.25,
            secondary_axis=2,
            secondary_amp=neck_amp * 0.3,
            decay=0.15,
        )

    if "arm_r" in chains:
        _anim_chain(chains["arm_r"], axis=0, amp=breath_amp * 0.5, freq=cycles, phase_step=0.2, decay=0.15)
    if "arm_l" in chains:
        _anim_chain(chains["arm_l"], axis=0, amp=breath_amp * 0.5, freq=cycles, phase_step=0.2, decay=0.15)

    if "wing_r" in chains:
        _anim_chain(
            chains["wing_r"],
            axis=1,
            amp=wing_amp,
            freq=cycles,
            phase_step=0.3,
            decay=0.2,
        )
    if "wing_l" in chains:
        _anim_chain(
            chains["wing_l"],
            axis=1,
            amp=-wing_amp,
            freq=cycles,
            phase_step=0.3,
            decay=0.2,
        )

    # Dedos das asas: movimento muito subtil
    for fk in ("wing_r_fingers", "wing_l_fingers"):
        if fk in chains:
            sign = 1.0 if "r" in fk else -1.0
            _anim_chain(
                chains[fk],
                axis=1,
                amp=sign * wing_amp * 0.08,
                freq=cycles * 1.5,
                phase_step=0.15,
                decay=0.3,
                max_bones=6,
            )

    # Idle v2 (pousado): shift de peso nas ancas + look-around da cabeça +
    # micro-pressão nas patas — as patas deixam de estar 100% congeladas.
    forward = _detect_forward(arm, chains)
    axes_idle = _build_axes_map(arm, chains, forward, ("body", "neck", "legs_r", "legs_l", "leg_r", "leg_l"))

    def _idle_weight_shift() -> None:
        from ._motion import shaped_cos as _s_cos

        # Corpo balança lentamente para um lado e volta (1 vez por clip);
        # ancas contrabalançam; patas fazem micro-pressão no chão.
        body_names = chains.get("body", [])
        body_pb = arm.pose.bones.get(body_names[0]) if body_names else None
        bax = axes_idle.get(body_names[0]) if body_names else None
        leg_sets = [("r", leg) for leg in chains.get("legs_r", [])] + [("l", leg) for leg in chains.get("legs_l", [])]
        if not leg_sets and (chains.get("leg_r") or chains.get("leg_l")):
            leg_sets = [("r", chains["leg_r"]), ("l", chains["leg_l"])]
        for fi in range(total):
            t = fi / max(total - 1, 1)
            frame = frame_start + fi
            bpy.context.scene.frame_set(frame)
            sway = 0.055 * _s_cos(t * math.pi)  # ±3° lento
            if body_pb is not None and bax is not None:
                mi, ms = bax["medio"]  # eixo local ~ world X (lateral)
                loc = list(body_pb.location)
                loc[mi] = ms * sway * 0.35
                body_pb.location = tuple(loc)
                body_pb.keyframe_insert(data_path="location", frame=frame)
            for side_key, leg in leg_sets:
                sign = 1.0 if side_key == "r" else -1.0
                for ci, bn in enumerate(leg[:2]):
                    pb = arm.pose.bones.get(bn)
                    ax = axes_idle.get(bn)
                    if pb is None or ax is None:
                        continue
                    # Anca contrabalança, joelho absorve (micro).
                    if ci == 0:
                        _key_humanoid_bone(pb, ax, frame, medio=sign * sway * 1.6)
                    else:
                        _key_humanoid_bone(pb, ax, frame, bend=-sign * sway * 0.5)

    def _idle_look_around() -> None:
        from ._motion import fbm as _fbm

        # Cabeça/pescoço exploram o ambiente com noise lento (não metronómico).
        for ci, bn in enumerate(chains.get("neck", [])):
            pb = arm.pose.bones.get(bn)
            ax = axes_idle.get(bn)
            if pb is None or ax is None:
                continue
            s = max(0.3, 1.0 - ci * 0.2)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                yaw = (0.14 * _fbm(t * 3.0, seed=ci + 21) - 0.07) * s
                swing = 0.05 * _fbm(t * 2.0, seed=ci + 22) * s
                _key_humanoid_bone(pb, ax, frame, swing=swing, yaw=yaw)

    _idle_weight_shift()
    _idle_look_around()

    finalize_current_action_to_nla(armature_name)
    return chains


def _smoothstep01(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


def _attack_strike_profile(t: float) -> float:
    """Um golpe: recuar ligeiro -> investida -> pico -> overshoot -> settle.

    t em [0,1]. Desde a revisão orgânica, inclui overshoot (~15% past strike)
    e settle oscilatório amortecido (follow-through natural em vez de snap).
    """
    import math

    if t < 0.15:  # anticipo: recuar ligeiro
        return -0.1 * _smoothstep01(t / 0.15)
    if t < 0.42:  # investida até ao strike
        w = (t - 0.15) / 0.27
        return -0.1 + _smoothstep01(w) * 1.1
    if t < 0.58:  # strike (pico)
        return 1.0
    if t < 0.68:  # overshoot: passa ~15% além do strike, depois recua
        w = (t - 0.58) / 0.10
        return 1.0 + 0.15 * math.sin(w * math.pi)
    # settle: oscilação amortecida (follow-through) em vez de snap linear.
    w = (t - 0.68) / 0.32
    decay = math.exp(-w * 3.0)
    return 1.0 * decay * math.cos(w * math.pi * 1.5)


def attack_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 72,
    strikes: int = 1,
    body_amp: float = 0.22,
    spine_amp: float = 0.38,
    neck_amp: float = 0.55,
    wing_amp: float = 0.62,
    tail_amp: float = 0.42,
    finger_amp: float = 0.28,
    arm_amp: float = 1.45,
    action_name: str = "Animator3D_Attack",
) -> dict[str, list[str]]:
    """Animacao de ataque. Humanoides: golpe de braco (investida do tronco +
    balanco do braco direito, braco esquerdo a contrabalancar). Criaturas:
    mordida/investida com pescoco, asas e cauda.

    Patas sem keyframes. `strikes` repetem o perfil no intervalo de frames.
    """
    import math

    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "attack",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        strikes=strikes,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "attack",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    strikes = max(1, int(strikes))
    forward = _detect_forward(arm, chains)
    axes = _build_axes_map(
        arm,
        chains,
        forward,
        ("arm_r", "arm_l", "body", "legs_r", "legs_l", "leg_r", "leg_l"),
    )

    def _strike_swing(chain_key: str, amp: float, sign: float, decay: float) -> None:
        """Forward arm swing through the strike profile on rig-resolved axes."""
        for ci, bname in enumerate(chains.get(chain_key, [])):
            pb = arm.pose.bones.get(bname)
            ax = axes.get(bname)
            if pb is None or ax is None:
                continue
            scale = max(0.25, 1.0 - ci * decay) if decay > 0 else 1.0
            for fi in range(total):
                # Stagger: cada bone segue o perfil com atraso de 2·ci frames
                # (whip down-chain — shoulder→forearm→hand). O código antigo
                # gravava o valor de `fi` no frame `fi-ci*2`, i.e. os ossos
                # distais corriam À FRENTE do ombro (inverso do
                # follow-through), e os últimos ci*2 samples nunca eram
                # gravados (pop no fim do clip).
                td = max(0.0, min(1.0, _strike_t(max(0, fi - ci * 2))))
                prof = _attack_strike_profile(td)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                _key_humanoid_bone(pb, ax, frame, swing=sign * amp * scale * prof)

    def _strike_t(fi: int) -> float:
        u = fi / max(total - 1, 1)
        return (u * strikes) % 1.0

    def _key_bone_rot(
        bone_name: str,
        frame: int,
        euler: tuple[float, float, float],
    ) -> None:
        pb = arm.pose.bones.get(bone_name)
        if pb is None:
            return
        bpy.context.scene.frame_set(frame)
        _set_pose_bone_rotation(pb, euler)
        pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    def _anim_chain_strike(
        bone_names: list[str],
        axis: int,
        amp: float,
        *,
        sign: float = 1.0,
        decay: float = 0.12,
        phase_delay: float = 0.0,
        secondary_axis: int | None = None,
        secondary_scale: float = 0.0,
        max_bones: int | None = None,
    ):
        names = bone_names[:max_bones] if max_bones else bone_names
        for ci, bname in enumerate(names):
            pb0 = arm.pose.bones.get(bname)
            if pb0 is None:
                continue
            bpy.context.scene.frame_set(frame_start)
            base = list(pb0.rotation_euler)
            scale = max(0.25, 1.0 - ci * decay) if decay > 0 else 1.0
            for fi in range(total):
                t_raw = _strike_t(fi)
                td = max(0.0, min(1.0, t_raw - phase_delay))
                prof = _attack_strike_profile(td)
                frame = frame_start + fi
                euler = list(base)
                euler[axis] = base[axis] + sign * amp * scale * prof
                if secondary_axis is not None and secondary_scale != 0.0:
                    euler[secondary_axis] = base[secondary_axis] + secondary_scale * scale * prof * math.sin(
                        max(prof, 0.0) * math.pi
                    )
                _key_bone_rot(bname, frame, tuple(euler))

    if "body" in chains:
        _anim_chain_strike(chains["body"], axis=0, amp=body_amp, decay=0.0)

    if "spine" in chains:
        _anim_chain_strike(
            chains["spine"],
            axis=0,
            amp=spine_amp,
            decay=0.08,
            secondary_axis=2,
            secondary_scale=spine_amp * 0.15,
            phase_delay=0.04,  # energia viaja de baixo para cima (overlapping action)
        )

    if "neck" in chains:
        _anim_chain_strike(
            chains["neck"],
            axis=0,
            amp=neck_amp,
            decay=0.1,
            secondary_axis=2,
            secondary_scale=neck_amp * 0.2,
            phase_delay=0.08,  # pescoço segue a spine (whip up-chain)
        )

    if "tail" in chains:
        _anim_chain_strike(
            chains["tail"],
            axis=2,
            amp=-tail_amp,
            decay=0.08,
            phase_delay=0.06,
        )

    # Humanoid melee: the lead arm whips forward through the strike (rig-resolved
    # swing axis), the other arm gives a milder counter for balance. Decay along
    # the chain so the shoulder leads and the hand follows through. (No-op on
    # rigs without arms, e.g. dragons.)
    if "arm_r" in chains:
        _strike_swing("arm_r", amp=arm_amp, sign=1.0, decay=0.05)
    if "arm_l" in chains:
        _strike_swing("arm_l", amp=arm_amp * 0.35, sign=0.5, decay=0.1)

    if "wing_r" in chains:
        _anim_chain_strike(chains["wing_r"], axis=1, amp=wing_amp, decay=0.15)
    if "wing_l" in chains:
        _anim_chain_strike(chains["wing_l"], axis=1, amp=-wing_amp, decay=0.15)

    for fk in ("wing_r_fingers", "wing_l_fingers"):
        if fk in chains:
            sgn = 1.0 if "r" in fk else -1.0
            _anim_chain_strike(
                chains[fk],
                axis=1,
                amp=sgn * finger_amp,
                decay=0.2,
                max_bones=8,
            )

    # Investida com patas (v2): traseiras enrolam no anticipation e ESTENDEM no
    # strike (impulso), dianteiras travam/amortecem — o corpo avança no eixo
    # forward no pico (lunge) e regressa no settle. Sem isto o ataque de
    # criatura era só cabeça/espinha com as patas pregadas ao chão.
    front, hind = _split_front_hind_legs(arm, chains, forward)

    def _leg_strike(leg: list[str], role: str) -> None:
        coil = 0.5 if role == "hind" else 0.28  # enrolar no anticipation
        push = -0.65 if role == "hind" else -0.22  # extensão no strike
        for ci, bn in enumerate(leg):
            pb = arm.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb is None or ax is None:
                continue
            s = max(0.4, 1.0 - ci * 0.15)
            for fi in range(total):
                td = max(0.0, min(1.0, _strike_t(fi)))
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                if td < 0.15:
                    w = _smoothstep01(td / 0.15)
                    bend = coil * w
                elif td < 0.42:
                    w = _smoothstep01((td - 0.15) / 0.27)
                    bend = coil + (push - coil) * w
                elif td < 0.58:
                    bend = push
                else:
                    w = _smoothstep01((td - 0.58) / 0.42)
                    bend = push * (1.0 - w)
                _key_humanoid_bone(pb, ax, frame, bend=bend * s)

    for leg in hind["r"] + hind["l"]:
        _leg_strike(leg, "hind")
    for leg in front["r"] + front["l"]:
        _leg_strike(leg, "front")

    # Lunge do corpo: avanço ao longo do eixo forward no pico do perfil (a
    # location regressa a ~0 no settle — o perfil termina em 0).
    body_names = chains.get("body", [])
    if body_names:
        bpb = arm.pose.bones.get(body_names[0])
        bax = axes.get(body_names[0])
        if bpb is not None and bax is not None:
            li, ls = bax["lift"]  # eixo local alinhado com world forward
            for fi in range(total):
                td = max(0.0, min(1.0, _strike_t(fi)))
                prof = _attack_strike_profile(td)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                loc = [0.0, 0.0, 0.0]
                loc[li] = ls * 0.15 * max(prof, 0.0)
                bpb.location = (loc[0], loc[1], loc[2])
                bpb.keyframe_insert(data_path="location", frame=frame)

    finalize_current_action_to_nla(armature_name)
    return chains


def death_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 48,
    side: float = 1.0,
    drop: float = 0.35,
    action_name: str = "Animator3D_Death",
) -> dict[str, list[str]]:
    """Morte de criatura: stagger -> colapso de lado -> settle. TERMINAL (não cíclica).

    Fases: (0-0.20) stagger — cabeça cai, traseiras cedem primeiro; (0.20-0.60)
    colapso — pelve desce ``drop`` no eixo up, corpo roda para ``side``, patas
    dobram progressivamente (traseiras antes das dianteiras); (0.60-0.80)
    bounce amortecido; (0.80-1.00) repouso com micro-respiração em decaimento.
    A última frame iguala a anterior — o runtime segura a pose final
    (Vael: play_death_animation terminal; outros consumidores: loop=false).

    Substitui o alias histórico (Death = chop_keyframes — um GOLPE como morte).
    """
    import math

    from . import arthropod, humanoid
    from ._motion import fbm

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "death",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "death",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        side=side,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm_obj = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    forward = _detect_forward(arm_obj, chains)
    axes = _build_axes_map(
        arm_obj,
        chains,
        forward,
        ("body", "spine", "neck", "tail", "leg_r", "leg_l", "legs_r", "legs_l"),
    )
    front, hind = _split_front_hind_legs(arm_obj, chains, forward)

    side = 1.0 if side >= 0 else -1.0

    def _env(t: float, start: float, dur: float) -> float:
        """Rampa smoothstep de 0→1 entre start e start+dur."""
        if t <= start:
            return 0.0
        return _smoothstep01(min((t - start) / max(dur, 1e-6), 1.0))

    def _bouncy(t: float, start: float) -> float:
        """Envolvente do colapso com bounce amortecido no fim (settle)."""
        if t <= start:
            return 0.0
        w = (t - start) / max(1.0 - start, 1e-6)
        base = _smoothstep01(min(w / 0.55, 1.0))
        if w <= 0.55:
            return base
        bounce = 0.08 * math.exp(-(w - 0.55) * 6.0) * math.cos((w - 0.55) * math.pi * 3.0)
        return base + bounce

    # Envolventes por sistema (delays: energia desce do tronco para as patas).
    env_body = lambda t: _bouncy(t, 0.10)  # noqa: E731
    env_roll = lambda t: _env(t, 0.25, 0.35)  # noqa: E731
    env_hind = lambda t: _bouncy(t, 0.12)  # noqa: E731
    env_front = lambda t: _bouncy(t, 0.28)  # noqa: E731

    def _chain_keys(chain_key: str, fn) -> None:
        for ci, bname in enumerate(chains.get(chain_key, [])):
            pb = arm_obj.pose.bones.get(bname)
            ax = axes.get(bname)
            if pb is None or ax is None:
                continue
            s = max(0.35, 1.0 - ci * 0.18)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                swing, medio, yaw, bend = fn(t, ci, s)
                _key_humanoid_bone(pb, ax, frame, swing=swing, medio=medio, yaw=yaw, bend=bend)

    # Tronco: desaba para a frente + rola para o lado; micro-respiração final.
    def _body_pose(t: float, ci: int, s: float):  # noqa: ANN001, ANN202
        e = env_body(t) * s
        droop = 0.30 * e  # pitch para a frente (desabar)
        roll = side * 0.55 * env_roll(t) * s
        decay_tail = max(0.0, 1.0 - max(0.0, t - 0.8) / 0.2)
        breath = 0.012 * math.sin(t * math.pi * 6.0) * decay_tail
        return droop + breath, roll, 0.0, 0.0

    def _spine_pose(t: float, ci: int, s: float):  # noqa: ANN001, ANN202
        e = env_body(t) * s
        return 0.22 * e, side * 0.35 * env_roll(t) * s, 0.0, 0.0

    def _neck_pose(t: float, ci: int, s: float):  # noqa: ANN001, ANN202
        e = env_body(t) * s
        wobble = 0.06 * fbm(t * 5.0, seed=7) * max(0.0, 1.0 - t / 0.7)
        return 0.42 * e + wobble, side * 0.20 * env_roll(t) * s, 0.0, 0.0

    def _tail_pose(t: float, ci: int, s: float):  # noqa: ANN001, ANN202
        e = env_body(t) * s
        decay_tail = max(0.0, 1.0 - max(0.0, t - 0.55) / 0.45)
        limp = 0.18 * fbm(t * 4.0, seed=ci + 3) * decay_tail
        return 0.25 * e + limp, 0.0, side * 0.1 * e, 0.0

    _chain_keys("body", _body_pose)
    _chain_keys("spine", _spine_pose)
    _chain_keys("neck", _neck_pose)
    _chain_keys("tail", _tail_pose)

    # Patas: dobram progressivamente (traseiras cedem primeiro) + encolhem
    # para debaixo do corpo (swing para dentro).
    def _leg_keys(leg: list[str], env) -> None:
        for ci, bn in enumerate(leg):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb is None or ax is None:
                continue
            s = max(0.4, 1.0 - ci * 0.12)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                e = env(t) * s
                _key_humanoid_bone(pb, ax, frame, swing=-0.22 * e, bend=1.15 * e)

    for leg in hind["r"] + hind["l"]:
        _leg_keys(leg, env_hind)
    for leg in front["r"] + front["l"]:
        _leg_keys(leg, env_front)
    if not (chains.get("legs_r") or chains.get("legs_l")):
        _leg_keys(chains.get("leg_r", []), env_hind)
        _leg_keys(chains.get("leg_l", []), env_front)

    # Pelve desce no eixo up (colapso) e fica em baixo — a pose terminal é o
    # corpo deitado no chão.
    body_names = chains.get("body", [])
    if body_names:
        bpb = arm_obj.pose.bones.get(body_names[0])
        bax = axes.get(body_names[0])
        if bpb is not None and bax is not None:
            ui, us = bax["yaw"]  # eixo local alinhado com world up
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                loc = [0.0, 0.0, 0.0]
                loc[ui] = us * (-drop * env_body(t))
                bpb.location = (loc[0], loc[1], loc[2])
                bpb.keyframe_insert(data_path="location", frame=frame)

    finalize_current_action_to_nla(armature_name)
    return chains


def hit_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 16,
    intensity: float = 1.0,
    action_name: str = "Animator3D_Hit",
) -> dict[str, list[str]]:
    """Flinch de dano: recoil rápido no impacto (~t0.25) + recuperação com
    overshoot amortecido. One-shot, não cíclica.

    Substitui o alias histórico (Hit = mine_keyframes — um GOLPE como dano).
    """
    import math

    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "hit",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        intensity=intensity,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "hit",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        intensity=intensity,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm_obj = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    forward = _detect_forward(arm_obj, chains)
    axes = _build_axes_map(
        arm_obj,
        chains,
        forward,
        ("body", "spine", "neck", "tail", "leg_r", "leg_l", "legs_r", "legs_l"),
    )

    def _recoil(t: float) -> float:
        """Impacto em ~0.25, recuperação com overshoot amortecido."""
        if t < 0.25:
            return _smoothstep01(t / 0.25)
        w = (t - 0.25) / 0.75
        return math.exp(-w * 3.2) * math.cos(w * math.pi * 1.6)

    def _key_all(chain_key: str, swing: float, medio: float = 0.0, bend: float = 0.0, decay: float = 0.15) -> None:
        for ci, bname in enumerate(chains.get(chain_key, [])):
            pb = arm_obj.pose.bones.get(bname)
            ax = axes.get(bname)
            if pb is None or ax is None:
                continue
            s = max(0.35, 1.0 - ci * decay) * intensity
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                r = _recoil(t)
                _key_humanoid_bone(pb, ax, frame, swing=swing * s * r, medio=medio * s * r, bend=bend * s * r)

    _key_all("body", -0.20)  # tronco recua para cima
    _key_all("spine", -0.14)
    _key_all("neck", -0.30, medio=0.10)  # cabeça parte para trás
    _key_all("tail", 0.22, decay=0.1)  # cauda chicoteia para a frente

    # Pernas cedem um pouco no impacto (crouch reflexo) e recuperam.
    legs_r = chains.get("legs_r", []) or ([chains["leg_r"]] if chains.get("leg_r") else [])
    legs_l = chains.get("legs_l", []) or ([chains["leg_l"]] if chains.get("leg_l") else [])
    for leg in legs_r + legs_l:
        for ci, bn in enumerate(leg):
            pb = arm_obj.pose.bones.get(bn)
            ax = axes.get(bn)
            if pb is None or ax is None or ci > 1:
                continue
            s = max(0.4, 1.0 - ci * 0.3) * intensity
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                bpy.context.scene.frame_set(frame)
                _key_humanoid_bone(pb, ax, frame, bend=0.35 * s * _recoil(t))

    finalize_current_action_to_nla(armature_name)
    return chains


def _humanoid_action_keyframes(
    kind: str,
    armature_name: str,
    *,
    frame_start: int,
    frame_end: int,
    action_name: str,
) -> dict[str, list[str]]:
    """Shared entry for the humanoid-only tool/action clips (mine, chop, spear,
    axe, sword, gather).

    Humanoid rigs: delegates to the key-pose engine (``humanoid.try_humanoid_clip``).
    Non-humanoid rigs: **fallback procedural** — reuses ``attack_keyframes`` with
    amplitude/anchor variations per kind so creatures no longer get a silent
    no-op (regression: game-pack on a creature used to emit GLBs missing 6/14
    clips with no warning).
    """
    from . import humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        kind,
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains

    # Fallback procedural para criaturas: variação do attack_keyframes por tipo.
    # Cada kind ajusta amplitude do tronco/braços/pescoço para sugerir o gesto.
    _CREATURE_PROFILES = {
        # kind: (strikes, body_amp, spine_amp, arm_amp, neck_amp)
        "mine": (1, 0.30, 0.45, 1.20, 0.40),
        "chop": (1, 0.35, 0.55, 1.60, 0.50),
        "spear": (1, 0.20, 0.35, 1.00, 0.60),
        "axe": (1, 0.40, 0.60, 1.70, 0.45),
        "sword": (2, 0.22, 0.40, 1.45, 0.55),
        "gather": (1, 0.18, 0.30, 0.80, 0.35),
    }
    strikes, body_amp, spine_amp, arm_amp, neck_amp = _CREATURE_PROFILES.get(kind, (1, 0.25, 0.40, 1.30, 0.45))
    attack_keyframes(
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        strikes=strikes,
        body_amp=body_amp,
        spine_amp=spine_amp,
        arm_amp=arm_amp,
        neck_amp=neck_amp,
        action_name=action_name,
    )
    return chains


def mine_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 40,
    action_name: str = "Animator3D_Mine",
) -> dict[str, list[str]]:
    return _humanoid_action_keyframes(
        "mine",
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    )


def chop_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 40,
    action_name: str = "Animator3D_Chop",
) -> dict[str, list[str]]:
    return _humanoid_action_keyframes(
        "chop",
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    )


def spear_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 34,
    action_name: str = "Animator3D_Spear",
) -> dict[str, list[str]]:
    return _humanoid_action_keyframes(
        "spear",
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    )


def axe_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 40,
    action_name: str = "Animator3D_AxeAttack",
) -> dict[str, list[str]]:
    return _humanoid_action_keyframes(
        "axe",
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    )


def sword_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 32,
    action_name: str = "Animator3D_SwordAttack",
) -> dict[str, list[str]]:
    return _humanoid_action_keyframes(
        "sword",
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    )


def gather_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 40,
    action_name: str = "Animator3D_Gather",
) -> dict[str, list[str]]:
    return _humanoid_action_keyframes(
        "gather",
        armature_name,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    )


def walk_cycle_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 48,
    cycles: float = 2.0,
    body_amp: float = 0.05,
    leg_amp: float = 0.14,
    wing_amp: float = 0.06,
    tail_amp: float = 0.1,
    action_name: str = "Animator3D_Walk",
) -> dict[str, list[str]]:
    """Ciclo de caminhada: hip swing + flexao de joelho anatomica em eixos
    resolvidos do rig, com balanco contralateral de bracos."""
    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "walk",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        cycles=cycles,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "walk",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        cycles=cycles,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    forward = _detect_forward(arm, chains)

    _locomotion_cycle(
        arm,
        chains,
        forward,
        frame_start=frame_start,
        total=total,
        cycles=cycles,
        hip_amp=leg_amp * 3.2,  # ~26° hip swing (was ~8°, looked shuffly)
        knee_swing=leg_amp * 6.0,  # ~48° flexion clearing the ground in swing
        knee_stance=leg_amp * 0.7,
        ankle_amp=leg_amp * 1.2,
        arm_amp=leg_amp * 3.5,  # ~28° forward/back arm pendulum
        arm_decay=0.35,
        arm_adduct=0.6,  # bring arms down ~34° from the A-pose
        body_lean=body_amp * 1.5,
        spine_twist=body_amp * 1.5,
        body_bob=0.035,
    )

    # Non-humanoid chains keep the legacy sinusoidal flap/sway.
    _legacy_secondary_motion(
        arm,
        chains,
        frame_start=frame_start,
        total=total,
        cycles=cycles,
        wing_amp=wing_amp,
        tail_amp=tail_amp,
    )

    finalize_current_action_to_nla(armature_name)
    return chains


def hover_flap_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 60,
    cycles: float = 3.5,
    wing_amp: float = 0.38,
    body_amp: float = 0.07,
    tail_amp: float = 0.08,
    finger_amp: float = 0.12,
    action_name: str = "Animator3D_Hover",
) -> dict[str, list[str]]:
    """Pairar / batimento de asas: frequência alta, tronco estável, cauda leve."""
    import math

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _anim_chain(
        bone_names: list[str],
        axis: int,
        amp: float,
        freq: float,
        *,
        phase_step: float = 0.3,
        secondary_axis: int | None = None,
        secondary_amp: float = 0.0,
        decay: float = 0.0,
        max_bones: int | None = None,
    ):
        names = bone_names[:max_bones] if max_bones else bone_names
        for ci, bname in enumerate(names):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.2, 1.0 - ci * decay) if decay > 0 else 1.0
            phase = ci * phase_step
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                angle = amp * scale * math.sin(t * math.pi * 2 * freq + phase)
                bpy.context.scene.frame_set(frame)
                euler = list(pb.rotation_euler)
                euler[axis] = angle
                if secondary_axis is not None:
                    euler[secondary_axis] = secondary_amp * scale * math.sin(t * math.pi * 2 * freq * 0.5 + phase)
                _set_pose_bone_rotation(pb, tuple(euler))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    if "body" in chains:
        _anim_chain(chains["body"], axis=0, amp=body_amp, freq=cycles * 0.35)

    if "spine" in chains:
        _anim_chain(
            chains["spine"],
            axis=0,
            amp=body_amp * 0.6,
            freq=cycles * 0.35,
            phase_step=0.15,
            secondary_axis=2,
            secondary_amp=body_amp * 0.2,
        )

    if "neck" in chains:
        _anim_chain(
            chains["neck"],
            axis=0,
            amp=body_amp * 0.4,
            freq=cycles * 0.3,
            phase_step=0.2,
            decay=0.12,
        )

    if "tail" in chains:
        _anim_chain(
            chains["tail"],
            axis=2,
            amp=tail_amp,
            freq=cycles * 0.45,
            phase_step=0.45,
            decay=0.08,
        )

    if "wing_r" in chains:
        _anim_chain(chains["wing_r"], axis=1, amp=wing_amp, freq=cycles, phase_step=0.22, decay=0.12)
    if "wing_l" in chains:
        _anim_chain(
            chains["wing_l"],
            axis=1,
            amp=-wing_amp,
            freq=cycles,
            phase_step=0.22,
            decay=0.12,
        )

    for fk in ("wing_r_fingers", "wing_l_fingers"):
        if fk in chains:
            sgn = 1.0 if "r" in fk else -1.0
            _anim_chain(
                chains[fk],
                axis=1,
                amp=sgn * finger_amp,
                freq=cycles * 1.1,
                phase_step=0.12,
                decay=0.25,
                max_bones=8,
            )

    finalize_current_action_to_nla(armature_name)
    return chains


def soar_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 90,
    cycles: float = 1.5,
    action_name: str = "Animator3D_Soar",
) -> dict[str, list[str]]:
    """Dragão planar em altitude com asas estendidas, batidas largas e lentas.

    As asas movem-se em ondas longas e desiguais, cauda como leme, corpo suave.
    """
    import math

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _anim_chain(
        bone_names: list[str],
        axis: int,
        amp: float,
        freq: float,
        *,
        phase_step: float = 0.3,
        phase_global: float = 0.0,
        secondary_axis: int | None = None,
        secondary_amp: float = 0.0,
        decay: float = 0.0,
        max_bones: int | None = None,
    ):
        names = bone_names[:max_bones] if max_bones else bone_names
        for ci, bname in enumerate(names):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.3, 1.0 - ci * decay) if decay > 0 else 1.0
            phase = ci * phase_step + phase_global
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                # Batida larga com pausa no topo (usando seno^2 para simular)
                sine_val = math.sin(t * math.pi * 2 * freq + phase)
                angle = amp * scale * (sine_val * sine_val) * math.copysign(1, sine_val)
                bpy.context.scene.frame_set(frame)
                euler = list(pb.rotation_euler)
                euler[axis] = angle
                if secondary_axis is not None and secondary_amp != 0.0:
                    euler[secondary_axis] = secondary_amp * scale * math.sin(t * math.pi * 2 * freq * 0.7 + phase + 1.0)
                _set_pose_bone_rotation(pb, tuple(euler))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Asas com batidas desiguais (assimétricas)
    if "wing_r" in chains:
        _anim_chain(chains["wing_r"], axis=1, amp=0.45, freq=cycles * 0.6, phase_step=0.15, phase_global=0.0, decay=0.1)
    if "wing_l" in chains:
        _anim_chain(
            chains["wing_l"], axis=1, amp=-0.38, freq=cycles * 0.55, phase_step=0.18, phase_global=0.4, decay=0.1
        )

    # Cauda como leme - movimentos largos e lentos
    if "tail" in chains:
        _anim_chain(
            chains["tail"],
            axis=2,
            amp=0.25,
            freq=cycles * 0.4,
            phase_step=0.5,
            decay=0.08,
            secondary_axis=0,
            secondary_amp=0.15,
        )

    # Corpo com leve rolagem e arfagem
    if "body" in chains:
        _anim_chain(chains["body"], axis=0, amp=0.06, freq=cycles * 0.5, phase_global=0.2)

    # Pescoço estabilizando
    if "neck" in chains:
        _anim_chain(chains["neck"], axis=0, amp=0.04, freq=cycles * 0.6, phase_step=0.2, decay=0.1)

    finalize_current_action_to_nla(armature_name)
    return chains


def dive_attack_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 48,
    action_name: str = "Animator3D_DiveAttack",
) -> dict[str, list[str]]:
    """Ataque em picada: dragão mergulha com asas recolhidas, depois abre para impacto.

    Fases: preparação (asas recolhidas) → picada (corpo inclinado) → impacto (asas abertas bruscamente).
    """
    import math

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _profile(t: float) -> tuple[float, float, float]:
        """Retorna (inclinação_corpo, abertura_asas, extensão_cauda) em função do tempo [0,1]."""
        if t < 0.2:
            # Preparação: recolhe asas, inclina para frente
            return (
                _smoothstep01(t / 0.2) * 0.8,  # corpo inclinado
                -0.6 * _smoothstep01(t / 0.2),  # asas recolhidas (negativo)
                0.3 * _smoothstep01(t / 0.2),  # cauda estendida para cima
            )
        elif t < 0.7:
            # Picada: corpo em 45 graus, asas coladas
            return (0.8, -0.6, 0.3)
        else:
            # Impacto: abre asas bruscamente para frear, cauda abaixa
            w = (t - 0.7) / 0.3
            return (
                0.8 - _smoothstep01(w) * 0.5,  # corpo volta
                -0.6 + _smoothstep01(w) * 1.2,  # asas abrem de -0.6 para 0.6
                0.3 - _smoothstep01(w) * 0.5,  # cauda abaixa
            )

    # Anima asas assimétricas (direita lidera)
    wing_names = [("wing_r", "wing_r_fingers", 1.0), ("wing_l", "wing_l_fingers", -1.0)]

    for base_name, fingers_name, side_sign in wing_names:
        if base_name not in chains:
            continue

        base_bones = chains[base_name]
        phase_offset = 0.15 if side_sign > 0 else 0.0

        for ci, bname in enumerate(base_bones[:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            decay = 0.15
            scale = max(0.4, 1.0 - ci * decay)

            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                incl, wing_open, _ = _profile(t)

                # Asas recolhidas ou abertas com pequena oscilação
                phase = ci * 0.1 + phase_offset
                flutter = 0.05 * math.sin(t * math.pi * 6 + phase) if wing_open > 0 else 0.0

                bpy.context.scene.frame_set(frame)
                angle = side_sign * scale * (wing_open + flutter)
                _set_pose_bone_rotation(pb, (0.0, angle, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Corpo - inclinação em X (mergulho)
    if "body" in chains:
        for bname in chains["body"][:1]:
            pb = arm.pose.bones.get(bname)
            if pb:
                for fi in range(total):
                    t = fi / max(total - 1, 1)
                    frame = frame_start + fi
                    incl, _, _ = _profile(t)
                    bpy.context.scene.frame_set(frame)
                    _set_pose_bone_rotation(pb, (incl, 0.0, 0.0))
                    pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Cauda - estabilizador
    if "tail" in chains:
        for ci, bname in enumerate(chains["tail"][:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.5, 1.0 - ci * 0.15)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, tail_ext = _profile(t)
                bpy.context.scene.frame_set(frame)
                # Cauda se move lateralmente para equilibrar
                z_angle = tail_ext * scale + 0.1 * math.sin(t * math.pi * 4)
                _set_pose_bone_rotation(pb, (0.0, 0.0, z_angle))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    finalize_current_action_to_nla(armature_name)
    return chains


def fire_breath_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 64,
    bursts: int = 2,
    action_name: str = "Animator3D_FireBreath",
) -> dict[str, list[str]]:
    """Dragão ergue peito, inclina pescoço e solta rajadas de fogo.

    Peito expande, pescoço recua e avança em sincronia com "expiração".
    Asas abrem para estabilizar, cauda contrabalança.
    """
    import math

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _burst_profile(t: float) -> tuple[float, float, float]:
        """Retorna (peito_X, pescoço_X, asas_Y) para cada rajada."""
        u = (t * bursts) % 1.0
        if u < 0.3:
            # Inspiração: peito abaixa, pescoço recua, asas recolhem
            w = u / 0.3
            return (
                -0.15 * _smoothstep01(w),  # peito abaixa (inspira)
                -0.25 * _smoothstep01(w),  # pescoço recua
                -0.2 * _smoothstep01(w),  # asas recolhem
            )
        elif u < 0.5:
            # Expiração violenta: peito sobe, pescoço avança, asas abrem
            w = (u - 0.3) / 0.2
            return (
                0.35 * _smoothstep01(w),  # peito sobe
                0.55 * _smoothstep01(w),  # pescoço avança
                0.4 * _smoothstep01(w),  # asas abrem
            )
        else:
            # Recuperação suave
            w = (u - 0.5) / 0.5
            return (
                0.35 * (1.0 - _smoothstep01(w) * 0.5),
                0.55 * (1.0 - _smoothstep01(w) * 0.7),
                0.4 * (1.0 - _smoothstep01(w) * 0.5),
            )

    # Peito/Spine - ondas de inspiração/expiração
    if "spine" in chains:
        for ci, bname in enumerate(chains["spine"][:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.6, 1.0 - ci * 0.2)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                chest_x, _, _ = _burst_profile(t)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (chest_x * scale, 0.0, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Pescoço - avanço e vibração no fogo
    if "neck" in chains:
        for ci, bname in enumerate(chains["neck"][:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.5, 1.0 - ci * 0.15)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, neck_x, _ = _burst_profile(t)
                # Vibração no momento do fogo
                vib = 0.08 * math.sin(t * math.pi * bursts * 8) if neck_x > 0.3 else 0.0
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, ((neck_x + vib) * scale, 0.0, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Asas - abrem para estabilizar contra o recuo do fogo
    for wing_name, side_sign in [("wing_r", 1.0), ("wing_l", -1.0)]:
        if wing_name not in chains:
            continue
        for ci, bname in enumerate(chains[wing_name][:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.7, 1.0 - ci * 0.15)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, wing_y = _burst_profile(t)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (0.0, side_sign * wing_y * scale, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Cauda - contrabalanço suave lateral
    if "tail" in chains:
        for ci, bname in enumerate(chains["tail"][:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.6, 1.0 - ci * 0.12)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, wing_y = _burst_profile(t)
                # Cauda balança lateralmente em contrário
                z_sway = 0.15 * scale * math.sin(t * math.pi * bursts * 2 + ci * 0.5)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (0.0, 0.0, z_sway))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    finalize_current_action_to_nla(armature_name)
    return chains


def land_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 80,
    action_name: str = "Animator3D_Land",
) -> dict[str, list[str]]:
    """Dragão pousando: descida controlada, asas em "freio aerodinâmico", impacto suave.

    Fases: planeio → freio com asas → extensão de patas → amortecimento.
    """
    import math

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _land_phase(t: float) -> tuple[float, float, float, float]:
        """Retorna (inclinação_corpo, asas_Y, pernas_X, cauda_Z)."""
        if t < 0.4:
            # Planeio descendente
            w = t / 0.4
            return (
                0.4 + w * 0.3,  # inclinação aumenta
                0.2 + w * 0.15,  # asas semi-abertas
                0.0,  # pernas retraídas
                -0.1,  # cauda baixa
            )
        elif t < 0.65:
            # Freio aerodinâmico - asas abrem ao máximo para frear
            w = (t - 0.4) / 0.25
            return (
                0.7 - w * 0.2,  # corpo nivela
                0.35 + w * 0.45,  # asas abrem de 0.35 para 0.8
                w * 0.25,  # pernas começam a estender
                -0.1 + w * 0.3,  # cauda sobe para equilibrar
            )
        elif t < 0.85:
            # Preparação para impacto
            w = (t - 0.65) / 0.2
            return (
                0.5 - w * 0.3,  # corpo volta
                0.8 - w * 0.2,  # asas fecham um pouco
                0.25 + w * 0.15,  # pernas estendidas
                0.2 - w * 0.1,  # cauda nivela
            )
        else:
            # Amortecimento
            w = (t - 0.85) / 0.15
            return (
                0.2 * (1.0 - w * 0.5),  # corpo estabiliza
                0.6 * (1.0 - w * 0.3),  # asas abrem para equilibrar
                0.4 * (1.0 - w * 0.2),  # pernas flexionam
                0.1 + w * 0.05,  # cauda estabiliza
            )

    # Corpo/Spine - inclinação durante descida
    if "spine" in chains:
        for ci, bname in enumerate(chains["spine"][:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.7, 1.0 - ci * 0.15)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                incl, _, _, _ = _land_phase(t)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (incl * scale, 0.0, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Asas - movimento de freio aerodinâmico
    for wing_name, side_sign in [("wing_r", 1.0), ("wing_l", -1.0)]:
        if wing_name not in chains:
            continue
        for ci, bname in enumerate(chains[wing_name][:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.8, 1.0 - ci * 0.1)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, wing_y, _, _ = _land_phase(t)
                # Tremulação nas asas durante o freio
                flutter = 0.03 * math.sin(t * math.pi * 12) if wing_y > 0.6 else 0.0
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (0.0, side_sign * (wing_y + flutter) * scale, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Pernas - extensão para pouso (multi-leg: todas as patas amortecem)
    all_legs = chains.get("legs_r", []) + chains.get("legs_l", [])
    if not all_legs:
        all_legs = [chains.get("leg_r", []), chains.get("leg_l", [])]
    for leg in all_legs:
        for ci, bname in enumerate(leg[:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.7, 1.0 - ci * 0.2)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, leg_x, _ = _land_phase(t)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (leg_x * scale, 0.0, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Cauda - equilíbrio durante descida
    if "tail" in chains:
        for ci, bname in enumerate(chains["tail"][:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.8, 1.0 - ci * 0.12)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, _, tail_z = _land_phase(t)
                # Sway lateral para estabilidade
                sway = 0.08 * math.sin(t * math.pi * 3 + ci * 0.3)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (0.0, sway, tail_z * scale))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    finalize_current_action_to_nla(armature_name)
    return chains


def victory_roar_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 96,
    action_name: str = "Animator3D_VictoryRoar",
) -> dict[str, list[str]]:
    """Dragão em pose de vitória: peito inflado, cabeça erguida, rugido poderoso.

    Fases: elevação dramática → pose de poder → rugido com vibração → estabilização majestosa.
    """
    import math

    from . import arthropod

    chains = _classify_bone_chains(armature_name)
    if arthropod.try_arthropod_clip(
        "roar",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    def _roar_profile(t: float) -> tuple[float, float, float, float]:
        """Retorna (peito_X, pescoço_X, asas_Y, cauda_Z)."""
        if t < 0.25:
            # Elevação dramática - peito sobe, pescoço ergue
            w = t / 0.25
            return (
                -0.4 * _smoothstep01(w),  # peito ergue (negativo = cima)
                -0.6 * _smoothstep01(w),  # pescoço para trás/erguido
                w * 0.3,  # asas começam a abrir
                w * 0.2,  # cauda sobe
            )
        elif t < 0.4:
            # Pose de poder - sustenta
            return (-0.4, -0.6, 0.3, 0.2)
        elif t < 0.7:
            # RUGIDO - vibração violenta
            w = (t - 0.4) / 0.3
            roar_intensity = _smoothstep01(w) * (1.0 - _smoothstep01((w - 0.7) / 0.3))
            return (
                -0.4 + roar_intensity * 0.15,  # peito vibra
                -0.6 + roar_intensity * 0.4,  # pescoço avança no rugido
                0.3 + roar_intensity * 0.5,  # asas abrem no máximo
                0.2 + roar_intensity * 0.3,  # cauda ergue
            )
        else:
            # Estabilização majestosa
            w = (t - 0.7) / 0.3
            return (
                -0.25 * (1.0 - _smoothstep01(w) * 0.3),  # peito mantém altura
                -0.2 * (1.0 - _smoothstep01(w) * 0.5),  # pescoço relaxa um pouco
                0.8 * (1.0 - _smoothstep01(w) * 0.25),  # asas mantêm abertas
                0.5 * (1.0 - _smoothstep01(w) * 0.2),  # cauda mantém posição
            )

    # Peito/Spine - elevação majestosa
    if "spine" in chains:
        for ci, bname in enumerate(chains["spine"][:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.8, 1.0 - ci * 0.15)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                chest_x, _, _, _ = _roar_profile(t)
                # Vibração no rugido
                vib = 0.05 * math.sin(t * math.pi * 20) if 0.4 < t < 0.7 else 0.0
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, ((chest_x + vib) * scale, 0.0, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Pescoço - erguido com vibração no rugido
    if "neck" in chains:
        for ci, bname in enumerate(chains["neck"][:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.9, 1.0 - ci * 0.1)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, neck_x, _, _ = _roar_profile(t)
                # Vibração violenta no rugido
                vib = 0.12 * math.sin(t * math.pi * 25) * (1.0 if 0.4 < t < 0.65 else 0.3)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, ((neck_x + vib) * scale, 0.0, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Asas - abertura majestosa e simétrica
    for wing_name, side_sign in [("wing_r", 1.0), ("wing_l", -1.0)]:
        if wing_name not in chains:
            continue
        for ci, bname in enumerate(chains[wing_name][:3]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.9, 1.0 - ci * 0.08)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, wing_y, _ = _roar_profile(t)
                # Tremor nas asas no momento do rugido
                tremor = 0.06 * math.sin(t * math.pi * 18) if 0.42 < t < 0.68 else 0.0
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (0.0, side_sign * (wing_y + tremor) * scale, 0.0))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    # Cauda - erguida em pose de poder
    if "tail" in chains:
        for ci, bname in enumerate(chains["tail"][:4]):
            pb = arm.pose.bones.get(bname)
            if pb is None:
                continue
            scale = max(0.9, 1.0 - ci * 0.1)
            for fi in range(total):
                t = fi / max(total - 1, 1)
                frame = frame_start + fi
                _, _, _, tail_z = _roar_profile(t)
                # Ondulação majestosa
                wave = 0.1 * math.sin(t * math.pi * 4 + ci * 0.6)
                bpy.context.scene.frame_set(frame)
                _set_pose_bone_rotation(pb, (0.0, wave, tail_z * scale))
                pb.keyframe_insert(data_path=_rotation_data_path(pb), frame=frame)

    finalize_current_action_to_nla(armature_name)
    return chains


def run_cycle_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 36,
    cycles: float = 2.0,
    body_amp: float = 0.08,
    leg_amp: float = 0.22,
    arm_amp: float = 0.18,
    wing_amp: float = 0.08,
    tail_amp: float = 0.12,
    action_name: str = "Animator3D_Run",
) -> dict[str, list[str]]:
    """Running cycle: maior amplitude de hip swing e flexao de joelho, em eixos
    resolvidos do rig."""
    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "run",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        cycles=cycles,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "run",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
        cycles=cycles,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm_obj = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    forward = _detect_forward(arm_obj, chains)

    # Galope transverso em quadrúpedes (2+2 patas): traseiras arrancam em
    # sequência rápida, dianteiras a meio ciclo, suspensão no fim — em vez do
    # trot com amplitudes maiores. Outros rigs (bípedes, aracnídeos) mantêm o
    # gait alternado.
    front, hind = _split_front_hind_legs(arm_obj, chains, forward)
    leg_phase_by_leg = _gallop_phases(front, hind)

    _locomotion_cycle(
        arm_obj,
        chains,
        forward,
        frame_start=frame_start,
        total=total,
        cycles=cycles,
        hip_amp=leg_amp * 3.0,  # ~38° hip swing for a run
        knee_swing=leg_amp * 5.5,  # deep ~70° flexion in swing
        knee_stance=leg_amp * 1.0,
        ankle_amp=leg_amp * 1.4,
        arm_amp=arm_amp * 3.0,  # strong forward/back drive
        arm_decay=0.3,
        arm_adduct=0.7,  # arms tucked closer for a run
        body_lean=body_amp * 2.2,  # pronounced forward lean
        spine_twist=body_amp * 2.0,
        body_bob=0.06,
        leg_phase_by_leg=leg_phase_by_leg,
        # Galope: espinha é a mola (recolha/estiramento) + arco de voo 1× ciclo
        # (pico na suspensão ~φ0.8).
        spine_flex_amp=body_amp * 2.0 if leg_phase_by_leg else 0.0,
        bob_freq=1.0 if leg_phase_by_leg else 2.0,
        bob_phase=1.26 if leg_phase_by_leg else 0.0,
    )

    _legacy_secondary_motion(
        arm_obj,
        chains,
        frame_start=frame_start,
        total=total,
        cycles=cycles,
        wing_amp=wing_amp,
        tail_amp=tail_amp,
    )

    finalize_current_action_to_nla(armature_name)
    return chains


def jump_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 36,
    leg_amp: float = 0.25,
    arm_amp: float = 0.2,
    body_amp: float = 0.1,
    action_name: str = "Animator3D_Jump",
) -> dict[str, list[str]]:
    """Jump: anticipation -> crouch -> extend -> airborne -> descend -> land. Non-looping."""
    import math

    from . import arthropod, humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "jump",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains
    if arthropod.try_arthropod_clip(
        "jump",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm_obj = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1
    forward = _detect_forward(arm_obj, chains)
    axes = _build_axes_map(
        arm_obj,
        chains,
        forward,
        ("body", "spine", "neck", "leg_r", "leg_l", "legs_r", "legs_l", "arm_r", "arm_l"),
    )

    def _swing_chain(chain_key: str, value: float, decay: float = 0.1):
        """Forward/back swing on a chain (rig-resolved axis), with decay."""
        for ci, bname in enumerate(chains.get(chain_key, [])[:3]):
            pb = arm_obj.pose.bones.get(bname)
            ax = axes.get(bname)
            if pb is None or ax is None:
                continue
            scale = max(0.3, 1.0 - ci * decay)
            _key_humanoid_bone(pb, ax, bpy.context.scene.frame_current, swing=value * scale)

    def _key_leg(value_hip: float, value_knee_bend: float):
        # Multi-leg: todas as patas dobram em sincronia no salto (crouch/launch).
        all_legs = chains.get("legs_r", []) + chains.get("legs_l", [])
        if not all_legs:
            # Fallback: pata principal.
            all_legs = [chains.get("leg_r", []), chains.get("leg_l", [])]
        for leg in all_legs:
            if not leg:
                continue
            pb = arm_obj.pose.bones.get(leg[0])
            ax = axes.get(leg[0])
            if pb and ax:
                _key_humanoid_bone(pb, ax, bpy.context.scene.frame_current, swing=value_hip)
            if len(leg) > 1:
                pb = arm_obj.pose.bones.get(leg[1])
                ax = axes.get(leg[1])
                if pb and ax:
                    _key_humanoid_bone(
                        pb,
                        ax,
                        bpy.context.scene.frame_current,
                        bend=value_knee_bend,
                        swing=value_hip * 0.1,
                    )
            if len(leg) > 2:
                pb = arm_obj.pose.bones.get(leg[2])
                ax = axes.get(leg[2])
                if pb and ax:
                    _key_humanoid_bone(pb, ax, bpy.context.scene.frame_current, bend=-value_knee_bend * 0.25)

    for fi in range(total):
        t = fi / max(total - 1, 1)
        frame = frame_start + fi
        bpy.context.scene.frame_set(frame)

        # --- Phase weights (smooth transitions via smoothstep) ---
        # ANTICIPATION: 0.00 - 0.18
        # CROUCH:       0.18 - 0.35
        # EXTEND:       0.35 - 0.50
        # AIRBORNE:     0.50 - 0.70
        # DESCEND:      0.70 - 0.85
        # LAND:         0.85 - 1.00

        if t < 0.18:
            # ANTICIPATION: small counter-movement
            p = _smoothstep01(t / 0.18)
            knee_bend = leg_amp * 0.15 * p
            hip_fwd = -body_amp * 0.2 * p
            arm_swing = -arm_amp * 0.25 * p
            body_lean = body_amp * 0.15 * p
            neck_lean = -body_amp * 0.1 * p
        elif t < 0.35:
            # CROUCH: deep knee bend, body forward, arms back
            p = _smoothstep01((t - 0.18) / 0.17)
            knee_bend = leg_amp * (0.15 + 0.45 * p)
            hip_fwd = -body_amp * 0.2 + body_amp * 0.5 * p
            arm_swing = -arm_amp * 0.25 - arm_amp * 0.55 * p
            body_lean = body_amp * 0.15 + body_amp * 0.55 * p
            neck_lean = -body_amp * 0.1 - body_amp * 0.25 * p
        elif t < 0.50:
            # EXTEND/LAUNCH: rapid knee extension, body straightens, arms swing up
            p = _smoothstep01((t - 0.35) / 0.15)
            knee_bend = leg_amp * 0.6 * (1.0 - p)
            hip_fwd = body_amp * 0.3 * (1.0 - p)
            arm_swing = -arm_amp * 0.8 + arm_amp * 1.6 * p
            body_lean = body_amp * 0.7 * (1.0 - p) - body_amp * 0.2 * p
            neck_lean = -body_amp * 0.35 * (1.0 - p)
        elif t < 0.70:
            # AIRBORNE: legs slightly tucked, body slight forward, arms raised
            p = _smoothstep01((t - 0.50) / 0.20)
            knee_bend = leg_amp * 0.2 * (0.5 + 0.5 * math.sin(p * math.pi))
            hip_fwd = 0.0
            arm_swing = arm_amp * 0.8 * (1.0 - p * 0.2)
            body_lean = -body_amp * 0.2 * (1.0 - p * 0.5)
            neck_lean = body_amp * 0.05 * p
        elif t < 0.85:
            # DESCEND: legs extend to prepare for landing, arms come down
            p = _smoothstep01((t - 0.70) / 0.15)
            knee_bend = leg_amp * 0.2 * (1.0 - p * 0.6)
            hip_fwd = 0.0
            arm_swing = arm_amp * 0.64 * (1.0 - p * 0.6)
            body_lean = -body_amp * 0.1 * (1.0 - p)
            neck_lean = body_amp * 0.05 * (1.0 - p)
        else:
            # LAND: knees bend to absorb impact, body forward, arms settle
            p = _smoothstep01((t - 0.85) / 0.15)
            # Impact absorption: ramp up quickly then ease off
            absorb = math.sin(p * math.pi) if p < 0.6 else 0.4 * (1.0 - (p - 0.6) / 0.4)
            knee_bend = leg_amp * (0.08 + 0.35 * absorb)
            hip_fwd = body_amp * 0.3 * absorb
            arm_swing = arm_amp * 0.25 * (1.0 - p)
            body_lean = body_amp * 0.3 * absorb
            neck_lean = -body_amp * 0.15 * absorb

        _swing_chain("body", body_lean, decay=0.08)
        _swing_chain("spine", body_lean * 0.6, decay=0.15)
        # Hip swings forward/back; knee flexes (rig-resolved); ankle follows.
        _key_leg(hip_fwd, knee_bend)
        _swing_chain("arm_r", arm_swing, decay=0.1)
        _swing_chain("arm_l", arm_swing, decay=0.1)
        _swing_chain("neck", neck_lean, decay=0.15)

    finalize_current_action_to_nla(armature_name)
    return chains


def fall_keyframes(
    armature_name: str,
    *,
    frame_start: int = 1,
    frame_end: int = 24,
    leg_spread: float = 0.08,
    arm_spread: float = 0.15,
    body_lean: float = 0.06,
    action_name: str = "Animator3D_Fall",
) -> dict[str, list[str]]:
    """Falling: splay -> mid-fall sway -> terminal velocity -> impact prep. Non-looping."""

    from . import humanoid

    chains = _classify_bone_chains(armature_name)
    if humanoid.try_humanoid_clip(
        "fall",
        armature_name,
        chains,
        frame_start=frame_start,
        frame_end=frame_end,
        action_name=action_name,
    ):
        return chains

    bpy = _bpy()
    normalize_armature_before_animation(armature_name)
    stash_if_needed_for_action(armature_name, action_name)
    ensure_action(armature_name, action_name)
    bpy.context.scene.frame_start = frame_start
    bpy.context.scene.frame_end = frame_end
    _ensure_pose_mode(armature_name)

    chains = _classify_bone_chains(armature_name)
    arm_obj = bpy.data.objects[armature_name]
    total = frame_end - frame_start + 1

    forward = _detect_forward(arm_obj, chains)
    axes = _build_axes_map(
        arm_obj,
        chains,
        forward,
        ("body", "spine", "neck", "leg_r", "leg_l", "legs_r", "legs_l", "arm_r", "arm_l"),
    )

    def _swing_chain(chain_key: str, val: float, decay: float = 0.1, *, bend: float = 0.0):
        for ci, bname in enumerate(chains.get(chain_key, [])):
            pb = arm_obj.pose.bones.get(bname)
            ax = axes.get(bname)
            if pb is None or ax is None:
                continue
            s = max(0.3, 1.0 - ci * decay)
            _key_humanoid_bone(pb, ax, bpy.context.scene.frame_current, swing=val * s, bend=bend * s)

    for fi in range(total):
        t = fi / max(total - 1, 1)
        frame = frame_start + fi
        bpy.context.scene.frame_set(frame)

        # INITIAL_FALL: 0.00-0.25 — limbs come up/out smoothly
        # MID_FALL:     0.25-0.50 — wind sway begins
        # TERMINAL:     0.50-0.85 — stabilize with subtle sway
        # IMPACT_PREP:  0.85-1.00 — slight limb tuck
        # Wind orgânico: fbm (3 oitavas) em vez de sin puro — variação rica.
        from ._motion import fbm

        settle = _smoothstep01(min(t / 0.25, 1.0))
        wind = 0.05 * fbm(t * 4.0, octaves=3, seed=10)
        wind_secondary = 0.025 * fbm(t * 6.0, octaves=3, seed=20)

        if t < 0.25:
            spread_blend = settle
            tuck = 0.0
        elif t < 0.50:
            p = _smoothstep01((t - 0.25) / 0.25)
            spread_blend = 1.0
            tuck = 0.0
            wind *= p
            wind_secondary *= p
        elif t < 0.85:
            spread_blend = 1.0
            tuck = 0.0
        else:
            p = _smoothstep01((t - 0.85) / 0.15)
            spread_blend = 1.0 - 0.15 * p
            tuck = p * 0.3

        leg_val = leg_spread * spread_blend
        arm_sway = arm_spread * spread_blend

        # Body leans back slightly; arms raise (swing back); legs tuck (knee bend).
        _swing_chain("body", -body_lean * spread_blend + wind, decay=0.08)
        _swing_chain("spine", -body_lean * 0.5 * spread_blend + wind_secondary, decay=0.15)
        _swing_chain("neck", body_lean * 0.4 * spread_blend + wind_secondary, decay=0.15)
        # Arms swing up/back (negative = back), with a little wind.
        _swing_chain("arm_r", -arm_sway * 4.0 + wind, decay=0.08)
        _swing_chain("arm_l", -arm_sway * 4.0 - wind, decay=0.08)
        # Legs hang slightly forward with knee tuck (more at impact prep).
        # Multi-leg: iterar todas as patas individuais.
        legs_r = chains.get("legs_r", [])
        legs_l = chains.get("legs_l", [])
        if legs_r or legs_l:
            for li, leg in enumerate(legs_r):
                wind_l = wind_secondary * (1.0 - li * 0.1)
                for ci, bname in enumerate(leg):
                    pb = arm_obj.pose.bones.get(bname)
                    ax = axes.get(bname)
                    if pb is None or ax is None:
                        continue
                    s = max(0.3, 1.0 - ci * 0.1)
                    _key_humanoid_bone(
                        pb,
                        ax,
                        bpy.context.scene.frame_current,
                        swing=(leg_val * 0.5 + wind_l) * s,
                        bend=(leg_val + tuck) * s,
                    )
            for li, leg in enumerate(legs_l):
                wind_l = wind_secondary * (1.0 - li * 0.1)
                for ci, bname in enumerate(leg):
                    pb = arm_obj.pose.bones.get(bname)
                    ax = axes.get(bname)
                    if pb is None or ax is None:
                        continue
                    s = max(0.3, 1.0 - ci * 0.1)
                    _key_humanoid_bone(
                        pb,
                        ax,
                        bpy.context.scene.frame_current,
                        swing=(leg_val * 0.5 - wind_l) * s,
                        bend=(leg_val + tuck) * s,
                    )
        else:
            _swing_chain("leg_r", leg_val * 0.5 + wind_secondary, decay=0.1, bend=leg_val + tuck)
            _swing_chain("leg_l", leg_val * 0.5 - wind_secondary, decay=0.1, bend=leg_val + tuck)

    finalize_current_action_to_nla(armature_name)
    return chains


def _smooth_scene_meshes() -> None:
    """Smooth-by-angle em todas as meshes da cena (anti V/Tri=3 no export).

    Substitui o antigo ``_weld_scene_meshes``: o ``remove_doubles`` com
    ``use_sharp_edge_from_normals`` não juntava vértices de meshes flat
    (normais per-face divergem) e o ``contextlib.suppress`` no caller
    escondia falhas de modo EDIT em background — o entregável saía com
    V/Tri=3 (ex.: bandit_lod0 15M em vez de ~6M). O smooth deterministico
    faz o exporter glTF deduplicar loops sem tocar na topologia nem nos
    skin weights (remove_doubles podia fundir vértices weighted).
    """
    from aigamekit_shared.bpy_mesh import smooth_shade_scene

    smooth_shade_scene(_bpy().data.objects)


def export_glb(path: Path, *, draco: bool = False, meshopt: bool = False) -> None:
    bpy = _bpy()
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(Exception):
        _smooth_scene_meshes()
    # ACTIONS: preserva melhor clips múltiplos do que NLA_TRACKS quando as
    # animações são reimportadas/empilhadas via NLA.
    export_kwargs: dict[str, Any] = {
        "filepath": str(path),
        "export_format": "GLB",
        "use_selection": False,
        "export_animations": True,
        "export_animation_mode": "ACTIONS",
        "export_skins": True,
        "export_materials": "EXPORT",
        "export_draco_mesh_compression_enable": draco,
        "export_draco_mesh_compression_level": 6 if draco else 0,
        "export_all_influences": False,
        "export_normals": True,
        # Tangents keep the hero's normal map seam-free, including while the
        # skinned mesh deforms during animation.
        "export_tangents": True,
        "export_image_format": "AUTO",
        "export_keep_originals": False,
    }
    with contextlib.suppress(Exception):
        props = bpy.ops.export_scene.gltf.get_rna_type().properties
        if "export_optimize_disable_viewport" in props:
            export_kwargs["export_optimize_disable_viewport"] = True
    if meshopt:
        with contextlib.suppress(Exception):
            from aigamekit_shared.bpy_mesh import gltf_meshopt_export_kwargs, meshopt_runtime_available

            if meshopt_runtime_available():
                export_kwargs.update(gltf_meshopt_export_kwargs(enable=True))
    bpy.ops.export_scene.gltf(**export_kwargs)


def export_fbx(path: Path) -> None:
    bpy = _bpy()
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.fbx(
        filepath=str(path),
        use_selection=False,
        bake_anim=True,
    )


def export_auto(path: Path, *, draco: bool = False) -> None:
    """Exporta conforme extensão (.glb/.gltf → GLB/GLTF; .fbx → FBX)."""
    suf = path.suffix.lower()
    if suf == ".fbx":
        export_fbx(path)
    elif suf in {".glb", ".gltf"}:
        export_glb(path, draco=draco)
    else:
        raise ValueError(f"Extensão de saída não suportada: {suf}")


def project_texture_to_parts(
    original_glb: Path,
    parts_glb: Path,
    output_path: Path,
    resolution: int = 1024,
    margin: int = 16,
    *,
    draco: bool = False,
) -> None:
    """Project textures from an original textured mesh onto part meshes via Cycles bake."""
    import math

    bpy = _bpy()
    clear_scene()

    bpy.ops.import_scene.gltf(filepath=str(_decompress_meshopt_glb(original_glb.resolve())))
    source_objs = [o for o in bpy.context.selected_objects if o.type == "MESH"]

    bpy.ops.import_scene.gltf(filepath=str(_decompress_meshopt_glb(parts_glb.resolve())))
    all_objs = list(bpy.context.selected_objects)
    part_objs = [o for o in all_objs if o not in source_objs and o.type == "MESH"]

    bpy.context.scene.render.engine = "CYCLES"

    for part_obj in part_objs:
        if part_obj.type != "MESH":
            continue

        if not part_obj.data.uv_layers:
            bpy.ops.object.select_all(action="DESELECT")
            part_obj.select_set(True)
            bpy.context.view_layer.objects.active = part_obj
            bpy.ops.object.mode_set(mode="EDIT")
            bpy.ops.mesh.select_all(action="SELECT")
            try:
                area = next((a for a in bpy.context.screen.areas if a.type == "VIEW_3D"), None)
                if area:
                    with bpy.context.temp_override(area=area):
                        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.01)
                else:
                    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.01)
            except Exception:
                bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.01)
            bpy.ops.mesh.select_all(action="DESELECT")
            bpy.ops.object.mode_set(mode="OBJECT")

        img_name = f"{part_obj.name}_baked"
        bake_img = bpy.data.images.new(img_name, width=resolution, height=resolution, alpha=True)
        bake_img.colorspace_settings.name = "sRGB"

        if not part_obj.data.materials:
            mat = bpy.data.materials.new(f"{part_obj.name}_mat")
            mat.use_nodes = True
            part_obj.data.materials.append(mat)
        mat = part_obj.data.materials[0]
        if not mat.use_nodes:
            mat.use_nodes = True

        nodes = mat.node_tree.nodes
        # Clean up any leftover __bake_target__ nodes from previous iterations
        for old in [n for n in nodes if n.name == "__bake_target__"]:
            nodes.remove(old)
        tex_node = nodes.new("ShaderNodeTexImage")
        tex_node.name = "__bake_target__"
        tex_node.image = bake_img
        tex_node.select = True
        nodes.active = tex_node  # CRITICAL: Cycles bakes to the active node

        bpy.ops.object.select_all(action="DESELECT")
        for src in source_objs:
            src.select_set(True)
        part_obj.select_set(True)
        bpy.context.view_layer.objects.active = part_obj  # part = bake target

        scene = bpy.context.scene
        scene.cycles.bake_type = "DIFFUSE"
        scene.cycles.samples = 1
        scene.cycles.use_denoising = False
        bake = scene.render.bake
        bake.use_pass_direct = False
        bake.use_pass_indirect = False
        bake.use_pass_color = True  # only base color
        bake.use_selected_to_active = True
        bake.margin = margin
        bake.margin_type = "EXTEND"
        bake.cage_extrusion = 0.1
        bake.target = "IMAGE_TEXTURES"
        bake.use_clear = True

        bpy.ops.object.bake(
            type="DIFFUSE",
            use_selected_to_active=True,
            use_clear=True,
            margin=margin,
            cage_extrusion=0.1,
        )
        bake_img.pack()

        bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
        if bsdf and "Base Color" in bsdf.inputs:
            mat.node_tree.links.new(tex_node.outputs["Color"], bsdf.inputs["Base Color"])
        nodes.active = bsdf if bsdf else nodes[0]

    bpy.ops.object.select_all(action="DESELECT")
    for src in source_objs:
        src.select_set(True)
    bpy.ops.object.delete()

    bpy.ops.object.select_all(action="SELECT")
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(output_path),
        export_format="GLB",
        use_selection=True,
        export_draco_mesh_compression_enable=draco,
        export_draco_mesh_compression_level=6 if draco else 0,
        export_all_influences=False,
        export_normals=True,
        export_tangents=True,
        export_skins=True,
        export_materials="EXPORT",
        export_image_format="JPEG",
        # Data maps PBR (metallicRoughness/normal) saem com banding no q75.
        export_jpeg_quality=92,
        export_keep_originals=False,
    )
