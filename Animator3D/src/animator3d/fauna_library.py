"""Transfere os clips da biblioteca Hyper3D para um GLB rigado do jogo.

O serviço do Hyper3D dá clips numerados (`canine_000007`) num esqueleto de 33
ossos. Este módulo leva-os a qualquer GLB com o mesmo esqueleto (por nome de
junta), com o corpo assente pela **malha real** (não por um proxy de patas), o
pescoço a esticar até ao chão quando o clip pasta e as marchas retimadas para
o padrão certo (`:walk`, `:trot`, `:gallop`...). Foi colhido no Vael
(`docs/WILDLIFE.md` → *Fauna nova do Hyper3D*) e é o mesmo código que publica a
fauna do jogo; o catálogo medido vive em `data/fauna/library.json`
(`animator3d fauna-sets`).

Só precisa de numpy; não abre o Blender. O alvo tem de ter o esqueleto do
Zcode (33 juntas: `Hips`, `Neck`, `LeftHindToeBase`…), que o Hyper3D e o
Meshy dão aos quadrúpedes; os 52 ossos dos peixes e do lagarto funcionam para
clips da mesma família (`--floating` para quem não toca o chão).
"""

import argparse
import json
import os
import struct
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
# Os ajudantes de GLB do `tools/glb_audit.py` do Vael, aqui dentro para o
# modulo nao depender de outro repositorio.
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def read_glb(path: Path) -> tuple[int, list[tuple[int, bytes]]]:
    data = path.read_bytes()
    if data[:4] != b"glTF":
        raise ValueError(f"{path}: nao e um GLB")
    version, _length = struct.unpack("<II", data[4:12])
    chunks: list[tuple[int, bytes]] = []
    off = 12
    while off + 8 <= len(data):
        clen, ctype = struct.unpack("<II", data[off : off + 8])
        chunks.append((ctype, data[off + 8 : off + 8 + clen]))
        off += 8 + clen
    return version, chunks


def write_glb(path: Path, version: int, chunks: list[tuple[int, bytes]]) -> None:
    out = []
    for ctype, payload in chunks:
        pad = (-len(payload)) % 4
        out.append(
            struct.pack("<II", len(payload) + pad, ctype)
            + payload
            + (b" " if ctype == JSON_CHUNK else b"\0") * pad
        )
    body = b"".join(out)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(struct.pack("<III", 0x46546C67, version, 12 + len(body)) + body)
    os.replace(tmp, path)


def parts(chunks: list[tuple[int, bytes]]) -> tuple[dict, bytes]:
    js = next(json.loads(c) for t, c in chunks if t == JSON_CHUNK)
    bin_ = next((c for t, c in chunks if t == BIN_CHUNK), b"")
    return js, bin_

IDENTITY = np.array([0.0, 0.0, 0.0, 1.0])
FEET = ("LeftFrontToeBase", "RightFrontToeBase", "LeftHindToeBase", "RightHindToeBase")
# How much of the hind leg the torso is thick: a lying animal touches the
# ground with the body, a hand's width below the hip.
TORSO = 0.4


def read_accessor(doc, binary, index):
    accessor = doc["accessors"][index]
    view = doc["bufferViews"][accessor["bufferView"]]
    width = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[accessor["type"]]
    assert accessor["componentType"] == 5126, accessor
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    data = np.frombuffer(binary, dtype="<f4", count=accessor["count"] * width, offset=start)
    return data.reshape(accessor["count"], width).astype(np.float64)


def add_curve(doc, binary, name, values, kind):
    data = np.asarray(values, dtype="<f4")
    binary.extend(b"\0" * (-len(binary) % 4))
    index = len(doc["accessors"])
    doc["accessors"].append(
        dict(
            name=name,
            bufferView=len(doc["bufferViews"]),
            type=kind,
            componentType=5126,
            count=len(data),
        )
    )
    doc["bufferViews"].append(dict(buffer=0, byteOffset=len(binary), byteLength=data.nbytes))
    binary.extend(data.tobytes())
    if kind == "SCALAR":
        doc["accessors"][index].update(min=[float(data.min())], max=[float(data.max())])
    return index


def multiply(a, b):
    """Hamilton product, scalar last; either side may be a single quaternion."""
    a, b = np.broadcast_arrays(np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64))
    ax, ay, az, aw = a.T
    bx, by, bz, bw = b.T
    return np.stack(
        (
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + ax * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz,
        ),
        axis=-1,
    )


