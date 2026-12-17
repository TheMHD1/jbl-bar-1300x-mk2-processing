#include "../../dsp-lab/blocks.h"
#include "../../dsp-lab/comfort.h"
#include "stage.h"

#include <limits.h>

#if !defined(__arm__) || !defined(__ARM_PCS_VFP) || __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error This adapter uses the pinned little-endian ARM hard-float native stages.
#endif

_Static_assert(N == POST_RENDER_FRAMES, "native period mismatch");
_Static_assert(sizeof(int32_t) == 4, "PCM sample width mismatch");

struct PostRender {
    PostRenderConfig config;
    PostRenderStats stats;
    Blocks main;
    Blocks rear;
    ComfortFilter rear_low[POST_RENDER_CHANNELS];
    ComfortFilter rear_presence[POST_RENDER_CHANNELS];
    float samples[POST_RENDER_CHANNELS][POST_RENDER_FRAMES];
    float previous_gain;
    int native_failed;
};

static int valid_config(const PostRenderConfig *cfg)
{
    const unsigned all_flags = POST_RENDER_VOICE | POST_RENDER_DETAIL |
                               POST_RENDER_REAR_DETAIL | POST_RENDER_REAR_CLARITY;
    return cfg && !(cfg->flags & ~all_flags) &&
           (cfg->program_mask | cfg->lfe_mask | cfg->unknown_mask) == UINT16_MAX &&
           !(cfg->program_mask & cfg->lfe_mask) && !(cfg->program_mask & cfg->unknown_mask) &&
           !(cfg->lfe_mask & cfg->unknown_mask) &&
           !(cfg->center_mask & ~cfg->program_mask) && !(cfg->rear_mask & ~cfg->program_mask) &&
           !(cfg->center_mask & cfg->rear_mask) &&
           (!cfg->center_mask || cfg->center_mask == (1u << 2)) &&
           (!(cfg->flags & POST_RENDER_VOICE) || cfg->center_mask) &&
           (!(cfg->flags & POST_RENDER_DETAIL) || cfg->program_mask) &&
           (!(cfg->flags & (POST_RENDER_REAR_DETAIL | POST_RENDER_REAR_CLARITY)) || cfg->rear_mask);
}

static int open_native(Blocks *dest, int voice, int detail)
{
    Blocks blocks = {0};
    const int result = open_blocks(&blocks, 32, voice, detail);
    if (result) {
        if (result == 5)
            close_blocks(&blocks);
        else if (blocks.lib)
            dlclose(blocks.lib);
        return POST_RENDER_NATIVE;
    }
    *dest = blocks;
    return POST_RENDER_OK;
}

int post_render_open(PostRender **stage, const PostRenderConfig *config)
{
    if (!stage)
        return POST_RENDER_INVALID;
    *stage = NULL;
    if (!valid_config(config))
        return POST_RENDER_INVALID;
    PostRender *candidate = calloc(1, sizeof(*candidate));
    if (!candidate)
        return POST_RENDER_NOMEM;
    candidate->config = *config;
    candidate->stats = (PostRenderStats){1.f, 1.f, 1.f, 0};
    const int voice = !!(config->flags & POST_RENDER_VOICE);
    const int detail = !!(config->flags & POST_RENDER_DETAIL);
    if (((voice || detail) && open_native(&candidate->main, voice, detail)) ||
        ((config->flags & POST_RENDER_REAR_DETAIL) && open_native(&candidate->rear, 0, 1))) {
        post_render_close(candidate);
        return POST_RENDER_NATIVE;
    }
    *stage = candidate;
    return POST_RENDER_OK;
}

void post_render_close(PostRender *stage)
{
    if (!stage)
        return;
    if (stage->rear.lib)
        close_blocks(&stage->rear);
    if (stage->main.lib)
        close_blocks(&stage->main);
    free(stage);
}

static unsigned detail_step(float gain)
{
    if (gain <= 0.00001f)
        return 0;
    const float db = 20.f * log10f(gain);
    /* Nearest native step in dB. At the exact midpoint use the upper step. */
    unsigned step = 1;
    while (step < 32 && db >= (volume_db[step] + volume_db[step + 1]) * 0.5f)
        ++step;
    return step;
}

