#define _GNU_SOURCE
#include <errno.h>
#include <grp.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <unistd.h>

enum {
    MAX_INPUT = 24 * 1024 * 1024,
    MAX_CUE_POINTS = 1000000,
    MAX_OUTPUT_POINTS = 262144,
    MAX_CUES_CHILDREN = MAX_CUE_POINTS + 1024,
    MAX_METADATA_CHILDREN = 1024,
    MAX_TRACK_POSITIONS = 256,
    RECORD_BYTES = 32,
    INVALID_INPUT = 2,
    SYSTEM_ERROR = 3,
};

enum {
    CUE_POINT = 0xbb,
    CUE_TIME = 0xb3,
    CUE_TRACK_POSITIONS = 0xb7,
    CUE_TRACK = 0xf7,
    CUE_CLUSTER_POSITION = 0xf1,
    CUE_RELATIVE_POSITION = 0xf0,
};

struct span {
    const uint8_t *start;
    const uint8_t *end;
};

struct element {
    uint64_t id;
    struct span payload;
};

struct track_position {
    uint64_t track;
    uint64_t cluster;
    uint64_t relative;
    bool has_track;
    bool has_cluster;
    bool has_relative;
};

/* BSS keeps peak input and output memory bounded without touching unused pages. */
static uint8_t input[MAX_INPUT];
static uint8_t output[MAX_OUTPUT_POINTS * RECORD_BYTES];

static bool drop_privileges(void)
{
    const uid_t nobody = 65534;
    const gid_t nogroup = 65534;

    if (getuid() != 0 && geteuid() != 0)
        return true;
    return setgroups(0, NULL) == 0 &&
           setresgid(nogroup, nogroup, nogroup) == 0 &&
           setresuid(nobody, nobody, nobody) == 0;
}

static bool decimal_track(const char *text, uint64_t *track)
{
    uint64_t value = 0;
    for (; *text; ++text) {
        if (*text < '0' || *text > '9')
            return false;
        unsigned int digit = (unsigned int)(*text - '0');
        if (value > (UINT64_MAX - digit) / 10)
            return false;
        value = value * 10 + digit;
    }
    if (value == 0)
        return false;
    *track = value;
    return true;
}

static int read_payload(size_t *length)
{
    *length = 0;
    for (;;) {
        uint8_t overflow;
        size_t space = MAX_INPUT - *length;
        /* An extra byte distinguishes an exactly full buffer from oversized input. */
        ssize_t got = read(STDIN_FILENO, space ? input + *length : &overflow, space ? space : 1);
        if (got == 0)
            return 0;
        if (got < 0) {
            if (errno == EINTR)
                continue;
            return SYSTEM_ERROR;
        }
        if (!space)
            return INVALID_INPUT;
        *length += (size_t)got;
    }
}

static bool vint(struct span *available, bool identifier, uint64_t *value)
{
    if (available->start == available->end)
        return false;
    uint8_t first = *available->start;
    if (first == 0)
        return false;
    unsigned int width = 1;
    uint8_t marker = 0x80;
    while ((first & marker) == 0) {
        marker >>= 1;
        ++width;
    }
    if ((identifier && width > 4) || (size_t)(available->end - available->start) < width)
        return false;
    uint64_t n = identifier ? first : first & (marker - 1);
    for (unsigned int i = 1; i < width; ++i)
        n = (n << 8) | available->start[i];
    /* Unknown-size elements are unsupported anywhere inside a finite Cues table. */
    if (!identifier && n == (UINT64_C(1) << (7 * width)) - 1)
        return false;
    available->start += width;
    *value = n;
    return true;
}

static bool next_element(struct span *available, struct element *element)
{
    uint64_t size;
    if (!vint(available, true, &element->id) || !vint(available, false, &size) ||
        size > (uint64_t)(available->end - available->start))
        return false;
    element->payload.start = available->start;
    available->start += (size_t)size;
    element->payload.end = available->start;
    return true;
}

static bool unsigned_field(struct span payload, bool *seen, uint64_t *value)
{
    if (*seen || payload.end - payload.start > 8)
        return false;
    uint64_t n = 0;
    for (const uint8_t *p = payload.start; p < payload.end; ++p)
        n = (n << 8) | *p;
    *value = n;
    *seen = true;
    return true;
}