def conjugate(q):
    q = np.asarray(q, dtype=np.float64)
    return q * np.array([-1.0, -1.0, -1.0, 1.0])


def unit(q):
    return q / np.linalg.norm(q, axis=-1, keepdims=True)


def amplify(delta, factor):
    """The same rotation about the same axis, by `factor` times the angle."""
    delta = unit(delta)
    delta = delta * np.where(delta[:, 3] < 0, -1.0, 1.0)[:, None]
    angle = 2 * np.arccos(np.clip(delta[:, 3], -1.0, 1.0))
    sine = np.sin(angle / 2)
    axis = np.divide(delta[:, :3], sine[:, None], out=np.zeros_like(delta[:, :3]), where=sine[:, None] > 1e-8)
    half = factor * angle / 2
    return np.concatenate((axis * np.sin(half)[:, None], np.cos(half)[:, None]), axis=1)


def quat_to_mat(q):
    """`(…, 4)` xyzw → `(…, 3, 3)`."""
    q = unit(np.asarray(q, dtype=np.float64))
    x, y, z, w = (q[..., i] for i in range(4))
    m = np.empty(q.shape[:-1] + (3, 3))
    m[..., 0, 0], m[..., 0, 1], m[..., 0, 2] = 1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)
    m[..., 1, 0], m[..., 1, 1], m[..., 1, 2] = 2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)
    m[..., 2, 0], m[..., 2, 1], m[..., 2, 2] = 2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)
    return m


def mat_to_quat(m):
    """`(…, 3, 3)` rotation → `(…, 4)` xyzw. Four candidates, each proportional
    to the quaternion when its own term is the largest; the largest wins."""
    m = np.asarray(m, dtype=np.float64)
    x, y, z = m[..., 2, 1] - m[..., 1, 2], m[..., 0, 2] - m[..., 2, 0], m[..., 1, 0] - m[..., 0, 1]
    a, b, c = m[..., 0, 0], m[..., 1, 1], m[..., 2, 2]
    candidates = np.stack(
        (
            np.stack((x, y, z, 1.0 + a + b + c), axis=-1),
            np.stack((1.0 + a - b - c, m[..., 0, 1] + m[..., 1, 0], m[..., 0, 2] + m[..., 2, 0], x), axis=-1),
            np.stack((m[..., 0, 1] + m[..., 1, 0], 1.0 - a + b - c, m[..., 1, 2] + m[..., 2, 1], y), axis=-1),
            np.stack((m[..., 0, 2] + m[..., 2, 0], m[..., 1, 2] + m[..., 2, 1], 1.0 - a - b + c, z), axis=-1),
        ),
        axis=-2,
    )
    lengths = np.linalg.norm(candidates, axis=-1)
    best = np.take_along_axis(candidates, lengths.argmax(axis=-1)[..., None, None].repeat(4, axis=-1), axis=-2)[..., 0, :]
    return unit(best)


def axis_rotation(axis, angle):
    """Rodrigues rotation matrices `(..., 3, 3)` of `angle` radians about the
    unit vectors `axis` (`(..., 3)`); `angle` broadcasts against its shape."""
    x, y, z = np.moveaxis(axis, -1, 0)
    cosine, sine = np.cos(angle), np.sin(angle)
    rest = 1.0 - cosine
    shape = np.broadcast_shapes(axis.shape[:-1], np.shape(angle))
    cosine, sine, rest = (np.broadcast_to(value, shape) for value in (cosine, sine, rest))
    x, y, z = (np.broadcast_to(value, shape) for value in (x, y, z))
    m = np.empty(shape + (3, 3))
    m[..., 0, 0], m[..., 0, 1], m[..., 0, 2] = cosine + x * x * rest, x * y * rest - z * sine, x * z * rest + y * sine
    m[..., 1, 0], m[..., 1, 1], m[..., 1, 2] = y * x * rest + z * sine, cosine + y * y * rest, y * z * rest - x * sine
    m[..., 2, 0], m[..., 2, 1], m[..., 2, 2] = z * x * rest - y * sine, z * y * rest + x * sine, cosine + z * z * rest
    return m


def continuity(q):
    """Neighbouring keys take the short arc (a quaternion and its negative are the same rotation)."""
    for i in range(1, len(q)):
        if q[i] @ q[i - 1] < 0:
            q[i] = -q[i]
    return q


