#ifndef JBL_POST_RENDER_STAGE_H
#define JBL_POST_RENDER_STAGE_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
    POST_RENDER_CHANNELS = 16,
    POST_RENDER_FRAMES = 256,
    POST_RENDER_PERIOD_BYTES = POST_RENDER_CHANNELS * POST_RENDER_FRAMES * 4,
};

enum {
    POST_RENDER_VOICE        = 1u << 0,
    POST_RENDER_DETAIL       = 1u << 1,
    POST_RENDER_REAR_DETAIL  = 1u << 2,
    POST_RENDER_REAR_CLARITY = 1u << 3,
};

enum {
    POST_RENDER_OK = 0,
    POST_RENDER_INVALID = -1,
    POST_RENDER_NOMEM = -2,
    POST_RENDER_NATIVE = -3,
};

typedef struct {
    uint16_t program_mask;
    uint16_t center_mask;
    uint16_t rear_mask;
    uint16_t lfe_mask;
    uint16_t unknown_mask;
    unsigned flags;
} PostRenderConfig;

typedef struct {
    float program_detail_gain;
    float rear_detail_gain;
    float wet_fraction;
    unsigned detail_step;
} PostRenderStats;

typedef struct PostRender PostRender;

/* The caller must verify the pinned native library before loading active stages. */
int post_render_open(PostRender **stage, const PostRenderConfig *config);

/* Process one 48 kHz, S32_LE period. The byte buffer may be unaligned.
   actual_post_volume_gain is a measured linear multiplier (1e-5 to 1), or 0 at mute.
   A rejected period leaves PCM unchanged. Use one context per serialized stream. */
int post_render_process(PostRender *stage, void *pcm, size_t bytes, float actual_post_volume_gain);

PostRenderStats post_render_stats(const PostRender *stage);
void post_render_close(PostRender *stage);

#ifdef __cplusplus
}
#endif
#endif
