/* Optional refinement for decoded 7.1 only. The front four lanes, the
   original cinema detector, and the existing peak limiter are unchanged. */
#pragma once
#include "blocks.h"

typedef struct {
    Blocks detector[2];
    float energy[2];        /* mean square, measured before dynamic detail */
    float extra[2];         /* excess over unity, never more than 1.5 dB */
    float strongest[2];
} PairDetail;

static bool pair_distinct(Blocks *a, Blocks *b)
{
    return a->core != b->core && a->sense != b->sense && a->bus != b->bus;
}

static int pair_open(PairDetail *p, unsigned step, Blocks *main, Blocks *surround)
{
    for (int i = 0; i < 2; ++i) {
        Blocks *b = &p->detector[i];
        if (open_blocks(b, step, 0, 1) ||
            !pair_distinct(b, main) || !pair_distinct(b, surround) ||
            (i && !pair_distinct(b, &p->detector[0]))) return -1;
    }
    return 0;
}

static void pair_volume(PairDetail *p, int step)
{
    for (int i = 0; i < 2; ++i) {
        Blocks *b = &p->detector[i];
        b->parameter(b->core, 0x63, &step);
    }
}

static void pair_close(PairDetail *p)
{
    for (int i = 0; i < 2; ++i) close_blocks(&p->detector[i]);
}

/* Both detectors use the calibrated SL/SR input weights. This avoids
   interpreting the renderer's different treatment of back and side slots as
   evidence of a quieter programme. The actual output lanes never move. */
static float pair_measure(Blocks *d, const Frame frames[N], int first,
                          float common, float *energy)
{
    float sum = 0.f;
    for (int k = 0; k < 16; ++k) memset(d->bus[k], 0, N * sizeof(float));
    for (int j = 0; j < 2; ++j) {
        for (int i = 0; i < N; ++i) {
            float x = frames[i].s[first + j] / common;
            sum += x * x;
            d->bus[6 + j][i] = x;
        }
    }
    *energy = sum / (2.f * N);
    d->sense_fn(d->sense, d->bus, N);
    float g = d->bus[32][0];
    if (!isfinite(g) || g < .85f || g > 1.59f || !isfinite(sum)) {
        fprintf(stderr, "Invalid pair detector response\n");
        exit(28);
    }
    return g;
}

static float pair_weight(float quiet, float loud)
{
    /* A smooth knee from a 12 dB to 24 dB imbalance. Avoid changing
       comparable pairs, including when the whole room is quiet. */
    if (quiet < 1e-10f || loud < 1e-6f || quiet >= .063095735f * loud)
        return 0.f;
    float t = fminf(1.f, (10.f * log10f(loud / quiet) - 12.f) / 12.f);
    return t * t * (3.f - 2.f * t);
}

static void pair_process(PairDetail *p, Frame frames[N], float common)
{
    float now[2], own[2];
    for (int j = 0; j < 2; ++j) {
        own[j] = pair_measure(&p->detector[j], frames, 4 + 2*j, common, &now[j]);
        /* 130 ms envelope at 48 kHz / 256 samples. */
        p->energy[j] += .0401955f * (now[j] - p->energy[j]);
        if (p->energy[j] < 1e-21f) p->energy[j] = 0.f;
    }
    for (int j = 0; j < 2; ++j) {
        float weight = fminf(pair_weight(p->energy[j], p->energy[1-j]),
                             pair_weight(now[j], now[1-j]));
        /* The detector returns an absolute gain. Spend only what is left
           above the existing programme/surround gain, without cascading. */
        float limit = fminf(.18850222f, fmaxf(0.f, own[j] / common - 1.f));
        float desired = weight * limit;
        float old = p->extra[j];
        float rate = desired > old ? .02631425f : .1248267f; /* 200/40 ms */
        float next = fminf(limit, old + rate * (desired - old));
        if (next < 1e-7f) next = 0.f;
        if (old || next) {
            float start = fminf(limit, old);
            for (int i = 0; i < N; ++i) {
                float g = 1.f + (start + (next-start) * ((i+1.f) / N));
                frames[i].s[4 + 2*j] *= g;
                frames[i].s[5 + 2*j] *= g;
            }
        }
        p->extra[j] = next;
        p->strongest[j] = fmaxf(next, p->strongest[j]);
    }
}
