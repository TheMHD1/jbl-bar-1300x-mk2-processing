#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

enum {
    CHANNELS = 16,
    FRAMES = 256,
    DEVICES = 10,
    LFE = 3,
};

struct flex_slot {
    uint32_t channel_type;
    uint32_t output_slot;
};

struct flex_device {
    uint32_t id;
    uint32_t product_id;
    uint32_t other_fields[6];
    float azimuth_degrees;
    uint32_t other_field;
    uint32_t channel_count;
    struct flex_slot channels[CHANNELS];
};

struct flex_group {
    uint32_t version;
    uint32_t mode;
    uint32_t device_count;
    struct flex_device devices[DEVICES];
};

_Static_assert(sizeof(float) == 4, "The Flex ABI uses IEEE float32");
_Static_assert(sizeof(struct flex_device) == 172, "Unexpected Flex device layout");
_Static_assert(offsetof(struct flex_device, azimuth_degrees) == 32, "Incorrect azimuth offset");
_Static_assert(offsetof(struct flex_device, channels) == 44, "Incorrect channel offset");
_Static_assert(sizeof(struct flex_group) == 1732, "Unexpected Flex group layout");

extern void *FlexRenderer_newModule(void);
extern int FlexRenderer_initModule(const struct flex_group *group, int frames, void *context);
extern int FlexRenderer_getMode(void *context);
extern int FlexRenderer_getValidOutputChannelNum(void *context);
extern int FlexRenderer_calcModule(float *input[CHANNELS], float *output[CHANNELS], void *context);
extern void FlexRenderer_endModule(void *context);

static const struct flex_group stereo = {
    .version = 2,
    .mode = 2,
    .device_count = 2,
    .devices = {
        {.id = 1, .product_id = 28, .azimuth_degrees = -30.0f, .channel_count = 1, .channels = {{2, 0}}},
        {.id = 2, .product_id = 28, .azimuth_degrees = 30.0f, .channel_count = 1, .channels = {{2, 1}}},
    },
};

static const struct flex_group surround = {
    .version = 2,
    .mode = 1,
    .device_count = 5,
    .devices = {
        {.id = 1, .product_id = 28, .azimuth_degrees = -30.0f, .channel_count = 1, .channels = {{2, 0}}},
        {.id = 2, .product_id = 28, .azimuth_degrees = 30.0f, .channel_count = 1, .channels = {{2, 1}}},
        {.id = 3, .product_id = 28, .azimuth_degrees = 0.0f, .channel_count = 1, .channels = {{2, 2}}},
        {.id = 4, .product_id = 28, .azimuth_degrees = -110.0f, .channel_count = 1, .channels = {{2, 6}}},
        {.id = 5, .product_id = 28, .azimuth_degrees = 110.0f, .channel_count = 1, .channels = {{2, 7}}},
    },
};

static int render(const struct flex_group *group, int valid_slots, float row_bound)
{
    float source[CHANNELS][FRAMES] = {{0}};
    float sink[CHANNELS][FRAMES] = {{0}};
    float *input[CHANNELS];
    float *output[CHANNELS];
    const float input_scale = 0.98f / row_bound;
    void *context = FlexRenderer_newModule();
    if (!context) {
        return 1;
    }
    if (FlexRenderer_initModule(group, FRAMES, context) != 0 ||
        FlexRenderer_getMode(context) != (int)group->mode ||
        FlexRenderer_getValidOutputChannelNum(context) != valid_slots) {
        FlexRenderer_endModule(context);
        return 1;
    }

    for (int channel = 0; channel < CHANNELS; ++channel) {
        input[channel] = source[channel];
        output[channel] = sink[channel];
        if (channel != LFE) {
            source[channel][channel] = 0.125f;
        }
    }

    const int expected_result = group->mode == 1 ? valid_slots : 0;
    if (FlexRenderer_calcModule(input, output, context) != expected_result) {
        FlexRenderer_endModule(context);
        return 1;
    }

    float measured_row_bound = 0.0f;
    int occupied_slots = 0;
    int valid_matrix = sink[0][0] == 0.125f && sink[1][1] == 0.125f;
    for (int out = 0; out < CHANNELS; ++out) {
        float row_sum = 0.0f;
        for (int in = 0; in < CHANNELS; ++in) {
            row_sum += fabsf(sink[out][in] / 0.125f);
        }
        measured_row_bound = fmaxf(measured_row_bound, row_sum);
        occupied_slots += row_sum > 0.0f;
        valid_matrix &= sink[out][LFE] == 0.0f;
    }
    if (group->mode == 1) {
        valid_matrix &= fabsf(sink[6][6] / 0.125f - 0.930094f) < 0.00001f;
        valid_matrix &= fabsf(sink[7][7] / 0.125f - 0.930094f) < 0.00001f;
    } else {
        valid_matrix &= fabsf(sink[0][2] / 0.125f - 0.707107f) < 0.00001f;
        valid_matrix &= fabsf(sink[1][2] / 0.125f - 0.707107f) < 0.00001f;
    }

    for (int channel = 0; channel < CHANNELS; ++channel) {
        for (int frame = 0; frame < FRAMES; ++frame) {
            source[channel][frame] = channel == LFE ? 0.0f : input_scale;
        }
    }
    const int result = FlexRenderer_calcModule(input, output, context);
    FlexRenderer_endModule(context);

    float peak = 0.0f;
    for (int channel = 0; channel < CHANNELS; ++channel) {
        for (int frame = 0; frame < FRAMES; ++frame) {
            peak = fmaxf(peak, fabsf(sink[channel][frame]));
        }
    }
    printf("mode=%u slots=%d row_bound=%.7f input_scale=%.7f coherent_peak=%.7f\n",
           group->mode, occupied_slots, measured_row_bound, input_scale, peak);
    return result != expected_result || !valid_matrix || occupied_slots != valid_slots ||
           fabsf(measured_row_bound - row_bound) > 0.00001f ||
           !isfinite(peak) || fabsf(peak - 0.98f) > 0.00001f;
}

int main(void)
{
    const int stereo_failed = render(&stereo, 2, 4.121321f);
    const int surround_failed = render(&surround, 5, 3.886200f);
    return stereo_failed || surround_failed;
}
