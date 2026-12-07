# Animator3D

**Documentação:** [English (`README.md`)](README.md) · Português (esta página)

CLI de **animação 3D** com [Blender Python API](https://docs.blender.org/api/current/) (`bpy`), pensada para encaixar depois do **Rigging3D** (mesh rigado → keyframes → export GLB/FBX).

## Requisitos

- **Python 3.13** — o wheel PyPI `bpy>=5.2.0` exige 3.13 e alinha com **Blender 5.2 LTS**.
- Blender embutido no pacote `bpy` (sem abrir janela; execução em background).

## Instalação

### Oficial (monorepo)

Na **raiz** do repositório AiGameKit (pasta com `install.sh` e `Shared/`):

```bash
cd /caminho/para/AiGameKit
./install.sh animator3d
```

Equivalente: `aigamekit-install animator3d`. Documentação geral: [docs/INSTALLING_PT.md](../docs/INSTALLING_PT.md) · [EN](../docs/INSTALLING.md)

### Manual / desenvolvimento

```bash
cd Animator3D
python3.13 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Uso

```bash
animator3d check
animator3d inspect rigged.glb
animator3d inspect rigged.glb --json-out
animator3d export rigged.glb copia.glb
animator3d wave-idle rigged.glb animado.glb --frames 60
animator3d wave-idle rigged.glb animado.glb --bone mixamorig:Spine
animator3d game-pack rigged.glb animado.glb --preset humanoid
```

| Comando | Descrição |
|---------|-----------|
| **Utilitários** | |
| `check` | Confirma `bpy` e mostra a versão do Blender |
| `inspect` | Importa e lista armatures, amostra de ossos e acções |
| `export` | Re-exporta (teste de roundtrip de import/export) |
| `list-clips` | Lista JSON dos clips de animação num ficheiro |
| `screenshot` | Renders PNG em várias vistas (Workbench por defeito; `--engine eevee`, `--ortho`, `--no-transparent-film`) |
| `inspect-rig` | Vistas do rig com ossos visíveis; mapa de calor de pesos opcional (`--show-weights`) |
| **Animação** | |
| `wave-idle` | Animação de teste (oscilação num osso) |
| `breathe-idle` | Idle multi-osso (respiração, asas, cauda, pescoço, braços) |
| `attack` | Animação de golpe/mordida |
| `walk` | Ciclo de caminhada com alternância das pernas e braços em contrafase |
| `run` | Ciclo de corrida (cadência mais rápida, maior amplitude) |
| `jump` | Salto: agachar → extensão → ar → aterragem (não em ciclo) |
| `fall` | Pose de queda com oscilação ao vento (não em ciclo) |
| `hover` | Pairar (batimento de asas) |
| `soar` | Planar / voo em deslize |
| `dive` | Mergulho / ataque em picado |
| `fire` | Sopro de fogo |
| `land` | Aterragem |
| `roar` | Rugido de vitória |
| **Lote** | |
| `game-pack` | Gera todas as animações de jogo num único comando com `--preset` e filtro opcional `--clips` |

### `game-pack`

Gera todos os clips de um preset de uma vez.

- **`humanoid`** — caminho primário: **retarget Quaternius** (CC0). Fallback
  procedural só se o pack/rig falhar. Inventário:
  [`docs/quaternius_inventory.md`](../docs/quaternius_inventory.md).
- **`creature`** / **`flying`** — clips procedurais do preset.
- **`avian`** — batida ampla no ombro e flexão da ponta com atraso. Inclui
  `perch`, `hover`, `soar` e `land`.
- **`butterfly`** — `hover` e `soar` com movimento próprio nas quatro asas.
- **`quadruped`** — repouso, marcha, corrida, salto, espreita, pastoreio, vigília e escuta.
- **`aquatic`** — nado lento em repouso e nado ativo, com ondulação lateral da cauda.

Para aves e borboletas, usa um rig de asas abertas, orientado para +Z em glTF,
ou indica a frente com `--facing`. Cada asa deve ter uma cadeia com pesos na
malha. O Animator3D adiciona o osso intermediário e reparte os pesos ao redor da
articulação. O exemplo completo com oito espécies está no [manual do manifesto](../docs/MANIFEST_AUTHORING.md#fauna-animada).

**Pivô:** cria `root` estático nos pés; **não** anima a rotação do `root`
Quaternius (±90° → origem salta para a cintura ao play). Location só no
`pelvis`. Detalhe:
[`docs/findings/ANIMATOR_RETARGET_FINDINGS.md`](../docs/findings/ANIMATOR_RETARGET_FINDINGS.md).

Usa `--clips` (ex. `idle,walk,run`) para filtrar o perfil/preset. O venv precisa
de `aigamekit-shared` instalado editável (`pip install -e ../Shared`).

```bash
animator3d game-pack rigged.glb animated.glb --preset humanoid
animator3d game-pack dragon.glb dragon_anim.glb --preset flying
animator3d game-pack monster.glb monster_anim.glb --preset creature
animator3d game-pack hero.glb hero_anim.glb --preset humanoid --clips idle,walk,run
```

### `fauna-clips` — a biblioteca animal do Hyper3D

Os conjuntos de clips numerados do Hyper3D estão colhidos no repo do Vael
(`Vael/art/fauna/mcp/hyper3d/library/**/base_basic_pbr.glb`): canídeos,
roedores, pesados (javali, urso), esguios (veado), aves, peixes e lagartos —
149 clips com rótulos e medições em `src/animator3d/data/fauna/library.json`:
fases das patas, elevação e altura do corpo (`facts`, nos 33 ossos) e o corpo
em relação ao repouso em qualquer esqueleto (`body`: inclinação, rolagem, rumo
e subida da raiz — o único número dos peixes e lagartos, 52 ossos). Antes de
nomear um clip, veja o `body`: à vista confunde-se um peixe que rola de lado
com um que sobe, e um que ergue o focinho com um mergulho. O `fauna-clips`
transfere clips
de um conjunto para qualquer GLB rigado com o mesmo esqueleto (juntas casadas
pelo nome):

```bash
animator3d fauna-sets --clips          # catálogo, rótulos e fases medidas
animator3d fauna-clips \
    Vael/art/fauna/mcp/hyper3d/library/leanhooved-10-19/base_basic_pbr.glb \
    novo_veado_lod0.glb novo_veado_anim.glb \
    --clips leanhooved_000015=Walk:walk,leanhooved_000017=Trot:trot --replace
```

`NOME=Novo[:marcha]` dá o nome ao clip (omisso: o id de origem) e `:marcha`
(`walk`, `trot`, `gallop`, `canter`, `bound`, `half-bound`, `hop`) retima cada
pata ao padrão certo — as paces da biblioteca viram passos e trotes a sério.
O corpo assenta pela **malha real** (o vértice mais baixo com pele, não um
proxy de juntas), por isso os clips de deitar, rolar e morrer ficam no chão, e
o pescoço inclina até 130° quando o focinho da origem se aproxima do chão
(pastar). Só precisa de numpy. A receita completa (publish, LODs, KTX2) está
em `Vael/docs/WILDLIFE.md` → *Fauna nova do Hyper3D*.


## Fluxo com Rigging3D

1. `rigging3d pipeline --input mesh.glb --output rigged.glb`
2. `animator3d wave-idle rigged.glb com_animacao.glb` (ou pipeline próprio em Python usando `animator3d.bpy_ops`)

## Licença

MIT — ver [`LICENSE`](LICENSE).