static bool parse_track_position(struct span payload, struct track_position *position)
{
    size_t children = 0;
    while (payload.start < payload.end) {
        struct element field;
        if (++children > MAX_METADATA_CHILDREN || !next_element(&payload, &field))
            return false;
        switch (field.id) {
        case CUE_TRACK:
            if (!unsigned_field(field.payload, &position->has_track, &position->track))
                return false;
            break;
        case CUE_CLUSTER_POSITION:
            if (!unsigned_field(field.payload, &position->has_cluster, &position->cluster))
                return false;
            break;
        case CUE_RELATIVE_POSITION:
            if (!unsigned_field(field.payload, &position->has_relative, &position->relative))
                return false;
            break;
        }
    }
    return true;
}

static void little_endian_u64(uint8_t *record, uint64_t value)
{
    for (size_t i = 0; i < 8; ++i) {
        record[i] = (uint8_t)value;
        value >>= 8;
    }
}

static bool parse_cue_point(struct span payload, uint64_t track, uint64_t offset, size_t *records)
{
    size_t children = 0;
    size_t track_positions = 0;
    bool has_time = false;
    bool has_selected = false;
    uint64_t timestamp = 0;
    struct track_position selected = {0};
    while (payload.start < payload.end) {
        struct element field;
        if (++children > MAX_METADATA_CHILDREN || !next_element(&payload, &field))
            return false;
        if (field.id == CUE_TIME) {
            if (!unsigned_field(field.payload, &has_time, &timestamp))
                return false;
        } else if (field.id == CUE_TRACK_POSITIONS) {
            struct track_position position = {0};
            if (++track_positions > MAX_TRACK_POSITIONS || !parse_track_position(field.payload, &position))
                return false;
            if (position.has_track && position.track == track) {
                if (has_selected || !position.has_cluster)
                    return false;
                selected = position;
                has_selected = true;
            }
        }
    }

    if (!has_selected)
        return true;
    /* A present UINT64_MAX cannot be a valid byte offset in any supported Segment. */
    if (!has_time || (selected.has_relative && selected.relative == UINT64_MAX))
        return false;
    if (*records >= MAX_OUTPUT_POINTS)
        return false;
    uint8_t *record = output + *records * RECORD_BYTES;
    little_endian_u64(record, timestamp);
    little_endian_u64(record + 8, selected.cluster);
    little_endian_u64(record + 16, selected.has_relative ? selected.relative : UINT64_MAX);
    little_endian_u64(record + 24, offset);
    ++*records;
    return true;
}

static bool parse_cues(size_t payload_size, uint64_t track, size_t *records)
{
    struct span payload = {input, input + payload_size};
    size_t children = 0;
    size_t cue_points = 0;
    *records = 0;
    while (payload.start < payload.end) {
        uint64_t offset = (uint64_t)(payload.start - input);
        struct element cue;
        if (++children > MAX_CUES_CHILDREN || !next_element(&payload, &cue))
            return false;
        if (cue.id != CUE_POINT)
            continue;
        if (++cue_points > MAX_CUE_POINTS || !parse_cue_point(cue.payload, track, offset, records))
            return false;
    }
    return *records > 0;
}

static bool write_records(size_t length)
{
    size_t written = 0;
    while (written < length) {
        ssize_t sent = write(STDOUT_FILENO, output + written, length - written);
        if (sent < 0 && errno == EINTR)
            continue;
        if (sent <= 0)
            return false;
        written += (size_t)sent;
    }
    return true;
}

int main(int argc, char **argv)
{
    if (!drop_privileges())
        return SYSTEM_ERROR;
    uint64_t track;
    if (argc != 2 || !decimal_track(argv[1], &track))
        return INVALID_INPUT;

    size_t input_length;
    int status = read_payload(&input_length);
    if (status != 0)
        return status;
    size_t records;
    if (!parse_cues(input_length, track, &records))
        return INVALID_INPUT;
    return write_records(records * RECORD_BYTES) ? 0 : SYSTEM_ERROR;
}
