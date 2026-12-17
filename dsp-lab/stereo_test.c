#include "stereo.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

enum { RATE = 48000, COUNT = RATE, START = RATE / 2 };

static float input[2 * COUNT];
static float channels[STEREO51_CHANNELS][COUNT];
static float chunked[STEREO51_CHANNELS][COUNT];
static float *const output[STEREO51_CHANNELS] = {
    channels[0], channels[1], channels[2], channels[3], channels[4], channels[5],
};
static int failures;

static void check(int pass, const char *description)
{
    if (!pass) {
        fprintf(stderr, "FAIL %s\n", description);
        ++failures;
    }
}

static float sine(unsigned frequency, size_t frame)
{
    return (float)sin(6.283185307179586 * frequency * (double)frame / RATE);
}

static void run(const char *name)
{
    Stereo51 state = {0};
    stereo51_process(&state, input, COUNT, output);

    float fold_peak = 0.0f;
    float front_bound_error = 0.0f;
    float lfe_peak = 0.0f;
    int finite = 1;
    for (size_t i = 0; i < COUNT; ++i) {
        const float fc = channels[STEREO51_FC][i];
        const float fl = channels[STEREO51_FL][i];
        const float fr = channels[STEREO51_FR][i];
        const float peak = fmaxf(fabsf(input[2 * i]), fabsf(input[2 * i + 1]));
        const float dry_l = fl + 0.7071067812f * fc;
        const float dry_r = fr + 0.7071067812f * fc;
        fold_peak = fmaxf(fold_peak, fabsf(dry_l - input[2 * i]));
        fold_peak = fmaxf(fold_peak, fabsf(dry_r - input[2 * i + 1]));
        front_bound_error = fmaxf(front_bound_error, fmaxf(fabsf(fl), fabsf(fr)) - peak);
        lfe_peak = fmaxf(lfe_peak, fabsf(channels[STEREO51_LFE][i]));
        for (int channel = 0; channel < STEREO51_CHANNELS; ++channel) {
            finite &= isfinite(channels[channel][i]);
        }
    }
    printf("%-14s front fold error %.2g   center gain %.5f   rear gain %.5f\n",
           name, fold_peak, state.center_gain, state.surround_gain);
    check(finite && fold_peak < 1.3e-7f && front_bound_error < 1.3e-7f && lfe_peak == 0.0f,
          "finite audio, unity FL/FR/FC fold, front bound, and exact LFE zero");
}

static double rms(int channel)
{
    double sum = 0.0;
    for (size_t i = START; i < COUNT; ++i) {
        const double value = channels[channel][i];
        sum += value * value;
    }
    return sqrt(sum / (COUNT - START));
}

static double tone_amplitude(int channel, unsigned frequency)
{
    double sum = 0.0;
    for (size_t i = START; i < COUNT; ++i) {
        sum += channels[channel][i] * sine(frequency, i);
    }
    return 2.0 * sum / (COUNT - START);
}

static double surround_correlation(void)
{
    double cross = 0.0;
    for (size_t i = START; i < COUNT; ++i) {
        cross += (double)channels[STEREO51_SL][i] * channels[STEREO51_SR][i];
    }
    return cross / (COUNT - START) / (rms(STEREO51_SL) * rms(STEREO51_SR));
}

