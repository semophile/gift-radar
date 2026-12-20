"""Deterministic descriptions, never beauty/number monetary premiums."""

import colorsys
import hashlib
import json
import math
from datetime import datetime
from statistics import mean, pstdev
from typing import Any

from app.flip.models import VisualFact


def serial_features(number: int, cultural_tags: dict[int, str] | None = None) -> dict:
    if type(number) is not int or number <= 0:
        raise ValueError("positive_serial_required")
    digits = str(number)
    runs, run = [], 1
    for previous, current in zip(digits, digits[1:], strict=False):
        run = run + 1 if previous == current else 1
        runs.append(run)
    block = next(
        (
            n
            for n in range(1, len(digits) // 2 + 1)
            if len(digits) % n == 0 and digits[:n] * (len(digits) // n) == digits
        ),
        None,
    )
    patterns = {
        "low_number": number <= 100,
        "all_digits_repeated": len(digits) > 1 and len(set(digits)) == 1,
        "triple_repeated": max(runs, default=1) >= 3,
        "quad_repeated": max(runs, default=1) >= 4,
        "palindrome": len(digits) > 1 and digits == digits[::-1],
        "ascending": len(digits) >= 3
        and all(int(b) - int(a) == 1 for a, b in zip(digits, digits[1:], strict=False)),
        "descending": len(digits) >= 3
        and all(int(a) - int(b) == 1 for a, b in zip(digits, digits[1:], strict=False)),
        "round_number": number >= 10 and digits.endswith("0"),
        "repeated_block": block is not None,
        "alternating": block == 2 and len(set(digits[:2])) == 2,
    }
    return {
        "version": "serial-patterns-v1",
        "number": number,
        "digit_count": len(digits),
        "patterns": [k for k, v in patterns.items() if v],
        "pattern_score": sum(patterns.values()),
        "pattern_score_basis": "count_of_descriptive_flags_not_market_desirability",
        "cultural_tag": (cultural_tags or {}).get(number),
        "desirability_score": None,
        "estimated_premium": None,
        "premium_status": "INSUFFICIENT_HISTORY",
        "confidence": None,
    }


def _pixels(values):
    if not values or len(values) > 65536:
        raise ValueError("bounded_pixels_required")
    if any(len(p) != 3 or any(type(c) is not int or not 0 <= c <= 255 for c in p) for p in values):
        raise ValueError("rgb_byte_pixels_required")
    return [colorsys.rgb_to_hsv(*(c / 255 for c in p)) for p in values]


def visual_features(pixels, *, model_pixels=None, backdrop_pixels=None) -> dict:
    hsv = _pixels(pixels)
    histogram = [0.0] * 32
    for h, s, v in hsv:
        for index in (min(15, int(h * 16)), 16 + min(7, int(s * 8)), 24 + min(7, int(v * 8))):
            histogram[index] += 1 / len(hsv)
    norm = math.sqrt(sum(x * x for x in histogram))
    harmony = None
    if model_pixels is not None and backdrop_pixels is not None:

        def hue(values):
            colors = _pixels(values)
            x = sum(math.cos(h * math.tau) * s * v for h, s, v in colors)
            y = sum(math.sin(h * math.tau) * s * v for h, s, v in colors)
            return None if math.hypot(x, y) < 1e-9 else math.atan2(y, x) % math.tau / math.tau

        a, b = hue(model_pixels), hue(backdrop_pixels)
        if a is not None and b is not None:
            distance = min(abs(a - b), 1 - abs(a - b))
            harmony = {
                "hue_distance_degrees": distance * 360,
                "same_color_similarity": 1 - distance * 2,
                "analogous_distance_degrees": abs(distance * 360 - 30),
                "complementary_similarity": distance * 2,
            }
    return {
        "version": "rgb-hsv-histogram-v1",
        "vector": tuple(v / norm for v in histogram),
        "mean_saturation": mean(s for _, s, _ in hsv),
        "mean_brightness": mean(v for _, _, v in hsv),
        "brightness_contrast": pstdev(v for _, _, v in hsv),
        "dominant_hue_bin": max(range(16), key=lambda i: histogram[i]),
        "role_separation": "provided_masks" if harmony is not None else "unavailable",
        "color_harmony": harmony,
        "visual_desirability_score": None,
        "estimated_aesthetic_premium": None,
        "premium_status": "INSUFFICIENT_HISTORY",
        "cluster": None,
        "cluster_status": "NOT_FITTED_NO_MARKET_CLUSTER_HISTORY",
        "image_digest": hashlib.sha256(
            json.dumps(pixels, separators=(",", ":")).encode()
        ).hexdigest(),
    }


def visual_neighbors(
    target: VisualFact, candidates: tuple[VisualFact, ...], at: datetime, limit=10
):
    if max(target.observed_at, target.ingested_at) > at:
        return []
    result: list[dict[str, Any]] = []
    for candidate in candidates:
        if (
            candidate.gift_id == target.gift_id
            or max(candidate.observed_at, candidate.ingested_at) > at
        ):
            continue
        if (candidate.embedding_model, candidate.embedding_version, candidate.feature_version) != (
            target.embedding_model,
            target.embedding_version,
            target.feature_version,
        ) or len(candidate.vector) != len(target.vector):
            continue
        dot = sum(a * b for a, b in zip(target.vector, candidate.vector, strict=True))
        norm = math.sqrt(sum(a * a for a in target.vector) * sum(b * b for b in candidate.vector))
        result.append(
            {
                "gift_id": candidate.gift_id,
                "cosine_similarity": dot / norm,
                "embedding_model": candidate.embedding_model,
                "embedding_version": candidate.embedding_version,
            }
        )
    return sorted(result, key=lambda r: (-r["cosine_similarity"], r["gift_id"]))[:limit]
