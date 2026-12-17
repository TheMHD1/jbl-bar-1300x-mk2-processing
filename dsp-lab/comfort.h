#ifndef JBL_COMFORT_H
#define JBL_COMFORT_H

/* Optional 48 kHz PCM stages. Use a zero-initialized state for each stream.
   FFmpeg order is FL FR FC LFE SL SR for 6, or FL FR FC LFE BL BR SL SR for 8. */
typedef struct {
    float z1, z2;
} ComfortFilter;

typedef struct {
    ComfortFilter bass[8];
    ComfortFilter rear_low[4];
    ComfortFilter rear_presence[4];
    float peak_envelope;
    float attenuation;
} ComfortState;

typedef struct {
    float b0, b1, b2, a1, a2;
} ComfortCoefficients;

static inline float comfort_filter(ComfortFilter *state,
                                   const ComfortCoefficients *coeff, float sample)
{
    if (sample == 0.f && state->z1 > -1e-20f && state->z1 < 1e-20f &&
        state->z2 > -1e-20f && state->z2 < 1e-20f) {
        state->z1 = state->z2 = 0.f;
        return 0.f;
    }
    const float output = coeff->b0 * sample + state->z1;
    state->z1 = coeff->b1 * sample - coeff->a1 * output + state->z2;
    state->z2 = coeff->b2 * sample - coeff->a2 * output;
    return output;
}

static inline void comfort_bass_focus(ComfortState *state, float s[8], int channels)
{
    if (channels != 6 && channels != 8)
        return;

    /* Normalized peaking biquad. 180 Hz, Q 1, -1.5 dB. */
    static const ComfortCoefficients cut = {
        0.997988983497f, -1.97409307327f, 0.976652190497f,
        -1.97409307327f, 0.974641173994f,
    };
    s[0] = comfort_filter(&state->bass[0], &cut, s[0]);
    s[1] = comfort_filter(&state->bass[1], &cut, s[1]);
    for (int channel = 4; channel < channels; ++channel)
        s[channel] = comfort_filter(&state->bass[channel], &cut, s[channel]);
}

static inline void comfort_rear_clarity(ComfortState *state, float s[8], int channels)
{
    if (channels != 6 && channels != 8)
        return;

    /* Slots 4 onward are existing surround channels in both layouts. */
    static const ComfortCoefficients cut = {
        0.998659765081f, -1.9748034909f, 0.976692023782f,
        -1.9748034909f, 0.975351788863f,
    }; /* 180 Hz, Q 1, -1 dB. */
    static const ComfortCoefficients presence = {
        1.01826651111f, -1.7038652383f, 0.745704584727f,
        -1.7038652383f, 0.763971095841f,
    }; /* 2 kHz, Q 0.9, +1.25 dB. */
    for (int channel = 4; channel < channels; ++channel) {
        const int rear = channel - 4;
        const float cut_sample = comfort_filter(&state->rear_low[rear], &cut, s[channel]);
        s[channel] = comfort_filter(&state->rear_presence[rear], &presence, cut_sample);
    }
}

static inline void comfort_night_cinema(ComfortState *state, float s[8], int channels)
{
    if (channels != 6 && channels != 8)
        return;

    float peak = 0.f;
    for (int channel = 0; channel < channels; ++channel) {
        const float magnitude = s[channel] < 0.f ? -s[channel] : s[channel];
        if (magnitude > peak)
            peak = magnitude;
    }

    /* One-pole coefficients are 1 - exp(-1 / (48000 * time_in_seconds)). */
    const float detector_rate = peak > state->peak_envelope ? 0.00692038751f : 0.000277739201f;
    float envelope = state->peak_envelope + detector_rate * (peak - state->peak_envelope);
    if (envelope < 1e-20f)
        envelope = 0.f;
    state->peak_envelope = envelope;

    /* Soft knee centered at 0.18 with bounds 0.14 and 0.22.
       The output amplitude slope above the knee is 0.42. */
    float target_attenuation = 0.f;
    if (envelope > 0.22f) {
        target_attenuation = 0.58f * ((envelope - 0.18f) / envelope);
    } else if (envelope > 0.14f) {
        const float knee_position = envelope - 0.14f;
        target_attenuation = (0.58f / 0.16f) * knee_position * (knee_position / envelope);
    }

    const float gain_rate = target_attenuation > state->attenuation ? 0.00260077877f : 0.0000946924861f;
    state->attenuation += gain_rate * (target_attenuation - state->attenuation);
    if (target_attenuation == 0.f && state->attenuation < 1e-7f)
        state->attenuation = 0.f;
    const float gain = 1.f - state->attenuation;
    for (int channel = 0; channel < channels; ++channel)
        s[channel] *= gain;
}

#endif
