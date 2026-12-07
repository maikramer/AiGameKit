"""Testes CPU-first para despike latente, deteção/cura toroidal de manchas redondas e hires pixel-space."""

from __future__ import annotations

import numpy as np
import pytest
import torch
from PIL import Image

from texture2d.generator import TextureGenerator, despike_latents
from texture2d.tileability import detect_artifact_spots, heal_spots, score_isolated_detail, score_tileability


def _wood_like_image(size: int = 256, *, with_spot: tuple[int, int] | None = None) -> Image.Image:
    """Textura periódica tipo madeira com veio vertical e mancha arco-íris opcional."""
    rng = np.random.default_rng(7)
    y = np.linspace(0, 2 * np.pi, size, endpoint=False)[:, None]
    x = np.linspace(0, 2 * np.pi, size, endpoint=False)[None, :]
    grain = 6.0 * np.sin(14.0 * x + 0.8 * np.sin(2.0 * y)) + 3.0 * np.sin(29.0 * x)
    noise = rng.normal(0.0, 2.0, size=(size, size))
    base = np.stack(
        [
            122.0 + grain + noise,
            92.0 + 0.8 * grain + noise,
            60.0 + 0.6 * grain + noise,
        ],
        axis=-1,
    )
    if with_spot is not None:
        cy, cx = with_spot
        yy, xx = np.ogrid[:size, :size]
        dy = np.minimum(np.abs(yy - cy), size - np.abs(yy - cy))
        dx = np.minimum(np.abs(xx - cx), size - np.abs(xx - cx))
        r2 = (dy * dy + dx * dx).astype(np.float32)
        blob = np.exp(-r2 / (2.0 * (size * 0.018) ** 2))
        # Mancha arco-íris/azul-magenta típica de attention-sink do SD1.5
        base[..., 0] += 55.0 * blob
        base[..., 1] -= 30.0 * blob
        base[..., 2] += 85.0 * blob
    return Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), mode="RGB")


class TestDespikeLatents:
    def test_removes_single_attention_sink_spike(self):
        gen = torch.Generator().manual_seed(42)
        lat = (torch.randn((1, 4, 32, 32), generator=gen) * 0.6).clamp(-1.8, 1.8)
        lat[0, 1, 10, 14] = 12.0
        lat[0, 2, 10, 14] = -10.5
        cleaned, count = despike_latents(lat)
        assert count == 1
        assert abs(float(cleaned[0, 1, 10, 14])) < 2.0
        assert abs(float(cleaned[0, 2, 10, 14])) < 2.0
        # Resto dos latentes intactos.
        diff = (cleaned - lat).abs()
        diff[0, :, 10, 14] = 0.0
        assert float(diff.max()) == 0.0

    def test_clean_latents_untouched(self):
        gen = torch.Generator().manual_seed(7)
        lat = torch.randn((1, 4, 32, 32), generator=gen) * 0.5
        lat = lat.clamp(-1.5, 1.5)
        cleaned, count = despike_latents(lat)
        assert count == 0
        assert torch.equal(cleaned, lat)

    def test_handles_spike_on_seam_wrap(self):
        lat = torch.zeros((1, 4, 24, 24))
        lat[0, 0, 0, 0] = 9.0
        cleaned, count = despike_latents(lat)
        assert count == 1
        assert float(cleaned[0, 0, 0, 0]) == pytest.approx(0.0, abs=1e-5)


class TestChromaticSpotDetectionAndHeal:
    def test_clean_wood_has_low_chroma_spot_and_zero_detections(self):
        img = _wood_like_image(256, with_spot=None)
        detail = score_isolated_detail(img)
        assert detail.chroma_spot < 2.5
        assert detect_artifact_spots(img) == []
        healed, n = heal_spots(img)
        assert n == 0
        assert healed.size == img.size

    def test_detects_and_heals_interior_rainbow_spot(self):
        img = _wood_like_image(256, with_spot=(120, 90))
        before = score_isolated_detail(img)
        assert before.chroma_spot > 3.1
        spots = detect_artifact_spots(img)
        assert len(spots) == 1

        healed, n = heal_spots(img)
        assert n == 1
        after = score_isolated_detail(healed)
        assert after.chroma_spot < 2.5
        assert score_tileability(healed).score >= 0.90

    def test_detects_and_heals_spot_straddling_seam(self):
        img = _wood_like_image(256, with_spot=(2, 254))
        before = score_isolated_detail(img)
        assert before.chroma_spot > 3.1
        healed, n = heal_spots(img)
        assert n == 1
        after = score_isolated_detail(healed)
        assert after.chroma_spot < 2.5
        # Costura toroidal preservada mesmo com mancha exactamente na borda.
        assert score_tileability(healed).score >= 0.90


class TestPixelUpscaleCircular:
    def test_preserves_tileability_and_target_size(self):
        img = _wood_like_image(256)
        up = TextureGenerator._pixel_upscale_circular(img, 512, 512)
        assert up.size == (512, 512)
        assert score_tileability(up).score >= 0.90
