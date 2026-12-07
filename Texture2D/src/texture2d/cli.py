#!/usr/bin/env python3
"""Texture2D — CLI principal (texturas 2D seamless via SD1.5 + circular padding)."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.rule import Rule
from rich.table import Table

from aigamekit_shared.cli_helpers import (
    add_group_offload_option,
    add_vramd_options,
    delegate_or_prepare,
    group_offload_needed_or_classic,
    legacy_server_allowed,
    prepare_gpu_exclusive,
)
from aigamekit_shared.path_utils import safe_filename
from aigamekit_shared.quality import VALID_QUALITIES

from ._validate_cli import validate_tileable_cmd
from .cli_rich import RICH_CLICK, click  # noqa: F401 — rich-click antes dos comandos
from .generator import (
    DEFAULT_GUIDANCE,
    DEFAULT_REFINE_STEPS,
    DEFAULT_RESOLUTION,
    DEFAULT_STEPS,
    TextureGenerator,
    default_model_id,
)
from .presets import TEXTURE_PRESETS, list_presets
from .utils import format_bytes

console = Console()

DEFAULT_OUTPUT_DIR = Path("outputs")
DEFAULT_TEXTURE_DIR = DEFAULT_OUTPUT_DIR / "textures"


def ensure_dirs() -> None:
    DEFAULT_TEXTURE_DIR.mkdir(parents=True, exist_ok=True)


@click.group()
@click.version_option(version="0.1.0", prog_name="texture2d")
@click.option("--verbose", "-v", is_flag=True, help="Logs detalhados")
@click.pass_context
def cli(ctx: click.Context, verbose: bool) -> None:
    """Texture2D — texturas 2D seamless (Stable Diffusion v1.5 + circular padding)."""
    ctx.ensure_object(dict)
    ctx.obj["VERBOSE"] = verbose


@cli.group("skill")
def skill_group() -> None:
    """Agent Skills Cursor (instalação no projeto do jogo)."""


@skill_group.command("install")
@click.option(
    "--target",
    "-t",
    type=click.Path(file_okay=False, writable=True, path_type=Path),
    default=".",
    help="Raiz do projeto do jogo (cria .cursor/skills/texture2d/)",
)
@click.option("--force", is_flag=True, help="Sobrescrever SKILL.md existente")
def skill_install_cmd(target: Path, force: bool) -> None:
    """Copia SKILL.md para .cursor/skills/texture2d/."""
    from aigamekit_shared.skill_install import install_my_skill

    try:
        dest = install_my_skill(vars(), target, force=force)
    except FileNotFoundError as e:
        raise click.ClickException(str(e)) from e
    except FileExistsError as e:
        raise click.ClickException(f"{e} — usa --force para substituir.") from e
    console.print(
        Panel(
            f"Skill copiada para [bold cyan]{dest}[/bold cyan]",
            title="[bold green]OK[/bold green]",
            border_style="green",
        )
    )


@cli.command("generate")
@click.argument("prompt")
@click.option("--output", "-o", type=click.Path(), help="Ficheiro de saída (.png)")
@click.option("--width", "-W", default=DEFAULT_RESOLUTION, show_default=True, type=int)
@click.option("--height", "-H", default=DEFAULT_RESOLUTION, show_default=True, type=int)
@click.option("--steps", "-s", default=DEFAULT_STEPS, show_default=True, help="Passos de inferência")
@click.option(
    "--guidance",
    "-g",
    "guidance_scale",
    default=DEFAULT_GUIDANCE,
    show_default=True,
    help="Guidance scale (CFG)",
)
@click.option("--seed", type=int, default=None, help="Seed (None = aleatório)")
@click.option(
    "--negative-prompt",
    "-n",
    "negative_prompt",
    default="",
    help="Prompt negativo (CFG nativo do SD1.5)",
)
@click.option(
    "--preset",
    "-p",
    default=None,
    type=click.Choice(["None", *list_presets()], case_sensitive=False),
    help="Preset de material",
)
@click.option(
    "--model",
    "-m",
    "model_id",
    default=None,
    help="ID do modelo HF (default: stable-diffusion-v1-5/stable-diffusion-v1-5)",
)
@click.option(
    "--verbose",
    "-v",
    "verbose_flag",
    is_flag=True,
    help="Logs detalhados",
)
@click.option("--cpu", is_flag=True, help="Forçar CPU")
@click.option(
    "--gpu-ids",
    "gpu_ids_str",
    default=None,
    help="IDs das GPUs (ex: '0,1'). Auto-deteta se omitido com ≥2 GPUs.",
)
@click.option(
    "--quality",
    type=click.Choice(list(VALID_QUALITIES)),
    default="medium",
    show_default=True,
    help="Quality tier (fast / low / medium / high / highest).",
)
@click.option(
    "--hw-auto/--no-hw-auto",
    "hw_auto",
    default=True,
    show_default=True,
    help=(
        "Auto-detecção de hardware (device + multi-GPU). Sem efeito de offload/clamp "
        "(SD1.5 cabe em qualquer GPU CUDA). Env: TEXTURE2D_HW_AUTO=0."
    ),
)
@add_group_offload_option()
@click.option(
    "--ground",
    type=click.Choice(["auto", "on", "off"], case_sensitive=False),
    default="auto",
    show_default=True,
    help=(
        "Modo chão top-down: 'auto' deteta chão/terreno e aplica modificadores "
        "de viewpoint/iluminação/escala (corrige grama isométrica, zoom macro e "
        "relevo 3D); 'on' força; 'off' desliga."
    ),
)
@click.option(
    "--seamless-mode",
    type=click.Choice(["late", "full", "off"]),
    default="late",
    show_default=True,
    help=(
        "late: noise rolling + circular só nos últimos ~20% (melhor FID); "
        "full: circular do início (clássico); off: SD1.5 puro."
    ),
)
@click.option(
    "--refine-steps",
    default=DEFAULT_REFINE_STEPS,
    show_default=True,
    type=int,
    help="Steps do refine hires (alvo >512²: gera à nativa + latent upscale + refine).",
)
@click.option(
    "--vae-tiling/--no-vae-tiling",
    "vae_tiling",
    default=None,
    help="Decode do VAE: auto (integral sempre que cabe — preserva a costura) ou força o tiling circular-aware.",
)
@click.option(
    "--seam-heal/--no-seam-heal",
    "seam_heal",
    default=True,
    show_default=True,
    help="Auto-heal da costura (cross-fade da banda de borda) quando o score de tileability fica < 0.85.",
)
@click.option(
    "--spot-heal/--no-spot-heal",
    "spot_heal",
    default=True,
    show_default=True,
    help="Remove manchas redondas cromáticas isoladas (attention-sink do SD1.5) em coordenadas toroidais.",
)
@click.option("--no-hires", is_flag=True, help="Gerar directamente à resolução pedida (sem 512 + refine).")
@click.option(
    "--compile/--no-compile",
    "torch_compile",
    default=False,
    show_default=True,
    help="torch.compile no UNet (Inductor). Cold lento; útil em batch/server. Env: AIGAMEKIT_TORCH_COMPILE=1.",
)
@click.option(
    "--compile-mode",
    "torch_compile_mode",
    type=click.Choice(["default", "reduce-overhead", "max-autotune"]),
    default="default",
    show_default=True,
    help="Modo Inductor. reduce-overhead/max-autotune = CUDA graphs (full-GPU).",
)
@click.option(
    "--channels-last/--no-channels-last",
    "channels_last",
    default=False,
    show_default=True,
    help="Memory format NHWC (channels_last) no VAE/UNet — Ampere+ conv path.",
)
@click.option(
    "--max-isolated-detail",
    type=float,
    default=None,
    help=(
        "Limiar (0..1) do pormenor isolado: um nó, uma mancha que o tiling repete em "
        "cada célula mesmo com a costura boa. Acima do limiar volta a gerar com a "
        "seed seguinte (ver --attempts). Recomendado para madeira: 0.12."
    ),
)
@click.option(
    "--max-chroma-spot",
    type=float,
    default=None,
    help=(
        "Limiar da razão cromática de mancha isolada (limpas <= 2.7; manchas redondas "
        "arco-íris >= 3.1). Acima do limiar volta a gerar com a seed seguinte."
    ),
)
@click.option(
    "--max-banding",
    type=float,
    default=None,
    help=(
        "Limiar das bandas por eixo: tábuas com frestas, linhas que atravessam a "
        "textura mesmo com a costura boa. Acima do limiar volta a gerar com a seed "
        "seguinte (ver --attempts). Medido: 0.85 em tábuas, 0.26-0.44 em veio de "
        "madeira direito. Recomendado para madeira: 0.5."
    ),
)
@click.option(
    "--max-tail-ratio",
    type=float,
    default=None,
    help=(
        "Limiar da cauda pesada: flocos ou pontos claros sobre um fundo liso. Acima "
        "do limiar volta a gerar com a seed seguinte (ver --attempts). Medido: 24 "
        "numa cal com flocos, 1.5-3.2 no resto. Recomendado para madeira: 5."
    ),
)
@click.option(
    "--axis",
    type=click.Choice(["v", "u"]),
    default=None,
    help=(
        "A textura tem uma direção: v = as linhas correm de cima a baixo (veio de "
        "madeira), u = da esquerda à direita. Roda 90° se saírem no eixo errado — o "
        'SD1.5 não obedece a "vertical grain".'
    ),
)
@click.option(
    "--match-color",
    "match_color",
    default=None,
    help=(
        "Cor média pedida, #RRGGBB. O SD1.5 tem um prior de tom médio (toda a "
        "madeira sai castanha, luminância 96-128 de 255): a ferramenta gradua a "
        "imagem até à cor e mantém a estrutura (o sidecar traz match_color)."
    ),
)
@click.option(
    "--attempts",
    default=1,
    show_default=True,
    type=int,
    help=(
        "Gerações no máximo quando há --max-isolated-detail, --max-banding ou "
        "--max-tail-ratio. Sem nenhuma a passar devolve a que passa mais perto "
        "(o sidecar assinala quality_gates)."
    ),
)
@add_vramd_options
@click.pass_context
def generate_cmd(
    ctx: click.Context,
    prompt: str,
    output: str | None,
    width: int,
    height: int,
    steps: int,
    guidance_scale: float,
    seed: int | None,
    negative_prompt: str,
    preset: str | None,
    model_id: str | None,
    verbose_flag: bool,
    cpu: bool,
    gpu_ids_str: str | None,
    quality: str,
    hw_auto: bool,
    group_offload: bool,
    ground: str,
    seamless_mode: str,
    refine_steps: int,
    vae_tiling: bool | None,
    seam_heal: bool,
    spot_heal: bool,
    no_hires: bool,
    torch_compile: bool,
    torch_compile_mode: str,
    channels_last: bool,
    max_isolated_detail: float | None,
    max_chroma_spot: float | None,
    max_banding: float | None,
    max_tail_ratio: float | None,
    axis: str | None,
    match_color: str | None,
    attempts: int,
    vramd_priority: str | None,
    no_vramd: bool,
    vramd_stream: bool,
) -> None:
    """Gera uma textura seamless a partir do PROMPT (SD1.5 + seamless 2.0)."""
    from aigamekit_shared.gpu import warn_if_vram_occupied

    verbose = bool(ctx.obj.get("VERBOSE")) or verbose_flag

    # Alloc conf anti-fragmentação por modo (antes da 1ª alocação CUDA).
    from .hardware import POLICY

    POLICY.apply_alloc_conf_early(group_offload)

    # QualityEngine: soft resolution — fills defaults when user didn't specify.
    _src = click.core.ParameterSource
    _user_set_width = ctx.get_parameter_source("width") not in (_src.DEFAULT,)
    _user_set_height = ctx.get_parameter_source("height") not in (_src.DEFAULT,)
    _user_set_steps = ctx.get_parameter_source("steps") not in (_src.DEFAULT,)
    _user_set_guidance = ctx.get_parameter_source("guidance_scale") not in (_src.DEFAULT,)
    _user_set_refine = ctx.get_parameter_source("refine_steps") not in (_src.DEFAULT,)

    from aigamekit_shared.quality import QualityEngine

    _qengine = QualityEngine()
    _qresolved = _qengine.resolve("texture2d", quality=quality)
    if not _user_set_width and "width" in _qresolved.params:
        width = _qresolved.params["width"]
    if not _user_set_height and "height" in _qresolved.params:
        height = _qresolved.params["height"]
    if not _user_set_steps and "steps" in _qresolved.params:
        steps = _qresolved.params["steps"]
    if not _user_set_guidance and "guidance" in _qresolved.params:
        guidance_scale = _qresolved.params["guidance"]
    # refine_steps do tier (hires) — flag explícita ganha.
    if not _user_set_refine and "refine_steps" in _qresolved.params:
        refine_steps = int(_qresolved.params["refine_steps"])

    # O que o utilizador escolheu a sério ganha ao preset no gerador (antes um
    # `--preset wood` punha 50 passos e guidance 7.5 por cima do `--quality`,
    # do `-s` e do `-g`). Um tier escolhido explicitamente conta como escolha.
    _unset = (_src.DEFAULT,)
    _tier_chosen = ctx.get_parameter_source("quality") not in _unset
    explicit: set[str] = set()
    if _user_set_steps or (_tier_chosen and "steps" in _qresolved.params):
        explicit.add("num_inference_steps")
    if _user_set_guidance or (_tier_chosen and "guidance" in _qresolved.params):
        explicit.add("guidance_scale")
    if _user_set_width or (_tier_chosen and "width" in _qresolved.params):
        explicit.add("width")
    if _user_set_height or (_tier_chosen and "height" in _qresolved.params):
        explicit.add("height")
    if ctx.get_parameter_source("negative_prompt") not in _unset:
        explicit.add("negative_prompt")

    if not cpu:
        warn_if_vram_occupied()

    # Hardware auto-detection (soft): SD1.5 cabe em qualquer GPU — só detetamos
    # device/multi-GPU para display. Sem offload/clamp.
    from .hardware import detect_hardware_profile, hw_auto_enabled

    hwp = None
    if hw_auto and hw_auto_enabled() and not cpu:
        hwp = detect_hardware_profile()

    device = "cpu" if cpu else None
    gpu_ids = [int(x.strip()) for x in gpu_ids_str.split(",")] if gpu_ids_str else None
    if gpu_ids is None and hwp is not None and hwp.gpu_ids:
        gpu_ids = hwp.gpu_ids
    resolved_model = model_id or default_model_id()

    table = Table(show_header=False, box=box.SIMPLE)
    table.add_row("[bold]Prompt[/bold]", f"[cyan]{prompt}[/cyan]")
    table.add_row("[bold]Backend[/bold]", "Stable Diffusion v1.5 (circular padding)")
    table.add_row(
        "[bold]Resolução[/bold]",
        f"{width}x{height}"
        + (" [dim](hires: 512 + refine)[/dim]" if max(width, height) > 512 and not no_hires else ""),
    )
    table.add_row(
        "[bold]Passos[/bold]",
        str(steps) + (f" + refine {refine_steps}" if max(width, height) > 512 and not no_hires else ""),
    )
    table.add_row("[bold]Guidance[/bold]", str(guidance_scale))
    table.add_row(
        "[bold]Seamless[/bold]",
        {"late": "late (roll + circular tardio)", "full": "full (circular)", "off": "off (SD puro)"}[seamless_mode],
    )
    if preset and preset != "None":
        table.add_row("[bold]Preset[/bold]", preset)
    table.add_row("[bold]Modelo[/bold]", resolved_model)
    if hwp is not None:
        table.add_row("[bold]Hardware (auto)[/bold]", hwp.summary())
    console.print(Panel(table, title="[bold green]Configuração", border_style="green"))

    t_start = time.time()

    if (
        not cpu
        and output is not None
        and delegate_or_prepare(
            "texture2d",
            payload={
                "prompt": prompt,
                "output": str(Path(output).resolve()),
                "width": width,
                "height": height,
                "steps": steps,
                "guidance": guidance_scale,
                "seed": seed,
                "negative_prompt": negative_prompt,
                "preset": preset,
                "ground": ground,
                "model_id": resolved_model,
                "allow_group_offload": group_offload,
                "seamless_mode": seamless_mode,
                "refine_steps": refine_steps,
                "explicit": sorted(explicit),
                **({"max_isolated_detail": max_isolated_detail} if max_isolated_detail is not None else {}),
                **({"max_chroma_spot": max_chroma_spot} if max_chroma_spot is not None else {}),
                **({"max_banding": max_banding} if max_banding is not None else {}),
                **({"max_tail_ratio": max_tail_ratio} if max_tail_ratio is not None else {}),
                **({"axis": axis} if axis is not None else {}),
                **({"match_color": match_color} if match_color is not None else {}),
                **({"attempts": attempts} if attempts > 1 else {}),
                **({"vae_tiling": vae_tiling} if vae_tiling is not None else {}),
                **({"seam_heal": False} if not seam_heal else {}),
                **({"spot_heal": False} if not spot_heal else {}),
                **({"hires": False} if no_hires else {}),
                **({"torch_compile": True, "torch_compile_mode": torch_compile_mode} if torch_compile else {}),
                **({"channels_last": True} if channels_last else {}),
            },
            t_start=t_start,
            noun="Textura",
            console=console,
            enabled=not no_vramd,
            priority=vramd_priority,
            stream=vramd_stream,
            gpu_ids=gpu_ids,
        )
    ):
        return

    # Fallback: per-tool legacy server — só com VRAMD_ALLOW_LEGACY_SERVER=1.
    if not cpu and output is not None and legacy_server_allowed():
        from . import client

        if client.is_available():
            console.print("[dim]A delegar ao model server legacy (opt-in)...[/dim]")
            result = client.send_generate_request(
                prompt=prompt,
                output=output,
                width=width,
                height=height,
                steps=steps,
                guidance=guidance_scale,
                seed=seed,
                negative_prompt=negative_prompt,
                preset=preset,
                ground=ground,
            )
            if result and result.get("status") == "ok":
                elapsed = time.time() - t_start
                try:
                    sz = format_bytes(Path(result["output"]).stat().st_size)
                except OSError:
                    sz = "?"
                console.print(Rule("[bold green]Resultado (via server)", style="green"))
                console.print(
                    f"[bold green]\u2713[/bold green] Textura: [cyan]{result['output']}[/cyan] [dim]({sz})[/dim]"
                )
                console.print(f"[dim]Seed: {result.get('seed', '?')}[/dim]")
                console.print(f"[dim]Tempo total: {elapsed:.1f}s[/dim]")
                return
            elif result and result.get("status") == "error":
                console.print(f"[yellow]Server erro: {result.get('error', '?')} — fallback in-process[/yellow]")
            # Se None (server não respondeu), continua para fallback in-process

    if not cpu:
        from .hardware import POLICY

        # GO+streams (pico ≈ ativação + trânsito de grupos): needed_mib GO-aware
        # — não exigir pesos+ativação ao ensure_vram (recusava jobs que correm bem).
        needed_mib: int = group_offload_needed_or_classic("texture2d", POLICY)
        prepare_gpu_exclusive(
            needed_mib=needed_mib,
            allow_shared=True,
            kill_others=False,
            backend="texture2d",
            console=console,
        )

    try:
        gen: Any = TextureGenerator(
            device=device,
            verbose=verbose,
            model_id=model_id,
            gpu_ids=gpu_ids,
            group_offload=group_offload,
            torch_compile=torch_compile,
            torch_compile_mode=torch_compile_mode,
            channels_last=channels_last,
        )

        with console.status(
            "[bold yellow]1/2 — Download HF + carregamento de pesos "
            "(1ª vez: ~2 GB/minutos; GPU pode mostrar 0% até ao passo 3/3)",
            spinner="dots",
        ):
            gen.warmup()

        if output is None:
            ensure_dirs()
            ts = int(time.time())
            safe = safe_filename(prompt)
            output = str(DEFAULT_TEXTURE_DIR / f"{safe}_{ts}.png")
        out_path = Path(output)

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task("[cyan]2/2 — Inferência na GPU...", total=None)
            image, metadata = gen.generate(
                prompt=prompt,
                negative_prompt=negative_prompt,
                guidance_scale=guidance_scale,
                num_inference_steps=steps,
                seed=seed,
                width=width,
                height=height,
                preset=preset,
                ground=ground,
                seamless_mode=seamless_mode,
                refine_steps=refine_steps,
                vae_tiling=vae_tiling,
                seam_heal=seam_heal,
                spot_heal=spot_heal,
                hires=not no_hires,
                explicit=explicit,
                max_isolated_detail=max_isolated_detail,
                max_chroma_spot=max_chroma_spot,
                max_banding=max_banding,
                max_tail_ratio=max_tail_ratio,
                axis=axis,
                match_color=match_color,
                attempts=attempts,
            )
            progress.update(task, description="[green]Concluído")

        from .image_processor import save_image

        saved = save_image(
            image,
            prompt=metadata.get("prompt_final", prompt),
            params=metadata,
            output_dir=out_path.parent,
            filename=out_path.name,
        )

        elapsed = time.time() - t_start
        try:
            sz = format_bytes(saved.stat().st_size)
        except OSError:
            sz = "?"
        console.print(Rule("[bold green]Resultado", style="green"))
        console.print(f"[bold green]\u2713[/bold green] Textura: [cyan]{saved.resolve()}[/cyan] [dim]({sz})[/dim]")
        console.print(f"[dim]Seed: {metadata.get('seed', '?')}[/dim]")
        if isinstance(metadata.get("tileability"), dict):
            console.print(f"[dim]Tileability: {metadata['tileability'].get('score', '?'):.4f}[/dim]")
        detail = metadata.get("isolated_detail")
        if isinstance(detail, dict):
            console.print(f"[dim]Pormenor isolado: {detail.get('spot', '?'):.3f}[/dim]")
        banding = metadata.get("banding")
        if isinstance(banding, dict):
            console.print(f"[dim]Bandas por eixo: {banding.get('rows', 0):.3f} / {banding.get('cols', 0):.3f}[/dim]")
        tail = metadata.get("tail_ratio")
        if isinstance(tail, dict):
            console.print(f"[dim]Cauda pesada: {tail.get('high', 0):.2f} / {tail.get('low', 0):.2f}[/dim]")
        turned = metadata.get("axis")
        if isinstance(turned, dict) and turned.get("rotated"):
            console.print(f"[dim]Eixo {turned.get('wanted')}: as linhas saíram no eixo errado — rodada 90°.[/dim]")
        graded = metadata.get("match_color")
        if isinstance(graded, dict):
            console.print(
                f"[dim]Cor: {graded.get('before')} → {graded.get('after')} (escala {graded.get('scale', 1):.3f})[/dim]"
            )
        console.print(
            f"[dim]Tokens CLIP: prompt {metadata.get('prompt_tokens', '?')}, negativo "
            f"{metadata.get('negative_prompt_tokens', '?')} (janela 77)[/dim]"
        )
        if metadata.get("prompt_user_truncated"):
            console.print(
                "[yellow]O prompt passa a janela de 77 tokens do CLIP e foi cortado — encurte o pedido.[/yellow]"
            )
        if metadata.get("preset_dropped"):
            console.print(f"[dim]Preset: {len(metadata['preset_dropped'])} cláusulas fora da janela do CLIP.[/dim]")
        gate = metadata.get("isolated_detail_gate")
        if (
            isinstance(gate, dict)
            and not gate.get("passed", True)
            and not isinstance(metadata.get("quality_gates"), dict)
        ):
            console.print(
                f"[yellow]Pormenor isolado: nenhuma das {metadata.get('attempts', '?')} seeds passou o "
                f"limiar {gate.get('max')} — devolvida a melhor (seed {metadata.get('seed')}).[/yellow]"
            )
        gates = metadata.get("quality_gates")
        if isinstance(gates, dict) and not gates.get("passed", True):
            failed = [name for name, info in gates.items() if isinstance(info, dict) and not info.get("passed", True)]
            console.print(
                f"[yellow]Portões de qualidade: nenhuma das {gates.get('best_of', '?')} seeds passou "
                f"({', '.join(failed)}) — devolvida a que passa mais perto (seed {metadata.get('seed')}).[/yellow]"
            )
        console.print(f"[dim]Tempo total: {elapsed:.1f}s[/dim]")

    except ImportError as e:
        console.print(f"\n[bold red]\u2717[/bold red] {e}")
        sys.exit(1)
    except Exception as e:
        console.print(f"\n[bold red]\u2717 Erro:[/bold red] {e}")
        if verbose:
            console.print_exception()
        sys.exit(1)


@cli.command("presets")
def presets_cmd() -> None:
    """Lista presets de materiais disponíveis."""
    from aigamekit_shared.cli_tables import render_presets_table

    render_presets_table(
        console,
        title="Presets de Texturas",
        presets=TEXTURE_PRESETS,
        columns=[
            ("Prompt", "white", "", lambda p: p["prompt"][:60] + "..." if len(p["prompt"]) > 60 else p["prompt"]),
            ("Steps", "green", "right", lambda p: str(p.get("num_inference_steps", DEFAULT_STEPS))),
            ("Guidance", "green", "right", lambda p: str(p.get("guidance_scale", DEFAULT_GUIDANCE))),
        ],
    )


@cli.command("batch")
@click.argument("file", type=click.Path(exists=True, path_type=Path))
@click.option("--output-dir", "-d", type=click.Path(path_type=Path), default=None)
@click.option("--preset", "-p", default=None, help="Preset aplicado a todos os prompts")
@click.option("--width", "-W", default=DEFAULT_RESOLUTION, type=int)
@click.option("--height", "-H", default=DEFAULT_RESOLUTION, type=int)
@click.option("--steps", "-s", default=DEFAULT_STEPS, type=int)
@click.option("--guidance", "-g", "guidance_scale", default=DEFAULT_GUIDANCE, type=float)
@click.option("--model", "-m", "model_id", default=None)
@click.option(
    "--gpu-ids",
    "gpu_ids_str",
    default=None,
    help="IDs das GPUs (ex: '0,1')",
)
@click.option(
    "--quality",
    type=click.Choice(list(VALID_QUALITIES)),
    default="medium",
    show_default=True,
    help="Quality tier (fast / low / medium / high / highest).",
)
@click.option(
    "--hw-auto/--no-hw-auto",
    "hw_auto",
    default=True,
    show_default=True,
    help="Auto-detecção de hardware (device + multi-GPU). Env: TEXTURE2D_HW_AUTO=0.",
)
@add_group_offload_option()
@click.option(
    "--ground",
    type=click.Choice(["auto", "on", "off"], case_sensitive=False),
    default="auto",
    show_default=True,
    help="Modo chão top-down (auto deteta chão/terreno; on força; off desliga).",
)
@click.option(
    "--compile/--no-compile",
    "torch_compile",
    default=False,
    show_default=True,
    help="torch.compile no UNet (Inductor).",
)
@click.option(
    "--compile-mode",
    "torch_compile_mode",
    type=click.Choice(["default", "reduce-overhead", "max-autotune"]),
    default="default",
    show_default=True,
    help="Modo Inductor.",
)
@click.option(
    "--channels-last/--no-channels-last",
    "channels_last",
    default=False,
    show_default=True,
    help="channels_last NHWC no VAE/UNet.",
)
@add_vramd_options
@click.pass_context
def batch_cmd(
    ctx: click.Context,
    file: Path,
    output_dir: Path | None,
    preset: str | None,
    width: int,
    height: int,
    steps: int,
    guidance_scale: float,
    model_id: str | None,
    gpu_ids_str: str | None,
    quality: str,
    hw_auto: bool,
    group_offload: bool,
    ground: str,
    torch_compile: bool,
    torch_compile_mode: str,
    channels_last: bool,
    vramd_priority: str | None,
    no_vramd: bool,
    vramd_stream: bool,
) -> None:
    """Gera texturas em batch a partir de um ficheiro de prompts (um por linha)."""
    # Alloc conf anti-fragmentação por modo (antes da 1ª alocação CUDA).
    from .hardware import POLICY

    POLICY.apply_alloc_conf_early(group_offload)

    # QualityEngine: soft resolution — fills defaults when user didn't specify.
    _src = click.core.ParameterSource
    _user_set_width = ctx.get_parameter_source("width") not in (_src.DEFAULT,)
    _user_set_height = ctx.get_parameter_source("height") not in (_src.DEFAULT,)
    _user_set_steps = ctx.get_parameter_source("steps") not in (_src.DEFAULT,)
    _user_set_guidance = ctx.get_parameter_source("guidance_scale") not in (_src.DEFAULT,)

    from aigamekit_shared.quality import QualityEngine

    _qengine = QualityEngine()
    _qresolved = _qengine.resolve("texture2d", quality=quality)
    if not _user_set_width and "width" in _qresolved.params:
        width = _qresolved.params["width"]
    if not _user_set_height and "height" in _qresolved.params:
        height = _qresolved.params["height"]
    if not _user_set_steps and "steps" in _qresolved.params:
        steps = _qresolved.params["steps"]
    if not _user_set_guidance and "guidance" in _qresolved.params:
        guidance_scale = _qresolved.params["guidance"]
    refine_steps = int(_qresolved.params.get("refine_steps", DEFAULT_REFINE_STEPS))

    # Hardware auto-detection (soft): SD1.5 cabe em qualquer GPU — sem offload/clamp.
    from .hardware import detect_hardware_profile, hw_auto_enabled

    hwp = None
    if hw_auto and hw_auto_enabled():
        hwp = detect_hardware_profile()
    if hwp is not None:
        Console(stderr=True).print(f"[dim]Hardware (auto): {hwp.summary()}[/dim]")

    gpu_ids = [int(x.strip()) for x in gpu_ids_str.split(",")] if gpu_ids_str else None
    if gpu_ids is None and hwp is not None and hwp.gpu_ids:
        gpu_ids = hwp.gpu_ids
    resolved_model = model_id or default_model_id()

    prompts = [
        line.strip()
        for line in file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]

    if not prompts:
        raise click.ClickException("Ficheiro sem prompts válidos.")

    console.print(f"[bold]Batch:[/bold] {len(prompts)} prompts de [cyan]{file}[/cyan]")

    out = output_dir or DEFAULT_TEXTURE_DIR
    out.mkdir(parents=True, exist_ok=True)

    from .image_processor import save_image

    err_console = Console(stderr=True)
    pending: list[tuple[int, str, Path]] = []
    ok_count = 0
    total = len(prompts)

    for idx, prompt_text in enumerate(prompts):
        ts = int(time.time())
        safe = safe_filename(prompt_text)
        out_path = (out / f"{safe}_{ts}.png").resolve()
        t0 = time.time()
        if delegate_or_prepare(
            "texture2d",
            payload={
                "prompt": prompt_text,
                "output": str(out_path),
                "width": width,
                "height": height,
                "steps": steps,
                "guidance": guidance_scale,
                "preset": preset,
                "ground": ground,
                "model_id": resolved_model,
                "allow_group_offload": group_offload,
                "refine_steps": refine_steps,
                **({"torch_compile": True, "torch_compile_mode": torch_compile_mode} if torch_compile else {}),
                **({"channels_last": True} if channels_last else {}),
            },
            t_start=t0,
            noun="Textura",
            console=err_console,
            enabled=not no_vramd,
            priority=vramd_priority or "batch",
            stream=vramd_stream,
            gpu_ids=gpu_ids,
        ):
            ok_count += 1
            console.print(f"  [green]\u2713[/green] {idx + 1}/{total}: [cyan]{out_path.name}[/cyan] [dim](UMS)[/dim]")
            continue
        pending.append((idx, prompt_text, out_path))

    if pending:
        from .hardware import POLICY

        # GO+streams (pico ≈ ativação + trânsito de grupos): needed_mib GO-aware.
        needed_mib: int = group_offload_needed_or_classic("texture2d", POLICY)
        prepare_gpu_exclusive(
            needed_mib=needed_mib,
            allow_shared=True,
            kill_others=False,
            backend="texture2d",
            console=err_console,
        )
        gen: Any = TextureGenerator(
            verbose=bool(ctx.obj.get("VERBOSE")),
            model_id=model_id,
            gpu_ids=gpu_ids,
            group_offload=group_offload,
            torch_compile=torch_compile,
            torch_compile_mode=torch_compile_mode,
            channels_last=channels_last,
        )
        for idx, prompt_text, out_path in pending:
            try:
                image, metadata = gen.generate(
                    prompt=prompt_text,
                    guidance_scale=guidance_scale,
                    num_inference_steps=steps,
                    width=width,
                    height=height,
                    preset=preset if preset and preset != "None" else None,
                    ground=ground,
                    refine_steps=refine_steps,
                )
                saved = save_image(
                    image,
                    prompt=metadata.get("prompt_final", prompt_text),
                    params=metadata,
                    output_dir=out_path.parent,
                    filename=out_path.name,
                )
                ok_count += 1
                console.print(f"  [green]\u2713[/green] {idx + 1}/{total}: [cyan]{saved.name}[/cyan]")
            except Exception as exc:
                console.print(f"  [red]\u2717[/red] {idx + 1}/{total}: {exc}")

    console.print(
        Panel(
            f"[bold]{ok_count}/{total}[/bold] texturas geradas em [cyan]{out.resolve()}[/cyan]",
            title="[bold green]Batch concluído",
            border_style="green",
        )
    )


# ---------------------------------------------------------------------------
# Model server — mantém o pipeline SD1.5 + circular padding carregado na VRAM.
# Gerações subsequentes delegam automaticamente (~3-5s vs cold start).
# ---------------------------------------------------------------------------


@cli.command("server")
@click.option(
    "--socket",
    "socket_path",
    type=click.Path(),
    default=None,
    help="Path do Unix socket (default: ~/.cache/aigamekit/texture2d-server.sock)",
)
@click.option(
    "--idle-timeout",
    "idle_timeout_min",
    default=30,
    show_default=True,
    type=int,
    help="Minutos de idle antes de encerrar (liberta VRAM).",
)
@click.option("--verbose", "-v", is_flag=True, help="Logs detalhados")
def server_cmd(socket_path: str | None, idle_timeout_min: int, verbose: bool) -> None:
    """[DEPRECATED] Server per-tool. Preferir ``vramd start`` (UMS).

    Requer ``VRAMD_ALLOW_LEGACY_SERVER=1``.
    """
    import os

    from aigamekit_shared.vramd_client import server_socket_path

    from . import server

    allow = os.environ.get("VRAMD_ALLOW_LEGACY_SERVER", "").strip().lower()
    if allow not in ("1", "true", "yes", "on"):
        console.print(
            "[bold red]Legacy server bloqueado.[/bold red] Usa "
            "[cyan]vramd start[/cyan] (UMS).\n"
            "[dim]Override: VRAMD_ALLOW_LEGACY_SERVER=1[/dim]"
        )
        sys.exit(1)

    console.print(
        "[yellow]Deprecated:[/yellow] use [cyan]vramd start[/cyan] "
        "(Unified Model Server). Este server per-tool fica só como fallback."
    )
    _default_sock = server_socket_path("texture2d")
    if server.is_server_running(socket_path or _default_sock):
        console.print("[yellow]Server já está ativo neste socket.[/yellow]")
        sys.exit(1)

    console.print(
        Panel.fit(
            f"[bold]Texture2D Model Server[/bold]\n"
            f"Socket: [cyan]{socket_path or _default_sock}[/cyan]\n"
            f"Idle timeout: [green]{idle_timeout_min} min[/green]\n\n"
            f"[dim]O pipeline carrega no 1.º pedido (cold start). Depois, "
            f"``texture2d generate`` delega automaticamente.[/dim]",
            border_style="blue",
        )
    )

    try:
        server.start_server(
            socket_path=socket_path,
            idle_timeout_min=idle_timeout_min,
            verbose=verbose,
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Server interrompido.[/yellow]")
    except Exception as e:
        console.print(f"\n[bold red]\u2717 Erro no server:[/bold red] {e}")
        if verbose:
            console.print_exception()
        sys.exit(1)


@cli.command("server-status")
def server_status_cmd() -> None:
    """Mostra o estado do model server."""
    from aigamekit_shared.vramd_client import server_socket_path

    from . import server

    status = server.get_server_status(server_socket_path("texture2d"))
    if status is None:
        console.print("[yellow]Model server não está ativo.[/yellow]")
        console.print("[dim]Arranca com: texture2d server[/dim]")
        sys.exit(1)

    t = Table(title="[bold blue]Model Server", box=box.ROUNDED)
    t.add_column("Campo", style="cyan", no_wrap=True)
    t.add_column("Valor", style="green")
    t.add_row("PID", str(status.get("pid", "?")))
    t.add_row("Socket", str(status.get("socket", "?")))
    t.add_row("Modelo carregado", "✓ sim" if status.get("model_loaded") else "✗ não (cold start pendente)")
    t.add_row("Pedidos servidos", str(status.get("requests_served", 0)))
    t.add_row("Tool", str(status.get("tool", "?")))
    console.print(t)


@cli.command("server-stop")
def server_stop_cmd() -> None:
    """Para o model server (graceful shutdown)."""
    from aigamekit_shared.vramd_client import _pid_path, server_socket_path

    from . import server

    _default_sock = server_socket_path("texture2d")
    if not server.is_server_running(_default_sock):
        console.print("[yellow]Server não está ativo.[/yellow]")
        _default_sock.unlink(missing_ok=True)
        _pid_path(_default_sock).unlink(missing_ok=True)
        sys.exit(0)

    console.print("[dim]A enviar comando de shutdown...[/dim]")
    if server.stop_server(_default_sock):
        console.print("[bold green]\u2713 Server parado.[/bold green]")
    else:
        console.print("[bold red]\u2717 Não foi possível parar o server.[/bold red]")
        sys.exit(1)


@cli.command("info")
def info_cmd() -> None:
    """Informações de configuração e ambiente."""
    from aigamekit_shared.cli_tables import render_info_table

    from .hardware import detect_hardware_profile, hw_auto_enabled

    _hwp = detect_hardware_profile()
    _state = "" if hw_auto_enabled() else " [yellow](desligado: TEXTURE2D_HW_AUTO=0)[/yellow]"
    render_info_table(
        console,
        tool_name="texture2d",
        extra_rows=[
            ("Modelo (default)", default_model_id()),
            ("Backend", "Stable Diffusion v1.5 + circular padding"),
            ("Presets disponíveis", str(len(TEXTURE_PRESETS))),
        ],
        output_dir=str(DEFAULT_TEXTURE_DIR.resolve()),
        hw_profile_summary=_hwp.summary(),
        hw_auto_state=_state,
    )


cli.add_command(validate_tileable_cmd)


@cli.command("serve")
@click.option(
    "--ums-worker",
    is_flag=True,
    help=(
        "Modo worker subprocesso do vramd: lê comandos JSONL do stdin (load / "
        "generate / unload / shutdown) e emite eventos no stdout. Usado pelo "
        "SubprocessWorkerPool do ModelServer — texture2d corre no seu próprio "
        "venv e o supervisor (ModelServer/.venv) coordena via JSONL."
    ),
)
def serve(ums_worker: bool) -> None:
    """Modo worker subprocesso do vramd (subprocess-per-backend).

    Sem ``--ums-worker`` não faz nada (futuro: modo server legacy).
    Com ``--ums-worker`` arranca o loop canónico
    :func:`aigamekit_shared.worker_serve.run_worker_loop` com o adapter texture2d
    local (:mod:`texture2d.worker_serve_adapter`).
    """
    from aigamekit_shared.worker_serve import run_ums_worker_cli
    from texture2d.worker_serve_adapter import Adapter

    # Worker vramd: alloc conf por modo antes da 1ª alocação CUDA (o request
    # pode pedir GO; o adapter corrige por-request se o torch ainda não acordou).
    from .hardware import POLICY

    POLICY.apply_alloc_conf_early()

    run_ums_worker_cli(Adapter, tool_name="texture2d", ums_worker=ums_worker, console=console)


def main() -> None:
    try:
        cli()
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelado.[/yellow]")
        sys.exit(130)


if __name__ == "__main__":
    main()