int main(void)
{
    run("silence");
    for (int c = 0; c < STEREO51_CHANNELS; ++c) {
        check(rms(c) == 0.0, "silence is exact");
    }

    for (size_t i = 0; i < COUNT; ++i) {
        input[2 * i] = input[2 * i + 1] = 0.5f * sine(710, i);
    }
    run("dual mono");
    check(fabs(tone_amplitude(STEREO51_FC, 710) - 0.46) < 0.00003, "settled mono center coefficient 0.92");
    check(rms(STEREO51_SL) == 0.0 && rms(STEREO51_SR) == 0.0, "mono has zero ambience");
    Stereo51 transition = {0};
    stereo51_process(&transition, input, 432, output);
    check(transition.center_gain > 0.57f && transition.center_gain < 0.59f,
          "center reaches about 63% of target after 9 ms");
    stereo51_process(&transition, input + 864, START - 432, output);

    for (size_t i = 0; i < COUNT; ++i) {
        input[2 * i + 1] = i < START ? input[2 * i] : 0.0f;
    }
    run("mono to left");
    int exact = 1;
    for (size_t i = START; i < COUNT; ++i) {
        exact &= channels[STEREO51_FC][i] == 0.0f && channels[STEREO51_FR][i] == 0.0f &&
                 channels[STEREO51_FL][i] == input[2 * i];
    }
    check(exact, "hard-pan transition preserves fronts immediately");
    check(rms(STEREO51_SL) < 0.0001 && rms(STEREO51_SR) < 0.0001, "one-sided signal suppresses rear activity");
    stereo51_process(&transition, input + 2 * START, 2160, output);
    check(transition.center_gain < 0.6f && transition.center_gain > 0.2f,
          "center envelope releases gradually behind the immediate hard-pan guard");

    for (size_t i = 0; i < COUNT; ++i) {
        input[2 * i] = 0.0f;
        input[2 * i + 1] = 0.6f * sine(680, i);
    }
    run("hard right");
    exact = 1;
    for (size_t i = 0; i < COUNT; ++i) {
        exact &= channels[STEREO51_FC][i] == 0.0f && channels[STEREO51_FL][i] == 0.0f &&
                 channels[STEREO51_FR][i] == input[2 * i + 1];
    }
    check(exact, "right-only source has exact routing");
    check(rms(STEREO51_SL) == 0.0 && rms(STEREO51_SR) == 0.0, "right-only source has exact zero ambience");

    for (size_t i = 0; i < COUNT; ++i) {
        input[2 * i] = 0.4f * sine(720, i);
        input[2 * i + 1] = input[2 * i] * 0.25f;
    }
    run("12 dB pan");
    check(rms(STEREO51_FC) == 0.0, "a 12 dB level imbalance stays out of center");

    for (size_t i = 0; i < COUNT; ++i) {
        input[2 * i] = 0.45f * sine(520, i) + 0.3f * sine(1420, i);
        input[2 * i + 1] = -input[2 * i];
    }
    run("anti-phase");
    check(rms(STEREO51_FC) == 0.0, "anti-phase has zero center");
    check(rms(STEREO51_SL) > 0.008 && rms(STEREO51_SL) < 0.04 &&
          rms(STEREO51_SR) > 0.008 && rms(STEREO51_SR) < 0.04, "anti-phase rear energy is bounded");
    check(fabs(surround_correlation()) < 0.98, "surround all-passes avoid a perfectly inverse rear pair");

    for (size_t i = 0; i < COUNT; ++i) {
        input[2 * i] = 0.45f * sine(697, i);
        input[2 * i + 1] = 0.45f * sine(1147, i);
    }
    run("uncorrelated");
    check(rms(STEREO51_FC) < 0.01, "independent tones do not raise center");
    check(rms(STEREO51_SL) > 0.025 && rms(STEREO51_SR) > 0.025, "independent tones supply ambient rears");

    for (size_t i = 0; i < COUNT; ++i) {
        const float common = 0.28f * sine(715, i);
        input[2 * i] = common + 0.15f * sine(491, i);
        input[2 * i + 1] = common + 0.15f * sine(1233, i);
    }
    run("common + bed");
    printf("mixed fixture center 715 Hz amplitude %.7f; left-only 491 Hz leakage %.7f\n",
           tone_amplitude(STEREO51_FC, 715), tone_amplitude(STEREO51_FC, 491));
    check(tone_amplitude(STEREO51_FC, 715) > 0.20, "common component survives a stereo bed");
    check(tone_amplitude(STEREO51_FC, 491) < 0.075, "private tone stays below the common center component");

    for (size_t i = 0; i < COUNT; ++i) {
        const float common = 0.28f * sine(715, i);
        input[2 * i] = common + 0.15f * sine(491, i);
        input[2 * i + 1] = common;
    }
    run("common + left");
    printf("one-sided bed center 715 Hz amplitude %.7f; left-only 491 Hz leakage %.7f\n",
           tone_amplitude(STEREO51_FC, 715), tone_amplitude(STEREO51_FC, 491));
    check(tone_amplitude(STEREO51_FC, 715) > 0.23, "common component survives a left-only bed");
    check(fabs(tone_amplitude(STEREO51_FC, 491)) < 0.025, "regression rejects left-only content in the center");

    uint32_t random = 0x74e937c5u;
    for (size_t i = 0; i < 2 * COUNT; ++i) {
        random = random * 1664525u + 1013904223u;
        input[i] = (float)(random >> 8) * (2.0f / 16777215.0f) - 1.0f;
    }
    run("bounded noise");
    Stereo51 state = {0};
    size_t done = 0;
    while (done < COUNT) {
        size_t frames = done % 257 + 1;
        if (frames > COUNT - done) {
            frames = COUNT - done;
        }
        float *planes[STEREO51_CHANNELS];
        for (int c = 0; c < STEREO51_CHANNELS; ++c) {
            planes[c] = chunked[c] + done;
        }
        stereo51_process(&state, input + 2 * done, frames, planes);
        done += frames;
    }
    check(memcmp(channels, chunked, sizeof(channels)) == 0, "chunk divisions have bit-exact output");
    int within_bounds = 1;
    for (size_t i = 0; i < COUNT; ++i) {
        within_bounds &= fabsf(channels[STEREO51_FC][i]) <= 0.920001f &&
                         fabsf(channels[STEREO51_SL][i]) < 0.898f && fabsf(channels[STEREO51_SR][i]) < 0.898f;
    }
    check(within_bounds, "normalized center and rear sample peak bounds");

    return failures != 0;
}
