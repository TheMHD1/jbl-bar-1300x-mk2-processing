"""Estimate a bounded native JBL Bar 1300X custom EQ adjustment."""

import math
from collections.abc import Mapping, Set
from functools import lru_cache
from itertools import product
from numbers import Real
from typing import NamedTuple


SAMPLE_RATE = 48_000
FFT_SIZE = 2_048
FFT_BINS = (1, 2, 3, 4, 5, 6, 8, 11, 15, 21, 30, 43, 60, 85, 121, 171, 241, 341, 426, 512)
FREQUENCIES_HZ = tuple(k * SAMPLE_RATE / FFT_SIZE for k in FFT_BINS)
BAND_FREQUENCIES_HZ = (125, 250, 500, 1_000, 2_000, 4_000, 8_000)
MAX_TARGET_DB = 60.0
MAX_BOOST_DB = 1.6
MAX_LOW_BOOST_DB = 0.15
LOW_BOOST_LIMIT_HZ = 100.0
CHANGE_PENALTY = 0.01

_SCREEN_HZ = tuple(sorted(set((0, 100, 12_000, 16_000, 20_000, 24_000)
                              + FREQUENCIES_HZ + BAND_FREQUENCIES_HZ)))


def _numbers(values, count, name):
    if isinstance(values, (str, bytes, bytearray, Mapping, Set)):
        raise ValueError(f"{name} must be an ordered sequence of {count} numbers")
    try:
        if len(values) != count:
            raise ValueError(f"{name} must have {count} values")
        if any(isinstance(value, bool) or not isinstance(value, Real) for value in values):
            raise ValueError(f"{name} must contain real numbers")
        result = tuple(map(float, values))
    except (TypeError, OverflowError) as exc:
        raise ValueError(f"{name} must be an ordered sequence of {count} finite numbers") from exc
    if not all(map(math.isfinite, result)):
        raise ValueError(f"{name} must contain finite numbers")
    return result


def _trig(frequencies):
    angles = [math.tau * frequency / SAMPLE_RATE for frequency in frequencies]
    return tuple((math.cos(angle), math.sin(angle)) for angle in angles)


def _biquad(band, gain):
    amplitude = 10 ** (gain / 40.0)
    cos_w, sin_w = _BAND_TRIG[band]
    if 0 < band < 6:
        alpha = sin_w / 4.0
        return ((1 + alpha * amplitude, -2 * cos_w, 1 - alpha * amplitude),
                (1 + alpha / amplitude, -2 * cos_w, 1 - alpha / amplitude))

    alpha = sin_w / (2 * 0.707)
    a_plus = amplitude + 1
    a_minus = amplitude - 1
    spread = 2 * math.sqrt(amplitude) * alpha
    if band == 0:
        return ((amplitude * (a_plus - a_minus * cos_w + spread),
                 2 * amplitude * (a_minus - a_plus * cos_w),
                 amplitude * (a_plus - a_minus * cos_w - spread)),
                (a_plus + a_minus * cos_w + spread, -2 * (a_minus + a_plus * cos_w),
                 a_plus + a_minus * cos_w - spread))
    return ((amplitude * (a_plus + a_minus * cos_w + spread),
             -2 * amplitude * (a_minus + a_plus * cos_w),
             amplitude * (a_plus + a_minus * cos_w - spread)),
            (a_plus - a_minus * cos_w + spread, 2 * (a_minus - a_plus * cos_w),
             a_plus - a_minus * cos_w - spread))


def _response(band, gain, trig):
    if gain == 0:
        return (0.0,) * len(trig)
    (b0, b1, b2), (a0, a1, a2) = _biquad(band, gain)
    bs, bd = b0 + b2, b0 - b2
    a_s, ad = a0 + a2, a0 - a2
    return tuple(10 * math.log10(((b1 + bs * cos_w) ** 2 + (bd * sin_w) ** 2)
                                 / ((a1 + a_s * cos_w) ** 2 + (ad * sin_w) ** 2))
                 for cos_w, sin_w in trig)


_BAND_TRIG = _trig(BAND_FREQUENCIES_HZ)
_FIT_TRIG = _trig(FREQUENCIES_HZ)
_SCREEN_TRIG = _trig(_SCREEN_HZ)


@lru_cache(maxsize=1)
def _dense_grid():
    nyquist_bins = (n * SAMPLE_RATE / 32_768 for n in range(16_385))
    low_bins = (n / 4 for n in range(401))
    frequencies = sorted(set(nyquist_bins).union(low_bins, _SCREEN_HZ))
    return _trig(frequencies), sum(frequency <= LOW_BOOST_LIMIT_HZ for frequency in frequencies)


def _difference(band, gain, current, current_response, trig):
    if gain == current:
        return (0.0,) * len(trig)
    return tuple(new - old for new, old in zip(_response(band, gain, trig), current_response))