static int set_volume(PostRender *stage, float gain)
{
    if (gain == stage->previous_gain)
        return POST_RENDER_OK;
    const float inverse = 1.f / gain;
    const unsigned step = detail_step(gain);
    Blocks *main = &stage->main;
    Blocks *rear = &stage->rear;
    if (((stage->config.flags & POST_RENDER_VOICE) && main->parameter(main->core, 0x58, &inverse)) ||
        ((stage->config.flags & POST_RENDER_DETAIL) &&
         (main->parameter(main->core, 0x5f, &inverse) || main->parameter(main->core, 0x63, &step))) ||
        ((stage->config.flags & POST_RENDER_REAR_DETAIL) &&
         (rear->parameter(rear->core, 0x5f, &inverse) || rear->parameter(rear->core, 0x63, &step))))
        return POST_RENDER_NATIVE;
    stage->previous_gain = gain;
    stage->stats.detail_step = step;
    return POST_RENDER_OK;
}

static void prepare_native(Blocks *blocks, const PostRender *stage, unsigned mask)
{
    for (unsigned channel = 0; channel < POST_RENDER_CHANNELS; ++channel) {
        if (mask & (1u << channel))
            memcpy(blocks->bus[channel], stage->samples[channel], sizeof(stage->samples[channel]));
        else
            memset(blocks->bus[channel], 0, sizeof(stage->samples[channel]));
    }
}

static float detect_detail(Blocks *blocks, const PostRender *stage, unsigned mask)
{
    prepare_native(blocks, stage, mask);
    blocks->sense_fn(blocks->sense, blocks->bus, POST_RENDER_FRAMES);
    return blocks->bus[32][0];
}

static float rear_clarity(PostRender *stage, unsigned channel, float sample)
{
    /* Same 180 Hz cut and 2 kHz presence lift as the existing lab clarity stage. */
    static const ComfortCoefficients cut = {
        0.998659765081f, -1.9748034909f, 0.976692023782f,
        -1.9748034909f, 0.975351788863f,
    };
    static const ComfortCoefficients presence = {
        1.01826651111f, -1.7038652383f, 0.745704584727f,
        -1.7038652383f, 0.763971095841f,
    };
    sample = comfort_filter(&stage->rear_low[channel], &cut, sample);
    return comfort_filter(&stage->rear_presence[channel], &presence, sample);
}

static int32_t read_pcm(const unsigned char *pcm, size_t word)
{
    int32_t value;
    memcpy(&value, pcm + word * sizeof(value), sizeof(value));
    return value;
}

static void write_pcm(unsigned char *pcm, size_t word, double scaled)
{
    /* The wet bound takes care of audio peaks. The endpoint checks also make
       rounding and conversion defined for the full int32_t range. */
    int32_t value;
    if (scaled >= INT32_MAX)
        value = INT32_MAX;
    else if (scaled <= INT32_MIN)
        value = INT32_MIN;
    else
        value = (int32_t)(scaled >= 0. ? scaled + 0.5 : scaled - 0.5);
    memcpy(pcm + word * sizeof(value), &value, sizeof(value));
}

static int apply_pcm(PostRender *stage, unsigned char *pcm, unsigned mask)
{
    double wet = 1.;
    for (unsigned channel = 0; channel < POST_RENDER_CHANNELS; ++channel) {
        if (!(mask & (1u << channel)))
            continue;
        for (unsigned frame = 0; frame < POST_RENDER_FRAMES; ++frame) {
            const size_t word = frame * POST_RENDER_CHANNELS + channel;
            const int32_t dry = read_pcm(pcm, word);
            const float candidate = stage->samples[channel][frame];
            if (!isfinite(candidate))
                return POST_RENDER_NATIVE;
            if (candidate == (float)dry * 0x1p-31f)
                continue;
            const double requested = (double)candidate * 0x1p31;
            if (requested > INT32_MAX)
                wet = fmin(wet, ((double)INT32_MAX - dry) / (requested - dry));
            else if (requested < INT32_MIN)
                wet = fmin(wet, ((double)INT32_MIN - dry) / (requested - dry));
        }
    }
    stage->stats.wet_fraction = (float)wet;
    if (wet == 0.)
        return POST_RENDER_OK;

    /* One safe wet fraction preserves headroom without attenuating the dry
       signal or modifying protected channels. The whole period is available. */
    for (unsigned channel = 0; channel < POST_RENDER_CHANNELS; ++channel) {
        if (!(mask & (1u << channel)))
            continue;
        for (unsigned frame = 0; frame < POST_RENDER_FRAMES; ++frame) {
            const size_t word = frame * POST_RENDER_CHANNELS + channel;
            const int32_t dry = read_pcm(pcm, word);
            const float candidate = stage->samples[channel][frame];
            if (candidate != (float)dry * 0x1p-31f)
                write_pcm(pcm, word, dry + wet * ((double)candidate * 0x1p31 - dry));
        }
    }
    return POST_RENDER_OK;
}

