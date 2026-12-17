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

static const struct flex_group stereo_group = {
    .version = 2,
    .mode = 2,
    .device_count = 2,
    .devices = {
        {.id = 1, .product_id = 28, .azimuth_degrees = -30.0f, .channel_count = 1, .channels = {{2, 0}}},
        {.id = 2, .product_id = 28, .azimuth_degrees = 30.0f, .channel_count = 1, .channels = {{2, 1}}},
    },
};

static const struct flex_group surround_group = {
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