def _boost(curve, low_count):
    return max(0.0, max(curve)), max(0.0, max(curve[:low_count]))


def _within_bounds(boost):
    return boost[0] <= MAX_BOOST_DB and boost[1] <= MAX_LOW_BOOST_DB


def _mse(curve, target, weights):
    return sum(weight * (achieved - desired) ** 2
               for achieved, desired, weight in zip(curve, target, weights))


class _Choice(NamedTuple):
    gain: float
    penalty: float
    response: tuple
    screen: tuple


def _options(band, current, target, weights):
    fit_reference = _response(band, current, _FIT_TRIG)
    screen_reference = _response(band, current, _SCREEN_TRIG)
    current_steps = round(current * 2)
    low = max(-6, current_steps - 3)
    high = min(6, current_steps + (0 if band == 1 else 3))
    choices = []
    for step in range(low, high + 1):
        gain = step / 2
        choices.append(_Choice(gain, CHANGE_PENALTY * (gain - current) ** 2,
                               _difference(band, gain, current, fit_reference, _FIT_TRIG),
                               _difference(band, gain, current, screen_reference, _SCREEN_TRIG)))
    return sorted(choices, key=lambda choice: choice.penalty + _mse(choice.response, target, weights))


def fit(baseline, target, weights):
    """Return the best modeled native EQ under fixed per-band and response limits.

    Baseline and target are dB values. Target and weights follow FREQUENCIES_HZ.
    Confidence weights are relative. Zero-weight samples do not affect the fit.
    Invalid input raises ValueError. The result contains only JSON-safe types.
    """
    baseline = _numbers(baseline, len(BAND_FREQUENCIES_HZ), "baseline")
    target = _numbers(target, len(FREQUENCIES_HZ), "target")
    weights = _numbers(weights, len(FREQUENCIES_HZ), "weights")
    if any(abs(value) > 3 or not (value * 2).is_integer() for value in baseline):
        raise ValueError("baseline gains must be in [-3, 3] in 0.5 dB steps")
    if any(abs(value) > MAX_TARGET_DB for value in target):
        raise ValueError(f"target values must be within ±{MAX_TARGET_DB:g} dB")
    if any(value < 0 for value in weights):
        raise ValueError("weights must be non-negative")

    positive_weight_bins = sum(value > 0 for value in weights)
    if positive_weight_bins:
        peak_weight = max(weights)
        weights = tuple(value / peak_weight for value in weights)
        total_weight = sum(weights)
        weights = tuple(value / total_weight for value in weights)

    best_gains = baseline
    best_curve = (0.0,) * len(FREQUENCIES_HZ)
    best_boost = (0.0, 0.0)
    before_mse = best_mse = best_score = _mse(best_curve, target, weights)

    if before_mse > CHANGE_PENALTY * 0.5 ** 2:
        bands = range(1, len(BAND_FREQUENCIES_HZ))
        choices = [_options(band, baseline[band], target, weights) for band in bands]
        screen_low_count = sum(frequency <= LOW_BOOST_LIMIT_HZ for frequency in _SCREEN_HZ)

        @lru_cache(maxsize=None)
        def dense_response(band, gain):
            trig, _ = _dense_grid()
            current = baseline[band]
            return _difference(band, gain, current, reference(band), trig)

        @lru_cache(maxsize=None)
        def reference(band):
            trig, _ = _dense_grid()
            return _response(band, baseline[band], trig)

        for candidate in product(*choices):
            penalty = sum(choice.penalty for choice in candidate)
            if penalty >= best_score:
                continue
            curve = tuple(map(sum, zip(*(choice.response for choice in candidate))))
            error = _mse(curve, target, weights)
            score = error + penalty
            if score >= best_score or error >= before_mse:
                continue
            screen = tuple(map(sum, zip(*(choice.screen for choice in candidate))))
            if not _within_bounds(_boost(screen, screen_low_count)):
                continue
            gains = (baseline[0], *(choice.gain for choice in candidate))
            _, dense_low_count = _dense_grid()
            dense = tuple(map(sum, zip(*(dense_response(band, gains[band]) for band in bands))))
            boost = _boost(dense, dense_low_count)
            if _within_bounds(boost):
                best_gains, best_curve, best_boost = gains, curve, boost
                best_mse, best_score = error, score

    return {
        "gains": list(best_gains),
        "predicted_delta_db": list(best_curve),
        "weighted_rmse_before_db": math.sqrt(before_mse),
        "weighted_rmse_after_db": math.sqrt(best_mse),
        "max_boost_db": best_boost[0],
        "max_boost_below_100_db": best_boost[1],
        "positive_weight_bins": positive_weight_bins,
        "changed": best_gains != baseline,
    }
