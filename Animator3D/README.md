# Animator3D — 3D Animation & Game-Pack

**Language:** English · [Português (`README_PT.md`)](README_PT.md)

Procedural animation CLI powered by the [Blender Python API](https://docs.blender.org/api/current/) (`bpy 5.2 LTS`).
Generates keyed animation clips for rigged GLB models — walk cycles, combat, flight, idle, and more —
then exports a single animated GLB ready for game engines. Designed as the **final stage** after
[Rigging3D](../Rigging3D/) in the AiGameKit asset pipeline.

## Overview

| Feature | Details |
|---------|---------|
| **Input** | Rigged GLB (from Rigging3D / SkinTokens) |
| **Output** | Animated GLB with embedded named clips (NLA actions) |
| **Runtime** | Blender 5.2 LTS embedded via `bpy>=5.2.0` (headless, no GUI) |
| **Python** | 3.13+ (required by `bpy 5.2` PyPI wheels) |
| **GPU** | Not required for animation; only needed for upstream tools (Text3D, Paint3D) |
| **Entry point** | `animator3d` (CLI) or `python -m animator3d` |

Animator3D classifies armature bones automatically (legs, wings, tail, neck, spine, arms, head) and
applies procedural keyframes matched to each chain. Bones are renamed from chain analysis via
`rename_bones_from_chains` before animation, so it works with arbitrary rigs — Mixamo, SkinTokens,
Auto-Rig Pro, etc.

## Installation

### Monorepo (recommended)

```bash
# From the AiGameKit repo root:
./install.sh animator3d
# Equivalent: python3 -m aigamekit_shared.installer.unified animator3d
```

### Manual / development

```bash
# Install Shared first (required dependency):
cd Shared && pip install -e .

# Then Animator3D with dev dependencies:
cd Animator3D
python3.13 -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

**Requirements:** Python 3.13, `bpy>=5.2.0` (Blender 5.2 LTS wheel), `aigamekit-shared`, `click`,
`rich`, `rich-click`. On Linux, `libmeshoptimizer-dev` enables native GLTF meshopt export.

## Commands

All commands share the `animator3d` entry point. Run `animator3d --help` or
`animator3d <command> --help` for usage.

### `animator3d game-pack`

Generate all animation clips for a preset in one command. This is the primary command used by
[GameAssets](../GameAssets/) batch processing.

**Humanoid path:** retarget from the Quaternius Universal Animation Library (CC0),
not the procedural clip list below. Requires `aigamekit-shared` editable in the
Animator3D venv (Quaternius lock + fetch). Inventory + bone maps:
[`docs/quaternius_inventory.md`](../docs/quaternius_inventory.md). Pivot / axis
pitfalls (feet OK at rest → waist when a clip plays):
[`docs/findings/ANIMATOR_RETARGET_FINDINGS.md`](../docs/findings/ANIMATOR_RETARGET_FINDINGS.md).

**Motion3D path:** text-to-motion (SprongMotion, 22 joints) builds a source GLB
and calls `retarget_animation` with profile `sprong22` (`data/retarget/sprong22.yaml`).
The legacy `hml22` profile is still shipped for HumanML3D sources. Happy path
is `motion3d apply-rigged` — see [`Motion3D/README.md`](../Motion3D/README.md) and
[`docs/findings/MOTION3D_FINDINGS.md`](../docs/findings/MOTION3D_FINDINGS.md).

**Root bone policy:** `ensure_feet_root_bone` creates a static `root` at the feet.
Never retarget Quaternius `root` rotation (±90° Y↔Z tips the hierarchy on play).
Only `pelvis` gets location (gait bob).

```bash
# Humanoid — Quaternius retarget (idle/walk/run/… from profile + --clips):
animator3d game-pack rigged.glb animated.glb --preset humanoid

# Dragon — procedural preset clips:
animator3d game-pack dragon.glb dragon_anim.glb --preset creature

# Flying beast — procedural preset clips:
animator3d game-pack griffin.glb griffin_anim.glb --preset flying

# Only specific clips from a preset / Quaternius profile:
animator3d game-pack hero.glb hero_anim.glb --preset humanoid --clips walk,run,jump

# With Draco compression for smaller file size:
animator3d game-pack hero.glb hero_anim.glb --preset humanoid --draco
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `INPUT` | path | **required** | Input rigged GLB path |
| `OUTPUT` | path | **required** | Output animated GLB path |
| `--preset` | choice | `humanoid` | Preset: `humanoid`, `creature`, `quadruped`, `flying`, `avian`, `butterfly`, `aquatic` |
| `--clips` | str | (all) | Filter clips by comma-separated names (e.g. `walk,run`) |
| `--anim-pack` | str | `quaternius` | Retarget pack(s): `quaternius`, `quaternius2`, `villager`, `both`, `all`, or a comma list (order defines replacements, e.g. `both,villager`) |
| `--force-preset` | flag | `false` | Skip auto-detect (humanoid→creature) |
| `--procedural` | flag | `false` | Force procedural clips even for humanoids |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

**Preset clip lists** (procedural path — creatures / `--procedural` / Quaternius fallback):

| Preset | Clips Generated |
|--------|----------------|
| `humanoid` (procedural fallback) | breathe-idle, walk, run, jump, fall, hit (grounded recoil), … |
| `creature` | breathe-idle, walk, attack, roar |
| `flying` | breathe-idle, hover, soar, dive, land |
| `quadruped` | breathe-idle, walk, run, jump, stalk, graze, watch, listen (four ground-contact limbs and a neck chain) |
| `avian` | perch, hover, soar, land (shoulder stroke and weighted mid-wing flex) |
| `butterfly` | hover, soar (independent forewings and hindwings) |
| `aquatic` | swim-idle, swim (looping lateral tail beats) |

Quaternius clean names for humanoids: run `animator3d list-animations` (see
[Utility Commands](#animator3d-list-animations)) — no need to read the YAML by
hand (`idle`, `walk`, `run`, `jump`, `attack`, `hit`, `death`, …).

**Villager pack** (`--anim-pack villager`): [Kevin Iglesias' Human Villager
Animations FREE](https://kevdev.itch.io/human-villager-animations-free) — jobs
and crafting: `plow`/`fish`/`fishfight`/`gather`/`hammer`/`mineground`/`minewall`
(+ start/stop/left/right variants, see the catalog). Ships as one FBX per clip
(male/female); the retarget imports each file and discards it. Free but **EULA
licensed** (not CC0). Female variant: `--profile villager-f` on
`retarget-batch`/`list-animations`.

### `animator3d fauna-clips` — the Hyper3D animal library

The Hyper3D service ships numbered clip sets harvested into the Vael repo
(`Vael/art/fauna/mcp/hyper3d/library/**/base_basic_pbr.glb`): canine (dog),
rodentia (rat), heavyhooved (boar/bear), leanhooved (deer), bird (raven),
fish and lizard, 149 clips in total, labelled and measured in
`src/animator3d/data/fauna/library.json`: footfall phases, leg lift and body
height (`facts`, 33-bone rigs) and the body relative to its rest pose on any
skeleton (`body`: pitch, roll, yaw and how far the root climbs — the only
number on the 52-bone fish and lizard rigs). Check `body` before naming a
clip: by eye a fish rolling on its side passes for one rising, and a nose-up
lunge for a dive. The
`fauna-clips` command transfers clips from one of those sets onto any rigged
GLB with the same skeleton (joints matched by name):

```bash
# the catalogue, labels and measured gait phases
animator3d fauna-sets --clips
animator3d fauna-sets --family fish --json-out

# deer clips onto a new deer model (target = pool GLB with the 33-bone rig)
animator3d fauna-clips \
    Vael/art/fauna/mcp/hyper3d/library/leanhooved-10-19/base_basic_pbr.glb \
    new_deer_lod0.glb new_deer_anim.glb \
    --clips leanhooved_000015=Walk:walk,leanhooved_000017=Trot:trot,leanhooved_000005=Run:gallop \
    --replace

# a fish: nothing touches the ground and the clip keeps its own rise/fall
animator3d fauna-clips library/fish-10-19/base_basic_pbr.glb \
    trout.glb trout_anim.glb --clips fish_000004=Swim,fish_000012=Dart --floating
```

`name=New[:gait]` names the clip (default: the source id) and `:gait`
(`walk`, `trot`, `gallop`, `canter`, `bound`, `half-bound`, `hop`) rolls each
leg's curves in time to that footfall pattern — the library's paces become
real walks and trots. The body is kept on the floor through the **real mesh**
(lowest skinned vertex), not a joint proxy, so lying, rolling and dying clips
land correctly, and the neck pitches up to 130° when the source's muzzle is
near the ground (grazing). Needs only numpy; the clips keep the source timing.
The full recipe with the Vael publish/ladder steps lives in
`Vael/docs/WILDLIFE.md` (→ *Fauna nova do Hyper3D*).


---

### Humanoid Animations

#### `animator3d walk INPUT OUTPUT`

Walk cycle with alternating leg movement, trunk sway, and tail counter-swing.

```bash
animator3d walk rigged.glb animated.glb
animator3d walk rigged.glb animated.glb --frames 60 --cycles 3.0 --leg-amp 0.18
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `48` | Total animation frames |
| `--cycles` | float | `2.0` | Walk cycles within the frame range |
| `--leg-amp` | float | `0.14` | Leg swing amplitude (radians) |
| `--clip-name` | str | `Animator3D_Walk` | Custom clip name (max 64 chars) |
| `--append/--no-append` | flag | `true` | Keep existing clips and append (`--no-append` clears first) |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d run INPUT OUTPUT`

Run cycle — faster cadence, larger amplitude, arm counter-swing.

```bash
animator3d run rigged.glb animated.glb --frames 24 --leg-amp 0.30
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `36` | Total animation frames |
| `--cycles` | float | `2.0` | Run cycles within the frame range |
| `--leg-amp` | float | `0.22` | Leg swing amplitude (radians) |
| `--clip-name` | str | `Animator3D_Run` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d jump INPUT OUTPUT`

Non-looping jump: crouch → extend → airborne → land.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `36` | Total animation frames |
| `--clip-name` | str | `Animator3D_Jump` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d fall INPUT OUTPUT`

Non-looping fall: arms open, wind sway.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `24` | Total animation frames |
| `--clip-name` | str | `Animator3D_Fall` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d attack INPUT OUTPUT`

Strike / bite animation: torso and neck lunge forward, wings sweep, tail counterbalance. Legs stay
planted.

```bash
animator3d attack dragon.glb dragon_anim.glb --frames 72 --strikes 3
animator3d attack dragon.glb dragon_anim.glb --wing-amp 0.80 --neck-amp 0.70
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `72` | Total animation frames |
| `--strikes` | int | `1` | Number of strikes per clip |
| `--wing-amp` | float | `0.62` | Wing sweep amplitude (radians) |
| `--neck-amp` | float | `0.55` | Neck / bite amplitude (radians) |
| `--tail-amp` | float | `0.42` | Tail counterbalance amplitude (radians) |
| `--clip-name` | str | `Animator3D_Attack` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d wave-idle INPUT OUTPUT`

Test oscillation animation on a single bone. Useful for verifying rig connectivity.

```bash
animator3d wave-idle rigged.glb animated.glb --bone mixamorig:Spine
animator3d wave-idle rigged.glb animated.glb --frames 90 --clip-name TestOscillation
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `60` | Total animation frames |
| `--bone` | str | (auto) | Target bone name (auto-detects if omitted) |
| `--clip-name` | str | `Animator3D_WaveIdle` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d breathe-idle INPUT OUTPUT`

Multi-bone idle animation: breathing (spine/chest), wing micro-movement, tail sway, neck drift.
Automatically classifies bones and applies appropriate motion to each chain.

```bash
animator3d breathe-idle dragon.glb dragon_anim.glb --frames 120
animator3d breathe-idle dragon.glb dragon_anim.glb --wing-amp 0.40 --tail-amp 0.25 --neck-amp 0.20
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `120` | Total animation frames |
| `--cycles` | float | `2.0` | Breathing cycles within the frame range |
| `--wing-amp` | float | `0.25` | Wing micro-movement amplitude (radians) |
| `--tail-amp` | float | `0.15` | Tail sway amplitude (radians) |
| `--neck-amp` | float | `0.10` | Neck drift amplitude (radians) |
| `--clip-name` | str | `Animator3D_BreatheIdle` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

---

### Creature / Flying Animations

#### `animator3d hover INPUT OUTPUT`

Fast wing flap while hovering in place. Trunk stays stable.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `60` | Total animation frames |
| `--cycles` | float | `3.5` | Wing flap cycles |
| `--wing-amp` | float | `0.38` | Wing flap amplitude (radians) |
| `--clip-name` | str | `Animator3D_Hover` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d soar INPUT OUTPUT`

Majestic soaring with slow, wide wing beats and tail steering.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `90` | Total animation frames |
| `--cycles` | float | `1.5` | Wing beat cycles |
| `--clip-name` | str | `Animator3D_Soar` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d dive INPUT OUTPUT`

Dive attack: wings fold, rapid descent, sharp impact.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `48` | Total animation frames |
| `--clip-name` | str | `Animator3D_DiveAttack` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d fire INPUT OUTPUT`

Fire breath: chest expands, neck lunges forward, powerful burst bursts.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `64` | Total animation frames |
| `--bursts` | int | `2` | Number of fire bursts |
| `--clip-name` | str | `Animator3D_FireBreath` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d land INPUT OUTPUT`

Majestic landing: controlled descent, aerodynamic braking, gentle impact.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `80` | Total animation frames |
| `--clip-name` | str | `Animator3D_Land` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

#### `animator3d roar INPUT OUTPUT`

Victory roar: chest inflated, head raised, majestic pose.

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--frames` | int | `96` | Total animation frames |
| `--clip-name` | str | `Animator3D_VictoryRoar` | Custom clip name |
| `--append/--no-append` | flag | `true` | Append to existing clips |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

---

### Utility Commands

#### `animator3d check`

Verify the `bpy` runtime is functional. Prints Blender version and scene FPS.

```bash
animator3d check
```

#### `animator3d inspect INPUT`

Import a GLB/GLTF/FBX and list armatures, bone sample, and actions.

```bash
animator3d inspect rigged.glb
animator3d inspect rigged.glb --json-out
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `INPUT` | path | **required** | GLB/GLTF/FBX to inspect |
| `--json-out` | flag | `false` | Output as JSON to stdout |

#### `animator3d list-clips INPUT`

List animation clips (NLA actions) as JSON — useful for pipeline scripts.

```bash
animator3d list-clips animated.glb
```

#### `animator3d list-animations`

List the animation catalog available for generation: the Quaternius Universal
Animation Library packs used by `game-pack` / `retarget-batch` — UAL1
(`quaternius-hero` profile), UAL2 (`quaternius2`), or both merged (UAL2 keys
replace UAL1 on collision, same semantics as `--anim-pack both`). Light read of
the retarget YAML profiles only: no `bpy`, no GPU, no download. Clean names are
what you pass to `--clips` and what the engine looks up in the GLB.

```bash
# Full catalog, grouped by section, with source track + pack:
animator3d list-animations

# Only one pack:
animator3d list-animations --pack quaternius2

# Any retarget profile (name or YAML path):
animator3d list-animations --profile hml22

# Machine-readable:
animator3d list-animations --json
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--pack` | choice | `both` | Catalog: `quaternius` (UAL1), `quaternius2` (UAL2), `both` |
| `--profile` | str | (none) | List a specific profile (name in `data/retarget/` or YAML path) instead of `--pack` |
| `--json` | flag | `false` | Output as JSON to stdout |

#### `animator3d export INPUT OUTPUT`

Re-export a GLB (import/export roundtrip). Useful for validation.

```bash
animator3d export rigged.glb copy.glb
animator3d export rigged.glb compressed.glb --draco
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `INPUT` | path | **required** | Input file path |
| `OUTPUT` | path | **required** | Output file path |
| `--draco/--no-draco` | flag | `false` | Draco mesh compression |

---

### Debug Commands

#### `animator3d screenshot INPUT`

Generate multi-angle PNG screenshots of a 3D model. Designed for AI-agent debugging pipelines.

```bash
# Default 4 views, workbench renderer:
animator3d screenshot model.glb -o screenshots/

# Specific frames for animation review:
animator3d screenshot animated.glb -o frames/ --frame-list 1,24,48,72

# High-res EEVEE with bone wireframes:
animator3d screenshot rigged.glb -o debug/ --engine eevee --show-bones -r 1024
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `INPUT` | path | **required** | GLB to render |
| `-o, --output-dir` | path | `<input>_debug/` | Output directory |
| `--views` | str | `front,three_quarter,right,back` | Comma-separated view names |
| `-r, --resolution` | int | `512` | Render resolution (px) |
| `--show-bones` | flag | `false` | Show armature wireframe overlay |
| `--frame` | int | (all) | Render a single frame |
| `--frame-list` | str | (all) | Comma-separated frame numbers (e.g. `1,24,48`) |
| `--engine` | choice | `workbench` | Render engine: `workbench` or `eevee` |
| `--ortho` | flag | `false` | Orthographic camera |
| `--no-transparent-film` | flag | `false` | Opaque background (disable alpha) |

#### `animator3d inspect-rig INPUT`

Inspect rig with bone wireframe overlays and optional vertex weight heatmap.

```bash
animator3d inspect-rig rigged.glb -o rig_debug/
animator3d inspect-rig rigged.glb -o rig_debug/ --show-weights "mixamorig:Spine"
```

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `INPUT` | path | **required** | GLB to inspect |
| `-o, --output-dir` | path | `<input>_debug/` | Output directory |
| `--show-weights` | str | (off) | Bone name for vertex weight heatmap |
| `--views` | str | `front,three_quarter,right,back` | Comma-separated view names |
| `-r, --resolution` | int | `512` | Render resolution (px) |
| `--engine` | choice | `workbench` | Render engine: `workbench` or `eevee` |
| `--ortho` | flag | `false` | Orthographic camera |
| `--no-transparent-film` | flag | `false` | Opaque background |

---

### Common Animation Flags

All animation commands share these flags:

| Flag | Type | Default | Description |
|------|------|---------|-------------|
| `--draco/--no-draco` | flag | `false` | Apply Draco mesh compression on export |
| `--append/--no-append` | flag | `true` | Append clip to existing actions (`--no-append` clears all first) |
| `--clip-name` | str | auto | Override the default clip name (max 64 characters) |
| `--frames` | int | varies | Total number of animation frames |

**Append behavior:** By default (`--append`), new clips are added to any existing NLA tracks in the
GLB. Use `--no-append` to clear all existing animations before writing the new clip (useful for
single-clip exports).

---

## Quality Presets

Animator3D supports quality presets via the shared [QualityEngine](../Shared/). Pass `--quality`
to control frame counts and animation fidelity:

```bash
animator3d game-pack rigged.glb animated.glb --preset humanoid --quality high
```

| Tier | Effect |
|------|--------|
| `fast` | Fewer frames, shorter clips |
| `low` | Reduced frame counts |
| `medium` | Default frame counts |
| `high` | More frames, smoother motion |
| `highest` | Maximum frames, finest detail |

See [`docs/superpowers/specs/2026-04-30-quality-presets-design.md`](../docs/superpowers/specs/2026-04-30-quality-presets-design.md)
for full specification.

---

## Environment Variables

| Variable | Description |
|----------|-------------|
| `ANIMATOR3D_BIN` | Override the `animator3d` binary path (used by GameAssets and other upstream tools) |

---

## Output Layout

Animator3D produces a **single animated GLB** containing all generated clips as named NLA actions.
Each clip is stored as a separate action accessible by game engines via the glTF animation array.

```text
animated_hero.glb
├── Mesh (armature-skinned)
├── Armature
│   └── Bones (with keyframe data)
└── Animations
    ├── Animator3D_BreatheIdle  (frame 1–72)
    ├── Animator3D_Walk         (frame 1–48)
    ├── Animator3D_Run          (frame 1–36)
    ├── Animator3D_Jump         (frame 1–36)
    └── Animator3D_Fall         (frame 1–24)
```

Clip names follow the `Animator3D_<Type>` convention unless overridden with `--clip-name`. The
`list-clips` command outputs the exact clip names and frame ranges:

```bash
animator3d list-clips animated.glb
```

---

## Pipeline Integration

Animator3D is the **final animation stage** in the AiGameKit asset pipeline:

```text
Text3D (mesh) → Paint3D (texture) → Rigging3D (armature) → Animator3D (clips) → engine (Vael)
```

1. **Rigging3D** produces a rigged GLB with armature and bones.
2. **Animator3D** takes the rigged GLB and generates procedural animation clips.
3. The **animated GLB** is the preferred deliverable: it becomes LOD0 and is what
   the engine handoff (`gameassets handoff`) picks first.

### GameAssets batch integration

[GameAssets](../GameAssets/) calls `animator3d game-pack` automatically when animation is enabled.
The manifest `animate` column and `game.yaml` profile blocks control which preset and clips are
generated. Use `--no-animate` in GameAssets to skip this stage.

### AiGameKitLab debugging

Use [AiGameKitLab](../AiGameKitLab/) to verify animation quality:

```bash
aigamekit-lab debug screenshot animated.glb -o review/
aigamekit-lab debug inspect animated.glb
```

---

## Development

### Setup

```bash
cd Animator3D
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### Running tests

```bash
pytest tests
```

### Linting and formatting

```bash
ruff check .                # Lint
ruff check . --fix          # Auto-fix lint issues
ruff format .               # Format
ruff format --check .       # Check formatting without writing
```

### Key source files

| File | Description |
|------|-------------|
| `src/animator3d/cli.py` | Click CLI — all commands and flags |
| `src/animator3d/cli_rich.py` | Rich-enhanced Click setup |
| `src/animator3d/bpy_ops.py` | Blender Python operations (import, export, keyframes) |
| `src/animator3d/debug_render.py` | Screenshot and weight-heatmap rendering |
| `src/animator3d/__main__.py` | `python -m animator3d` support |

### Python module usage

Animator3D can also be used as a Python module:

```python
from animator3d import bpy_ops

bpy_ops.clear_scene()
bpy_ops.import_asset("rigged.glb")
arms = bpy_ops.list_armatures()
arm_name = arms[0].name
bpy_ops.rename_bones_from_chains(arm_name)
bpy_ops.walk_cycle_keyframes(arm_name, frame_start=1, frame_end=48,
                             cycles=2.0, leg_amp=0.14,
                             action_name="Animator3D_Walk")
bpy_ops.export_auto("animated.glb", draco=False)
```

---

## License

MIT — see [`LICENSE`](LICENSE).