COMPONENT = {5120: "<i1", 5121: "<u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}
# The neck, root of the neck outwards, what hangs from it, and the joints of
# the muzzle (the base of the neck is chest: it counts for the ground).
NECK = ("Neck", "Neck1", "Head")
HEAD = NECK + ("Jaw",)
MUZZLE_JOINTS = ("Neck1", "Head", "Jaw")
# The muzzle counts as on the ground below this, in hind-leg lengths.
# The neck bends by at most PITCH_MAX, in PITCH_STEP steps, to reach the floor
# or to stay above it; the base joint takes half, the head the last fifth.
REACH = 0.08
PITCH_MAX = 130.0
PITCH_STEP = 2.5
NECK_SHARE = {"Neck": 0.5, "Neck1": 0.8, "Head": 1.0, "Jaw": 1.0}
# Footfall patterns (`LF RF LH RH`, in cycles): what a walk, a trot and a
# gallop are. The library paces — both legs of a side together — where a deer
# should trot; `--gait` turns each leg's curves in time to the real pattern.
GAITS = {
    "walk": (0.0, 0.5, 0.75, 0.25),
    "trot": (0.0, 0.5, 0.5, 0.0),
    "gallop": (0.0, 0.15, 0.5, 0.65),
    "canter": (0.0, 0.3, 0.7, 0.0),
    "bound": (0.0, 0.0, 0.5, 0.5),
    "half-bound": (0.0, 0.3, 0.5, 0.5),
    "hop": (0.0, 0.0, 0.0, 0.0),
}
# The gaits that never leave the ground (a gallop, a bound and a hop keep
# their air).
PLANTED = ("walk", "trot")
LEGS = (
    ("LeftShoulder", "LeftArm", "LeftForeArm", "LeftFrontFoot", "LeftFrontToeBase"),
    ("RightShoulder", "RightArm", "RightForeArm", "RightFrontFoot", "RightFrontToeBase"),
    ("LeftUpLeg", "LeftLeg", "LeftHindFoot", "LeftHindToeBase"),
    ("RightUpLeg", "RightLeg", "RightHindFoot", "RightHindToeBase"),
)
# A clip is sampled on at least this many keys: the gallops come with three
# or four, and a gait is turned in time by whole samples.
MIN_SAMPLES = 48
# Vertices skinned per pose; the legs are always all of them.
BUDGET = 24000
LIMB, TORSO, MUZZLE = 0, 1, 2


CATALOGUE = Path(__file__).resolve().parent / "data" / "fauna" / "library.json"


def catalogue() -> dict:
    """O catálogo medido dos conjuntos (`data/fauna/library.json`)."""
    return json.loads(CATALOGUE.read_text())


def read_vertex_accessor(doc, binary, index):
    """Any accessor of a mesh — strided, integer, normalised — as float64."""
    accessor = doc["accessors"][index]
    view = doc["bufferViews"][accessor["bufferView"]]
    dtype = np.dtype(COMPONENT[accessor["componentType"]])
    width = WIDTH[accessor["type"]]
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    stride = view.get("byteStride", width * dtype.itemsize)
    data = np.ndarray(
        (accessor["count"], width), dtype=dtype, buffer=binary, offset=start, strides=(stride, dtype.itemsize)
    ).astype(np.float64)
    if accessor.get("normalized"):
        data /= np.iinfo(dtype).max
    return data


def meshed(doc):
    return any(
        "JOINTS_0" in primitive["attributes"] and doc["accessors"][primitive["attributes"]["POSITION"]]["count"]
        for mesh in doc["meshes"]
        for primitive in mesh["primitives"]
    )


class Skin:
    """The mesh of a rig and what it can touch: the lowest skinned vertex of
    the legs and the torso, and where the muzzle is."""

    def __init__(self, doc, binary, rig):
        positions, joints, weights = [], [], []
        for mesh in doc["meshes"]:
            for primitive in mesh["primitives"]:
                attrs = primitive["attributes"]
                if "JOINTS_0" not in attrs:
                    continue
                sets = 0
                while f"JOINTS_{sets}" in attrs:
                    joints.append(read_vertex_accessor(doc, binary, attrs[f"JOINTS_{sets}"]))
                    weights.append(read_vertex_accessor(doc, binary, attrs[f"WEIGHTS_{sets}"]))
                    sets += 1
                positions.append(read_vertex_accessor(doc, binary, attrs["POSITION"]))
        position = np.concatenate(positions)
        joints = np.concatenate(joints, axis=1).astype(np.int64)
        weights = np.concatenate(weights, axis=1)
        count = len(position)
        skin = doc["skins"][0]
        names = [doc["nodes"][j].get("name") for j in skin["joints"]]
        kind_of_joint = np.array(
            [LIMB if str(name).startswith(("Left", "Right")) else MUZZLE if name in MUZZLE_JOINTS else TORSO for name in names]
        )
        dominant = weights.argmax(axis=1)
        kind = kind_of_joint[joints[np.arange(count), dominant]]
        keep = kind == LIMB
        if count > BUDGET:
            keep |= np.arange(count) % max(2, round(count / BUDGET)) == 0
        else:
            keep[:] = True
        self.limbs = keep & (kind == LIMB)
        self.body = keep & (kind != MUZZLE)

        # Every (vertex, joint, weight) that moves a kept vertex, grouped by
        # the joint's node. `JOINTS_n` holds places in the skin's joint list.
        vertex, ordinal, weight = [], [], []
        for k in range(joints.shape[1]):
            use = keep & (weights[:, k] > 1e-4)
            vertex.append(np.nonzero(use)[0])
            ordinal.append(joints[use, k])
            weight.append(weights[use, k])
        vertex, ordinal, weight = (np.concatenate(part) for part in (vertex, ordinal, weight))
        inverse = read_vertex_accessor(doc, binary, skin["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)
        homogeneous = np.concatenate((position, np.ones((count, 1))), axis=1)
        node = np.asarray(skin["joints"])[ordinal]
        order = np.argsort(node, kind="stable")
        vertex, node, weight, ordinal = vertex[order], node[order], weight[order], ordinal[order]
        bind = np.einsum("vjk,vk->vj", inverse[ordinal], homogeneous[vertex])
        self.pairs = {}
        for single in np.unique(node):
            chosen = node == single
            self.pairs[int(single)] = (vertex[chosen], weight[chosen], bind[chosen])

        # The muzzle rides on two of its vertices: the chin (the lowest in
        # bind pose) and the nose (the farthest along the body), each in the
        # frame of its bone, like every skinned vertex.
        self.landmarks = []
        muzzle = np.nonzero(kind == MUZZLE)[0]
        if len(muzzle):
            bone = joints[muzzle, weights[muzzle].argmax(axis=1)]
            hips = rig.rest_world[rig.joints["Hips"]][:3, 3]
            axis = rig.rest_world[rig.joints["Head"]][:3, 3] - hips
            axis[1] = 0.0
            axis /= np.linalg.norm(axis) or 1.0
            local = position[muzzle] - hips
            for pick in (local[:, 1].argmin(), (local @ axis).argmax()):
                point = inverse[bone[pick]] @ np.append(position[muzzle[pick]], 1.0)
                self.landmarks.append((int(skin["joints"][bone[pick]]), point))

    def count_of(self, world):
        matrix = world[next(iter(self.pairs))]
        return matrix.shape[0] if np.ndim(matrix) == 3 else 1

    def lowest(self, world, group="body"):
        """Per sample, the y of the lowest skinned vertex of `group`."""
        selected = getattr(self, group)
        acc = np.zeros((self.count_of(world), len(selected)))
        for node, (vertex, weight, bind) in self.pairs.items():
            chosen = selected[vertex]
            if not chosen.any():
                continue
            matrix = np.asarray(world[node])
            if matrix.ndim == 2:
                matrix = matrix[None]
            y = np.einsum("pk,njk->npj", bind[chosen], matrix)[:, :, 1]
            acc[:, vertex[chosen]] += weight[chosen] * y
        return acc[:, selected].min(axis=1)

    @staticmethod
    def point_y(world, node, point):
        matrix = np.asarray(world[node])
        return matrix[:, 1, :] @ point if matrix.ndim == 3 else np.array([matrix[1] @ point])

    def head_low(self, world):
        """Per sample, the y of the lowest point of the muzzle."""
        if not self.landmarks:
            return np.full(self.count_of(world), np.inf)
        return np.min(np.stack([self.point_y(world, node, point) for node, point in self.landmarks]), axis=0)


class Rig:
    """The skin joints of a GLB with the Zcode skeleton, by name, the node
    tree above them (the root joint hangs from `Armature`) and, given the
    binary, the mesh that hangs on them."""

    def __init__(self, doc, binary=None):
        self.doc, self.binary = doc, binary
        self.nodes = doc["nodes"]
        self.parent = {}
        for index, node in enumerate(self.nodes):
            for child in node.get("children", []):
                self.parent[child] = index
        joints = doc["skins"][0]["joints"]
        self.joints = {self.nodes[j]["name"]: j for j in joints}
        assert len(self.joints) == len(joints), "repeated joint name"
        roots = [j for j in joints if self.parent.get(j) not in joints]
        assert len(roots) == 1, f"expected one root joint, got {roots}"
        self.root = self.nodes[roots[0]]["name"]
        for j in joints:
            node = self.nodes[j]
            # 1e-4: the exporter leaves ~1e-5 of float noise on every scale;
            # only a real scale (a rig fitted to another size) has to be refused.
            assert "matrix" not in node and np.allclose(node.get("scale", [1, 1, 1]), 1, atol=1e-4), node.get("name")
        # The order in which a parent always comes before its children.
        self.order = []
        stack = [i for i in range(len(self.nodes)) if i not in self.parent]
        while stack:
            i = stack.pop()
            self.order.append(i)
            stack.extend(self.nodes[i].get("children", []))
        self.rest_world = self.forward([self.local(i) for i in range(len(self.nodes))])
        self.skin = Skin(doc, binary, self) if binary is not None and meshed(doc) else None

    def local(self, i):
        """The rest matrix of node `i` in its parent."""
        node = self.nodes[i]
        matrix = np.eye(4)
        matrix[:3, :3] = quat_to_mat(np.array(node.get("rotation", IDENTITY)))
        matrix[:3, 3] = node.get("translation", [0.0, 0.0, 0.0])
        return matrix

    def forward(self, locals_):
        """World matrices of every node: `locals_[nó]` is a matrix, or one per sample."""
        world = [None] * len(self.nodes)
        for i in self.order:
            parent = self.parent.get(i)
            world[i] = locals_[i] if parent is None else world[parent] @ locals_[i]
        return world

    def rest_rotation(self, name):
        return np.asarray(self.nodes[self.joints[name]].get("rotation", IDENTITY), dtype=np.float64)

    def rest_translation(self, name):
        return np.asarray(self.nodes[self.joints[name]].get("translation", [0, 0, 0]), dtype=np.float64)

    def leg_length(self):
        """The chain under the left hip, hip to toe: a size proxy that ignores the ground."""
        node, total = self.joints["LeftUpLeg"], 0.0
        while True:
            children = [c for c in self.nodes[node].get("children", []) if c in self.joints.values()]
            if not children:
                return total
            total += float(np.linalg.norm(self.rest_world[children[0]][:3, 3] - self.rest_world[node][:3, 3]))
            node = children[0]

    def pose(self, curves, count):
        """World matrices of every node for `count` samples; `curves[nó]` is
        `{path: (amostras, k)}` and overrides the rest."""
        locals_ = []
        for i in range(len(self.nodes)):
            node = self.nodes[i]
            t = np.tile(np.array(node.get("translation", [0.0, 0.0, 0.0])), (count, 1))
            r = np.tile(np.array(node.get("rotation", IDENTITY)), (count, 1))
            for path, values in curves.get(i, {}).items():
                if path == "translation":
                    t = values
                elif path == "rotation":
                    r = values
                else:
                    raise AssertionError(path)
            matrix = np.zeros((count, 4, 4))
            matrix[:, :3, :3] = quat_to_mat(r)
            matrix[:, :3, 3] = t
            matrix[:, 3, 3] = 1.0
            locals_.append(matrix)
        return self.forward(locals_)

    def contact(self, world):
        """The joint proxy of the ground, for a rig without a mesh: the lowest
        toe, or the hip less the thickness of the torso."""
        lows = [self.height(world, name) for name in FEET if name in self.joints]
        lows.append(self.height(world, "Hips") - TORSO * self.leg_length())
        return np.min(np.stack(lows), axis=0)

    def height(self, world, name):
        """The y of a joint's origin per sample (one matrix or one per sample)."""
        matrix = world[self.joints[name]]
        return matrix[:, 1, 3] if matrix.ndim == 3 else matrix[None, 1, 3]

    def lowest(self, world):
        """How high the lowest point that can touch the ground is, per sample:
        the mesh's (legs and torso), or the proxy."""
        return self.skin.lowest(world) if self.skin else self.contact(world)

    def head_low(self, world):
        return self.skin.head_low(world) if self.skin else self.height(world, "Head")

    def lateral(self):
        """The unit vector from the right hip to the left hip, levelled."""
        axis = self.rest_world[self.joints["LeftUpLeg"]][:3, 3] - self.rest_world[self.joints["RightUpLeg"]][:3, 3]
        axis[1] = 0.0
        return axis / np.linalg.norm(axis)

    def chain_world(self, above, worlds):
        """World matrices of the neck and the jaw under their world rotations
        `worlds`, hanging from `above` (the animated world matrix of the
        neck's parent, one per sample)."""
        world, out = above, {}
        for name in HEAD:
            jt = self.joints[name]
            local = np.zeros((len(above), 4, 4))
            local[:, 3, 3] = 1.0
            local[:, :3, :3] = np.transpose(world[:, :3, :3], (0, 2, 1)) @ worlds[name]
            local[:, :3, 3] = self.rest_translation(name)
            world = world @ local
            out[jt] = world
        return out


def sample_channels(rig, animation):
    """Every channel of the animation on one time grid: `(times, {nó: {path: values}})`."""
    channels, longest, count = {}, 0.0, 2
    for channel in animation["channels"]:
        sampler = animation["samplers"][channel["sampler"]]
        keys = read_accessor(rig.doc, rig.binary, sampler["input"])[:, 0]
        values = read_accessor(rig.doc, rig.binary, sampler["output"])
        channels.setdefault(channel["target"]["node"], {})[channel["target"]["path"]] = (keys, values)
        longest = max(longest, float(keys[-1]))
        count = max(count, len(keys), MIN_SAMPLES)
    # A column, like the input accessors `read_accessor` returns.
    times = np.linspace(0.0, longest, count)[:, None]
    curves = {}
    for node, paths in channels.items():
        curves[node] = {}
        for path, (keys, values) in paths.items():
            phase = np.interp(times[:, 0], keys, np.arange(len(keys)))
            lo = np.floor(phase).astype(int)
            mix = (phase - lo)[:, None]
            curves[node][path] = values[lo] * (1 - mix) + values[np.minimum(lo + 1, len(keys) - 1)] * mix
    return times, curves


def swing_phases(rig, moved, times):
    """Where in the cycle each foot swings, in cycles from the left front
    (`LF RF LH RH`), and how high it lifts (in hind-leg lengths): the
    footfall pattern, as `art/fauna/gait_report.py` measures it."""
    turns = (times[:, 0] - times[0, 0]) / max(float(times[-1, 0] - times[0, 0]), 1e-9)
    phases, lifts = [], []
    for name in FEET:
        y = moved[rig.joints[name]][:, 1, 3]
        lift = y - y.min()
        lifts.append(float(lift.max() / rig.leg_length()))
        mean = (lift * np.exp(2j * np.pi * turns)).sum() / lift.sum() if lift.sum() > 1e-9 else 0j
        phases.append(float(np.angle(mean) / (2 * np.pi)) % 1.0)
    return [round(phase - phases[0], 4) % 1.0 for phase in phases], lifts


def retime_legs(rig, curves, count, gait):
    """Turn each leg's curves in time so the feet fall in the `gait` pattern.
    Only a looping cycle takes it: the curves are rolled on their own grid."""
    before, lifts = swing_phases(rig, rig.pose(curves, count), np.linspace(0.0, 1.0, count)[:, None])
    after = list(GAITS[gait])
    for leg, was, want, lift in zip(LEGS, before, after, lifts):
        if lift < 0.02:
            continue  # a foot that never leaves the ground has no phase to turn
        shift = (want - was + 0.5) % 1.0 - 0.5
        steps = int(round(shift * (count - 1)))
        for name in leg:
            node = rig.joints.get(name)
            if node in curves:
                for values in curves[node].values():
                    values[...] = np.roll(values, steps, axis=0)
    return before


def local_rotations(target, worlds):
    """The local rotation of every target joint under its world rotation
    `worlds`, parents first."""
    rotation, world_rotation = {}, {}
    for jt in target.order:
        name = target.nodes[jt].get("name")
        if name not in target.joints:
            continue
        parent = target.parent.get(jt)
        above = world_rotation.get(target.nodes[parent].get("name")) if parent is not None else None
        if above is None:
            above = np.broadcast_to(target.rest_world[parent][:3, :3], (len(worlds[name]), 3, 3))
        world_rotation[name] = worlds[name]
        rotation[name] = continuity(mat_to_quat(np.transpose(above, (0, 2, 1)) @ worlds[name]))
    return rotation


def retarget(source, target, animation, scale, gain=None, fit_head=True, gait=None, grounded=True):
    """Channels of `animation` (of the source rig) on the target's rest pose, as
    `append_animation` writes them: `(joint, path, times, values, static)`; and
    what was fitted to the animal, as a short note."""
    times, curves = sample_channels(source, animation)
    count = len(times)
    notes = []
    if gait:
        was = retime_legs(source, curves, count, gait)
        notes.append(f"gait {gait} (was {' '.join(f'{p:.2f}' for p in was)})")
    moved = source.pose(curves, count)
    names = list(target.joints)
    assert set(names) <= set(source.joints), sorted(set(names) - set(source.joints))

    # 1. What each joint does in the world, relative to the source's own rest.
    amplitude, deltas = 0.0, {}
    for name in names:
        js = source.joints[name]
        swing = mat_to_quat(moved[js][:, :3, :3] @ source.rest_world[js][:3, :3].T)
        if gain and name in gain:
            swing = amplify(swing, gain[name])
        deltas[name] = continuity(unit(swing))
        amplitude = max(amplitude, float(np.max(2 * np.arccos(np.clip(np.abs(swing[:, 3]), 0, 1)))))

    # 2. The same swing on the target's rest, parents first, back to local axes.
    worlds = {name: quat_to_mat(deltas[name]) @ target.rest_world[target.joints[name]][:3, :3] for name in names}
    rotation = local_rotations(target, worlds)
    on_rest = target.pose({target.joints[name]: {"rotation": rotation[name]} for name in names}, count)

    # 3. The root follows the ground (the translation channels are set here);
    #    a fish or a bird keeps its own rise and fall.
    rest_root = target.rest_translation(target.root)
    if grounded:
        ref_source = source.lowest(moved)
        ground_source = float(ref_source.min())
        if gait in PLANTED:
            # A walk and a trot always have a foot on the ground: the library
            # clips let the feet hover between footfalls.
            ref_source = np.full_like(ref_source, ground_source)
        rest_contact = float(target.lowest(target.rest_world).min())
        lift = rest_contact + scale * (ref_source - ground_source) - target.lowest(on_rest)
        height = rest_root[1] + lift
    else:
        height = moved[source.joints[source.root]][:, 1, 3]

    # 4. The neck reaches as far as the source's, and never under the floor.
    if grounded and fit_head and not (gain and set(gain) & set(NECK)) and source.skin and target.skin and all(n in names for n in NECK):
        reach = (source.head_low(moved) - ground_source) / source.leg_length()
        floor = rest_contact + 0.01 * target.leg_length()
        parent = target.parent[target.joints["Neck"]]
        above = on_rest[parent].copy()
        above[:, 1, 3] += lift
        # The body's lateral axis where it is now, and a pitch about it.
        axis = (above[:, :3, :3] @ target.rest_world[parent][:3, :3].T) @ target.lateral()
        angles = np.radians(np.arange(0.0, PITCH_MAX + PITCH_STEP / 2, PITCH_STEP))

        def muzzle(turns, sign):
            """The muzzle's y under a pitch of `turns` (degrees per sample or
            one for all) towards `sign` (+1 or -1)."""
            pitched = dict(worlds)
            for name in HEAD:
                if name in pitched:
                    pitched[name] = axis_rotation(axis, sign * np.radians(turns) * NECK_SHARE[name]) @ worlds[name]
            return target.skin.head_low(target.chain_world(above, pitched))

        # The way down is whichever sign lowers the muzzle.
        sign = np.where(muzzle(10.0, 1.0) <= muzzle(10.0, -1.0), 1.0, -1.0)
        down = np.stack([muzzle(angle, sign) for angle in angles])
        steps = np.arange(len(angles))
        low = np.where(down <= floor + 0.02 * target.leg_length(), steps[:, None], len(angles)).min(axis=0)
        high = np.where(down >= floor, steps[:, None], -1).max(axis=0)
        turn = np.where(reach < REACH, np.minimum(low, np.maximum(high, 0)), 0)
        # Under the floor without any pitch: raise it until it is not.
        up = np.stack([muzzle(angle, -sign) for angle in angles])
        back = np.where(up >= floor, steps[:, None], len(angles) - 1).min(axis=0)
        turn = np.where((turn == 0) & (down[0] < floor), -back, turn)
        degrees = angles[np.abs(turn)] * np.sign(turn)
        if np.any(degrees):
            for name in HEAD:
                if name in worlds:
                    worlds[name] = axis_rotation(axis, np.radians(degrees) * NECK_SHARE[name]) @ worlds[name]
            rotation = local_rotations(target, worlds)
            notes.append(f"neck {degrees.min():.0f}..{degrees.max():.0f}°")

    root_translation = np.tile(rest_root, (count, 1))
    root_translation[:, 1] = height

    out = []
    for name in names:
        out.append((name, "rotation", times, rotation[name], bool(np.allclose(rotation[name], rotation[name][0], atol=1e-6))))
        if name == target.root:
            values = root_translation
        else:
            values = np.repeat(target.rest_translation(name)[None], count, axis=0)
        out.append((name, "translation", times, values, bool(np.allclose(values, values[0], atol=1e-6))))
    return out, amplitude, ", ".join(notes)


def append_animation(doc, binary, target, channels, new):
    """Write `channels` (as `retarget` returns them) as a new animation `new`."""
    animation = dict(name=new, channels=[], samplers=[])
    for joint, path, times, values, static in channels:
        if static:
            # Two equal keys: the game blends a constant channel like any other.
            keys, curve = times[[0, -1]], np.repeat(values[:1], 2, axis=0)
        else:
            keys, curve = times, values
        time_index = add_curve(doc, binary, f"{new}/{joint}/{path}/time", keys[:, 0], "SCALAR")
        value_index = add_curve(doc, binary, f"{new}/{joint}/{path}", curve, "VEC4" if path == "rotation" else "VEC3")
        animation["samplers"].append(dict(input=time_index, output=value_index))
        animation["channels"].append(
            dict(sampler=len(animation["samplers"]) - 1, target=dict(node=target.joints[joint], path=path))
        )
    doc.setdefault("animations", []).append(animation)
    return float(times[-1, 0])


def split_gait(new):
    """`Name` or `Name:walk` → `(Name, gait or None)`."""
    name, _, gait = new.partition(":")
    assert not gait or gait in GAITS, gait
    return name, gait or None


def import_clips(source_path, target_path, output_path, clips, scale=None, gain=None, fit_head=True, replace=False, grounded=True):
    version, chunks = read_glb(Path(source_path))
    source_doc, source_binary = parts(chunks)
    source = Rig(source_doc, source_binary)
    version_t, chunks_t = read_glb(Path(target_path))
    doc, binary = parts(chunks_t)
    buf = bytearray(binary)
    target = Rig(doc, binary)
    missing = sorted(set(source.joints) - set(target.joints))
    assert not missing, f"target lacks joints {missing}"
    if scale is None:
        scale = target.leg_length() / source.leg_length()
    source_animations = {a["name"]: a for a in source_doc.get("animations", [])}
    if clips == ["all"]:
        clips = list(source_animations)
    new_names = {split_gait(spec.partition("=")[2] or spec.partition("=")[0])[0] for spec in clips}
    if replace:
        doc["animations"] = [a for a in doc.get("animations", []) if a["name"] not in new_names]
    existing = {a["name"] for a in doc.get("animations", [])}
    for spec in clips:
        name, _, new = spec.partition("=")
        new, gait = split_gait(new or name)
        assert name in source_animations, f"{source_path.name}: missing clip {name}"
        assert new not in existing, f"{target_path.name}: clip {new} already exists"
        channels, amplitude, fitted = retarget(source, target, source_animations[name], scale, gain, fit_head, gait, grounded)
        seconds = append_animation(doc, buf, target, channels, new)
        existing.add(new)
        print(f"{name} -> {new}: {seconds:.2f}s, largest joint swing {np.degrees(amplitude):.0f}°, scale {scale:.2f}{', ' + fitted if fitted else ''}")
    doc["buffers"][0]["byteLength"] = len(buf)
    write_glb(
        Path(output_path),
        version_t,
        [(JSON_CHUNK, json.dumps(doc, separators=(",", ":")).encode()), (BIN_CHUNK, bytes(buf))],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--clips", required=True, help="comma separated name[=new[:gait]], or `all`")
    parser.add_argument("--scale", type=float, help="air and crouch scale (default: hind-leg ratio)")
    parser.add_argument("--gain", default="", help="Neck=2.2,Neck1=2.2: multiplies the swing of named joints")
    parser.add_argument("--no-fit-head", action="store_true", help="leave the neck exactly as the source swings it")
    parser.add_argument("--replace", action="store_true", help="swap the clips that already exist by name")
    parser.add_argument("--floating", action="store_true", help="nothing touches the ground (a fish, a bird)")
    args = parser.parse_args()
    gain = dict((joint, float(k)) for joint, _, k in (item.partition("=") for item in args.gain.split(",") if item))
    import_clips(
        args.source, args.target, args.output, args.clips.split(","), args.scale, gain or None,
        not args.no_fit_head, args.replace, not args.floating,
    )
