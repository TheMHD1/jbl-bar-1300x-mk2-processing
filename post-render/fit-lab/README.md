# Bounded native EQ fit

`fit.py` estimates a seven-band JBL Bar 1300X custom EQ for a measured target. It runs with the Python standard library. For example, pass the current native gains, an array of desired dB changes relative to that sound, and a confidence array to `fit(baseline, target, weights)`.

The seven `baseline` entries are in frequency order and must be in −3 to +3 dB in 0.5 dB steps. The fitter preserves 125 Hz, permits a −1.5 to 0 dB change at 250 Hz, and permits up to ±1.5 dB change per remaining band. `target` accepts finite values in ±60 dB. `weights` accepts finite non-negative numbers in matching order. Use weight `0` for a bin with insufficient measurement confidence. The result is a JSON-ready dictionary containing absolute `gains`, the `predicted_delta_db` row, `weighted_rmse_before_db` and `weighted_rmse_after_db`, `max_boost_db` and `max_boost_below_100_db`, `positive_weight_bins`, and `changed`. Malformed input raises `ValueError`. With zero confidence everywhere, the result preserves the baseline and reports both errors as 0.

The 20 target and weight entries follow `FFT_BINS` at 48 kHz with a 2048-sample FFT. Use `FREQUENCIES_HZ` to line up measurements, with `f = k × 23.4375 Hz` for each bin `k`.

```text
1, 2, 3, 4, 5, 6, 8, 11, 15, 21, 30, 43, 60, 85, 121, 171, 241, 341, 426, 512
```

## Response and objective

The stock bands are a 125 Hz low shelf, peaks at 250, 500, 1,000, 2,000 and 4,000 Hz, and an 8 kHz high shelf. Both shelves use Q = 0.707 and the peaks use Q = 2. The fitter represents all seven as 48 kHz RBJ biquads. It uses `A = 10^(gain/40)`, `ω₀ = 2πf₀/48000`, and `α = sin(ω₀)/(2Q)`. For shelves, it substitutes that Q-based `α` into the RBJ shelf equations, with `2√A × α` in the coefficients. [Stock frequencies and firmware evidence](../../docs/DSP-PIPELINE.md)

The predicted change at `f` is `Σ 20 log10(|Hᵢ(f; candidateᵢ) / Hᵢ(f; baselineᵢ)|)`. This accounts for the gain dependence of each biquad’s response and cancels the unchanged low shelf. The search enumerates the allowed half-dB settings. It minimizes weighted mean squared residual plus `0.01 × Σ(candidateᵢ − baselineᵢ)²`. Weights are normalized to sum to one. No change is the starting solution, so any returned change strictly reduces the modeled weighted error and beats the baseline after the movement penalty.

Each candidate that can win must satisfy a sampled peak of +1.6 dB from DC through Nyquist and a sampled peak of +0.15 dB through 100 Hz. The dense grid uses a 32,768-point FFT spacing, an additional 0.25 Hz grid through 100 Hz, and includes the fit frequencies and exact band centers. The returned peak fields are measured from this dense model with a floor of zero.

The original firmware audit confirms the filter table. The 48 kHz RBJ model approximates the deployed SHARC response. The audit shows gain-dependent coefficient branches in the separate ARM bass-management library, and the SHARC coefficient routine and per-channel routing remain unverified. The sampled limits bound the model at sampled frequencies. The bar’s measured response, actual headroom and HDMI format handling remain outside this fitter.

## Verification

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s post-render/fit-lab -v
```

The tests use SciPy to perform an independent prewarped bilinear transform on analog prototypes and evaluate the realized cascade using `freqz`. They compare every stock band across cuts, boosts and unity, recover a known relative target under a non-flat baseline, and check combined response caps on a separate 0.25 Hz grid through 24 kHz. They also check the native step limits, confidence weighting and invalid input. Six tests passed with SciPy 1.16.3. Synthetic active fits took approximately 0.3–0.55 seconds on the development host.
