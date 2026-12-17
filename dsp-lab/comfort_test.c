#include "comfort.h"

#include <assert.h>
#include <math.h>
#include <stdio.h>

enum { sample_rate = 48000, block_size = 256 };
enum { bass_focus = 1, rear_clarity = 2 };

static void measure_tone(int channels, int stages, int hz, double change[8])
{
    ComfortState state = {0};
    double reference = 0., cosine[8] = {0}, sine[8] = {0};
    const double radians = 2. * acos(-1.) * hz / sample_rate;
    const int warm_frames = 32 * block_size;
    const int total_frames = warm_frames + sample_rate;
    for (int block = 0; block * block_size < total_frames; ++block) {
        for (int i = 0; i < block_size; ++i) {
            const int frame = block * block_size + i;
            if (frame >= total_frames)
                break;
            const double phase = radians * frame;
            const double sin_phase = sin(phase);
            const float sample = 0.1f * (float)sin_phase;
            float s[8] = {0};
            for (int channel = 0; channel < 8; ++channel)
                s[channel] = channel < channels ? sample : 123.f;
            if (stages & bass_focus)
                comfort_bass_focus(&state, s, channels);
            if (stages & rear_clarity)
                comfort_rear_clarity(&state, s, channels);
            assert(s[2] == sample && s[3] == sample);
            if (!(stages & bass_focus))
                assert(s[0] == sample && s[1] == sample);
            for (int channel = channels; channel < 8; ++channel)
                assert(s[channel] == 123.f);
            if (frame < warm_frames)
                continue;
            const double cos_phase = cos(phase);
            reference += sample * sin_phase;
            for (int channel = 0; channel < channels; ++channel) {
                cosine[channel] += s[channel] * cos_phase;
                sine[channel] += s[channel] * sin_phase;
            }
        }
    }
    for (int channel = 0; channel < channels; ++channel)
        change[channel] = 20. * log10(hypot(cosine[channel], sine[channel]) / reference);
}

static void check_tone_shaping(int channels)
{
    double bass[8], low_rear[8], presence[8], combined[8], deep[8];
    measure_tone(channels, bass_focus, 180, bass);
    measure_tone(channels, rear_clarity, 180, low_rear);
    measure_tone(channels, rear_clarity, 2000, presence);
    measure_tone(channels, bass_focus | rear_clarity, 180, combined);
    measure_tone(channels, bass_focus | rear_clarity, 60, deep);
    for (int channel = 0; channel < channels; ++channel) {
        if (channel == 2 || channel == 3)
            continue;
        assert(fabs(bass[channel] + 1.50) < 0.02);
        assert(deep[channel] < 0.);
        if (channel >= 4) {
            assert(fabs(low_rear[channel] + 1.0) < 0.04);
            assert(fabs(presence[channel] - 1.25) < 0.04);
            assert(fabs(combined[channel] + 2.50) < 0.04);
        }
    }
    printf("%dch tone: bass 180 Hz %.3f dB, rear 180 Hz %.3f dB, rear 2 kHz %+.3f dB, both 180 Hz %.3f dB\n",
           channels, bass[0], low_rear[4], presence[4], combined[4]);
}

static void check_impulse_isolation(int channels)
{
    ComfortState state = {0};
    const int excited = channels - 1;
    for (int frame = 0; frame < block_size * 32; ++frame) {
        float s[8] = {0};
        if (frame == 0)
            s[excited] = 1.f;
        comfort_bass_focus(&state, s, channels);
        comfort_rear_clarity(&state, s, channels);
        if (frame == 0)
            assert(s[excited] > 1.f && s[excited] < 1.02f);
        for (int channel = 0; channel < channels; ++channel) {
            if (channel != excited)
                assert(s[channel] == 0.f);
            assert(isfinite(s[channel]));
        }
    }
}

static void check_night_cinema(int channels)
{
    ComfortState state = {0};
    for (int frame = 0; frame < block_size; ++frame) {
        const float sample = frame == 63 ? -0.99f : 0.1f;
        float s[8] = {sample, -0.05f, 0.03f, 0.02f, 0.01f, 0.f, 123.f, -123.f};
        if (channels == 8)
            s[6] = s[7] = 0.f;
        comfort_night_cinema(&state, s, channels);
        assert(s[0] == sample && s[1] == -0.05f);
        if (channels == 6)
            assert(s[6] == 123.f && s[7] == -123.f);
    }

    int first_db = -1;
    int third_db = -1;
    int recovered = -1;
    float gain = 1.f;
    for (int frame = 0; frame < 12000; ++frame) {
        const float pcm[8] = {-0.9f, 0.10f, 0.04f, 0.15f, -0.05f, 0.f, 0.07f, 0.09f};
        float s[8];
        for (int channel = 0; channel < 8; ++channel)
            s[channel] = pcm[channel];
        comfort_night_cinema(&state, s, channels);
        const float last_gain = gain;
        gain = s[0] / pcm[0];
        assert(gain <= 1.f && gain > 0.42f);
        assert(fabsf(gain - last_gain) < 0.002f);
        for (int channel = 0; channel < channels; ++channel)
            assert(fabsf(s[channel] - pcm[channel] * gain) < 2e-7f);
        for (int channel = channels; channel < 8; ++channel)
            assert(s[channel] == pcm[channel]);
        if (first_db < 0 && gain <= 0.89125094f)
            first_db = frame;
        if (third_db < 0 && gain <= 0.70794578f)
            third_db = frame;
    }
    assert(first_db > 0 && first_db < 480);
    assert(third_db > first_db && third_db < 960);
    assert(fabsf(gain - 0.536f) < 5e-5f);
    const double steady_db = 20. * log10(gain);
    for (int frame = 0; frame < sample_rate; ++frame) {
        float s[8] = {0.05f};
        const float last_gain = gain;
        comfort_night_cinema(&state, s, channels);
        gain = s[0] / 0.05f;
        assert(gain >= last_gain && gain <= 1.f);
        if (recovered < 0 && gain >= 0.99f)
            recovered = frame;
    }
    assert(recovered > sample_rate / 4 && recovered < sample_rate);
    printf("%dch night: loud step %+.3f dB steady, 1 dB at %.2f ms, 3 dB at %.2f ms, 99%% release at %.2f ms\n",
           channels, steady_db, first_db / 48., third_db / 48., recovered / 48.);
}

static void check_lfe_linkage_and_ripple(void)
{
    ComfortState state = {0};
    /* A loud 50 Hz tone on LFE drives one gain for all channels. */
    float min_gain = 1.f;
    float max_gain = 0.f;
    for (int frame = 0; frame < sample_rate; ++frame) {
        const float bass = 0.9f * (float)sin(2. * acos(-1.) * 50 * frame / sample_rate);
        float s[8] = {0.04f, -0.04f, 0.03f, bass};
        comfort_night_cinema(&state, s, 8);
        const float gain = s[0] / 0.04f;
        assert(s[1] == -s[0] && fabsf(s[3] - bass * gain) < 2e-7f);
        if (frame >= sample_rate / 2) {
            min_gain = fminf(min_gain, gain);
            max_gain = fmaxf(max_gain, gain);
        }
    }
    const double ripple = 20. * log10(max_gain / min_gain);
    assert(max_gain < 0.8f && ripple < 0.2);
    printf("50 Hz LFE ripple: %.4f dB peak to peak\n", ripple);
}

int main(void)
{
    for (int channels = 6; channels <= 8; channels += 2) {
        check_tone_shaping(channels);
        check_impulse_isolation(channels);
        check_night_cinema(channels);
    }
    check_lfe_linkage_and_ripple();
    return 0;
}