int post_render_process(PostRender *stage, void *pcm, size_t bytes, float actual_gain)
{
    if (!stage || !pcm || bytes != POST_RENDER_PERIOD_BYTES ||
        !isfinite(actual_gain) || actual_gain > 1.f ||
        (actual_gain != 0.f && actual_gain < 0.00001f))
        return POST_RENDER_INVALID;
    if (stage->native_failed)
        return POST_RENDER_NATIVE;
    const unsigned flags = stage->config.flags;
    const PostRenderStats previous_stats = stage->stats;
    stage->stats = (PostRenderStats){1.f, 1.f, 1.f, stage->stats.detail_step};
    if (!flags || actual_gain == 0.f) {
        stage->stats.detail_step = detail_step(actual_gain);
        /* A following unmuted period must republish the volume metadata. */
        stage->previous_gain = 0.f;
        return POST_RENDER_OK;
    }
    if (set_volume(stage, actual_gain))
        goto native_error;

    const unsigned program = stage->config.program_mask;
    const unsigned rear = stage->config.rear_mask;
    for (unsigned channel = 0; channel < POST_RENDER_CHANNELS; ++channel) {
        if (!(program & (1u << channel)))
            continue;
        for (unsigned frame = 0; frame < POST_RENDER_FRAMES; ++frame) {
            const size_t word = frame * POST_RENDER_CHANNELS + channel;
            stage->samples[channel][frame] = (float)read_pcm(pcm, word) * 0x1p-31f;
        }
    }

    float detail_gain = 1.f;
    if (flags & POST_RENDER_DETAIL)
        detail_gain = detect_detail(&stage->main, stage, program);
    float rear_gain = 1.f;
    if (flags & POST_RENDER_REAR_DETAIL)
        rear_gain = detect_detail(&stage->rear, stage, rear);
    if (!isfinite(detail_gain) || detail_gain < 0.85f || detail_gain > 1.59f ||
        !isfinite(rear_gain) || rear_gain < 0.85f || rear_gain > 1.59f)
        goto native_error;
    stage->stats.program_detail_gain = detail_gain;
    stage->stats.rear_detail_gain = rear_gain;

    const int voice = !!(flags & POST_RENDER_VOICE);
    if (voice) {
        prepare_native(&stage->main, stage, program);
        stage->main.voc_fn(stage->main.voc, stage->main.bus, POST_RENDER_FRAMES);
    }

    unsigned changed = 0;
    for (unsigned channel = 0; channel < POST_RENDER_CHANNELS; ++channel) {
        const unsigned bit = 1u << channel;
        if (!(program & bit))
            continue;
        const float gain = (rear & bit) && (flags & POST_RENDER_REAR_DETAIL)
                         ? fmaxf(detail_gain, rear_gain) : detail_gain;
        const int clarity = !!((rear & bit) && (flags & POST_RENDER_REAR_CLARITY));
        if (!voice && gain == 1.f && !clarity)
            continue;
        changed |= bit;
        float *samples = stage->samples[channel];
        const float *source = voice ? stage->main.bus[POST_RENDER_CHANNELS + channel] : samples;
        for (unsigned frame = 0; frame < POST_RENDER_FRAMES; ++frame) {
            const float sample = source[frame] * gain;
            samples[frame] = clarity ? rear_clarity(stage, channel, sample) : sample;
        }
    }
    if (apply_pcm(stage, pcm, changed))
        goto native_error;
    return POST_RENDER_OK;

native_error:
    stage->stats = previous_stats;
    stage->native_failed = 1;
    return POST_RENDER_NATIVE;
}

PostRenderStats post_render_stats(const PostRender *stage)
{
    return stage ? stage->stats : (PostRenderStats){1.f, 1.f, 1.f, 0};
}
