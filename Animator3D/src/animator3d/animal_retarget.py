"""Bake Quaternius quadruped motion onto a forward (+Z glTF) animal armature."""

from __future__ import annotations

from pathlib import Path

from aigamekit_shared.animal_pack import fetch_animal

from . import bpy_ops


def bake(target, species: str, mapping: dict[str, str] | None, clips: list[str] | None, *, foot_solver=None):
    """Return unassigned (name, duration in frames, action) tuples for the target."""
    import bpy
    from mathutils import Matrix, Quaternion

    scene = bpy.context.scene
    old_objects = set(scene.objects)
    old_actions = set(bpy.data.actions)
    bpy_ops.import_asset(fetch_animal(species))
    imported = set(scene.objects) - old_objects
    source = next(o for o in imported if o.type == "ARMATURE")
    ad = source.animation_data
    tracks = {t.name.rsplit("|", 1)[-1]: t for t in ad.nla_tracks}
    requested = {name.lower() for name in clips or tracks}
    missing = requested - {name.lower() for name in tracks}
    result = []
    try:
        if missing:
            raise ValueError(f"Unknown clips for {species}: {', '.join(sorted(missing))}")
        sp = source.pose.bones
        tp = target.pose.bones
        if mapping is None:
            if set(tp.keys()) != set(sp.keys()):
                raise ValueError("Custom animal rig requires --animal-bone-map.")

            # On the original skeleton preserve the authored interpolation, scales
            # and IK channels exactly. No resampling is needed.
            def same_rest(name):
                a = target.matrix_world @ tp[name].bone.matrix_local
                b = source.matrix_world @ sp[name].bone.matrix_local
                return all(abs(a[i][j] - b[i][j]) < 1e-5 for i in range(4) for j in range(4))

            if all(same_rest(name) for name in tp.keys()):
                for name, track in tracks.items():
                    if name.lower() in requested:
                        strip = track.strips[0]
                        action = strip.action.copy()
                        action.name = "Animator3D_" + name
                        result.append((name, round(strip.frame_end - strip.frame_start), action))
                return result
            mapping = {b.name: b.name for b in target.data.bones}
        if not mapping or set(mapping) - set(tp.keys()) or set(mapping.values()) - set(sp.keys()):
            raise ValueError("Incompatible animal skeleton. Supply --animal-bone-map (target → source JSON).")
        # Every ancestor must be represented, so rotations can be solved in parent space.
        ordered = sorted((tp[n] for n in mapping), key=lambda b: len(b.parent_recursive))
        if any(b.parent and b.parent.name not in mapping for b in ordered):
            raise ValueError("The animal bone map must include ancestors of every mapped target bone.")
        sw, tw = source.matrix_world.copy(), target.matrix_world.copy()
        rest_s = {n: sw @ sp[n].bone.matrix_local for n in set(mapping.values())}
        rest_t = {b.name: tw @ b.bone.matrix_local for b in ordered}

        # Uniform scale from anatomical height; source/target files can use different units.
        def height(obj):
            pts = [(obj.matrix_world @ b.head_local).z for b in obj.data.bones]
            return max(pts) - min(pts)

        ratio = height(target) / max(1e-8, height(source))
        ad.action = None
        for track in tracks.values():
            track.mute = True
        dst_ad = target.animation_data_create()
        active = dst_ad.action
        mutes = [(t, t.mute) for t in dst_ad.nla_tracks]
        for t, _ in mutes:
            t.mute = True
        try:
            for name, track in tracks.items():
                if name.lower() not in requested:
                    continue
                strip = track.strips[0]
                begin, end = round(strip.frame_start), round(strip.frame_end)
                # glTF omits constant channels. Clear the previous take's unkeyed
                # transforms before evaluating this one (especially IK controls).
                for bone in sp:
                    bone.matrix_basis = Matrix.Identity(4)
                track.mute = False
                action = bpy.data.actions.new("Animator3D_" + name)
                dst_ad.action = action
                action.use_fake_user = True
                previous = {}
                for frame in range(begin, end + 1):
                    scene.frame_set(frame)
                    deltas = {}
                    for bone in ordered:
                        key = bone.name
                        n = mapping[key]
                        posed = sw @ sp[n].matrix
                        delta = posed.to_quaternion() @ rest_s[n].to_quaternion().inverted()
                        parent = deltas[bone.parent.name] if bone.parent else Quaternion()
                        basis = rest_t[key].to_quaternion()
                        local = basis.inverted() @ parent.inverted() @ delta @ basis
                        if key in previous:
                            local.make_compatible(previous[key])
                        previous[key] = local
                        deltas[key] = delta
                        bone.rotation_mode = "QUATERNION"
                        bone.rotation_quaternion = local
                        bone.keyframe_insert("rotation_quaternion", frame=frame - begin, group=key)
                        if not bone.parent:
                            offset = (posed.translation - rest_s[n].translation) * ratio
                            bone.location = rest_t[key].to_3x3().inverted() @ offset
                            bone.keyframe_insert("location", frame=frame - begin, group=key)
                        elif key == n:
                            # Joint translations are meaningful on native rigs, including IK controls.
                            vector = rest_s[n].to_3x3() @ sp[n].location
                            bone.location = rest_t[key].to_3x3().inverted() @ (vector * ratio)
                            bone.keyframe_insert("location", frame=frame - begin, group=key)
                    if foot_solver is not None:
                        bpy.context.view_layer.update()
                        foot_solver(source, ratio, frame - begin, name)
                result.append((name, end - begin, action))
                dst_ad.action = None
                track.mute = True
        finally:
            dst_ad.action = active
            for t, mute in mutes:
                t.mute = mute
            for bone in tp:
                bone.matrix_basis = Matrix.Identity(4)
    finally:
        for obj in imported:
            bpy.data.objects.remove(obj, do_unlink=True)
        for action in set(bpy.data.actions) - old_actions - {entry[2] for entry in result}:
            bpy.data.actions.remove(action)
    return result


def game_pack(target, species, mapping, clips, path: Path, draco: bool):
    import bpy

    results = bake(target, species, mapping, clips)
    ad = target.animation_data
    ad.action = None
    for name, _, action in results:
        name = "Animator3D_" + name
        for track in list(ad.nla_tracks):
            if track.name.rsplit("|", 1)[-1].removeprefix("Animator3D_") == name.removeprefix("Animator3D_"):
                ad.nla_tracks.remove(track)
        track = ad.nla_tracks.new()
        track.name = name
        track.strips.new(name, 0, action).extrapolation = "NOTHING"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".fbx":
        bpy_ops.export_fbx(path)
        return
    if path.suffix.lower() not in {".glb", ".gltf"}:
        raise ValueError(f"Unsupported output format: {path.suffix}")
    bpy.ops.export_scene.gltf(
        filepath=str(path.resolve()),
        export_format="GLTF_SEPARATE" if path.suffix.lower() == ".gltf" else "GLB",
        export_animation_mode="NLA_TRACKS",
        export_frame_range=False,
        export_tangents=True,
        export_draco_mesh_compression_enable=draco,
    )
