#ifndef JBL_LAB_STEREO_H
#define JBL_LAB_STEREO_H

#include <math.h>
#include <stddef.h>

enum {
    STEREO51_FL,
    STEREO51_FR,
    STEREO51_FC,
    STEREO51_LFE,
    STEREO51_SL,
    STEREO51_SR,
    STEREO51_CHANNELS,
    STEREO51_LEFT_DELAY = 37,
    STEREO51_RIGHT_DELAY = 53,
};

typedef struct {
    float analysis_low[2];
    float analysis_high[2];
    float analysis_power[2];
    float analysis_cross;
    float fast_power[2];
    float center_gain;
    float center_bias;
    float surround_gain;
    float difference_low;
    float difference_high;
    float left_delay[STEREO51_LEFT_DELAY];
    float right_delay[STEREO51_RIGHT_DELAY];
    unsigned left_index;
    unsigned right_index;
} Stereo51;

static inline float stereo51_smoothstep(float low, float high, float value)
{
    const float t = fminf(1.0f, fmaxf(0.0f, (value - low) / (high - low)));
    return t * t * (3.0f - 2.0f * t);
}

static inline float stereo51_follow(float current, float target, float attack, float release)
{
    return current + (target > current ? attack : release) * (target - current);
}

static inline float stereo51_bandpass(float sample, float *low, float *high,
                                      float low_alpha, float high_alpha)
{
    *low += low_alpha * (sample - *low);
    const float high_passed = sample - *low;
    *high += high_alpha * (high_passed - *high);
    return *high;
}

static inline float stereo51_allpass(float sample, float *delay, unsigned length,
                                     unsigned *index, float feedback)
{
    const float output = delay[*index] - feedback * sample;
    delay[*index] = sample + feedback * output;
    if (++*index == length) {
        *index = 0;
    }
    return output;
}

/*
 * Causal 48 kHz stereo to FL/FR/FC/LFE/SL/SR. Zero-initialize state per stream.
 * Input is finite interleaved stereo. Each output plane has room for frames.
 * Keep input and output planes separate. Any number of frames may be passed.
 */
static inline void stereo51_process(Stereo51 *state, const float *input, size_t frames,
                                    float *const output[STEREO51_CHANNELS])
{
    const float power_alpha = 0.0013879248f; /* 15 ms */
    const float fast_alpha = 0.0103626011f;  /* 2 ms */
    const float center_fold = 0.7071067812f;
    for (size_t frame = 0; frame < frames; ++frame) {
        const float left = input[2 * frame];
        const float right = input[2 * frame + 1];
        const float left_band = stereo51_bandpass(left, &state->analysis_low[0],
                                                  &state->analysis_high[0],
                                                  0.0232865296f, 0.4451450898f);
        const float right_band = stereo51_bandpass(right, &state->analysis_low[1],
                                                   &state->analysis_high[1],
                                                   0.0232865296f, 0.4451450898f);
        state->analysis_power[0] += power_alpha * (left_band * left_band - state->analysis_power[0]);
        state->analysis_power[1] += power_alpha * (right_band * right_band - state->analysis_power[1]);
        state->analysis_cross += power_alpha * (left_band * right_band - state->analysis_cross);
        state->fast_power[0] += fast_alpha * (left * left - state->fast_power[0]);
        state->fast_power[1] += fast_alpha * (right * right - state->fast_power[1]);

        const float power = state->analysis_power[0] + state->analysis_power[1] + 1.0e-10f;
        const float strength = fminf(1.0f, fmaxf(-1.0f, 2.0f * state->analysis_cross / power));
        const float balance = 2.0f * fminf(state->analysis_power[0], state->analysis_power[1]) / power;
        const float center_target = 0.92f * stereo51_smoothstep(0.20f, 0.78f, strength) *
                                    stereo51_smoothstep(0.40f, 0.86f, balance);
        state->center_gain = stereo51_follow(state->center_gain, center_target,
                                             0.0023121377f, 0.0004628558f); /* 9 / 45 ms */

        /* Prefer the quieter channel when asymmetry is carried by the difference signal. */
        const float difference_power = (1.0f - strength) * power;
        const float bias = (state->analysis_power[0] - state->analysis_power[1]) /
                           (difference_power + 0.02f * power);
        const float bias_target = fminf(1.0f, fmaxf(-1.0f, bias));
        state->center_bias += power_alpha * (bias_target - state->center_bias);
        const float mid = 0.5f * (left + right);
        const float side = 0.5f * (left - right);
        float common = mid - state->center_bias * side;
        if ((left < 0.0f) != (right < 0.0f)) {
            common = fminf(fmaxf(0.0f, mid), fmaxf(fminf(0.0f, mid), common));
        }

        const float abs_left = fabsf(left);
        const float abs_right = fabsf(right);
        const float sample_support = fminf(abs_left, abs_right) /
                                     (fmaxf(abs_left, abs_right) + 1.0e-12f);
        const float center = state->center_gain * stereo51_smoothstep(0.015f, 0.12f, sample_support) * common;
        output[STEREO51_FL][frame] = left - center_fold * center;
        output[STEREO51_FR][frame] = right - center_fold * center;
        output[STEREO51_FC][frame] = center;
        output[STEREO51_LFE][frame] = 0.0f;

        const float difference_fraction = 0.5f * (1.0f - strength);
        const float anti_phase = 1.0f - 0.75f * stereo51_smoothstep(0.25f, 0.80f, -strength);
        const float surround_target = 0.22f * stereo51_smoothstep(0.12f, 0.60f, balance) *
                                      stereo51_smoothstep(0.08f, 0.45f, difference_fraction) * anti_phase;
        state->surround_gain = stereo51_follow(state->surround_gain, surround_target,
                                               0.0008676789f, 0.0001735960f); /* 24 / 120 ms */
        const float fast_balance = 2.0f * fminf(state->fast_power[0], state->fast_power[1]) /
                                   (state->fast_power[0] + state->fast_power[1] + 1.0e-10f);
        const float gain = state->surround_gain * stereo51_smoothstep(0.08f, 0.55f, fast_balance);
        const float difference = stereo51_bandpass(side, &state->difference_low,
                                                   &state->difference_high,
                                                   0.0258402153f, 0.5440618722f);
        const float surround_left = stereo51_allpass(difference, state->left_delay,
            STEREO51_LEFT_DELAY, &state->left_index, 0.45f);
        const float surround_right = stereo51_allpass(difference, state->right_delay,
            STEREO51_RIGHT_DELAY, &state->right_index, 0.52f);
        output[STEREO51_SL][frame] = gain * surround_left;
        output[STEREO51_SR][frame] = -gain * surround_right;
    }
}

#endif
