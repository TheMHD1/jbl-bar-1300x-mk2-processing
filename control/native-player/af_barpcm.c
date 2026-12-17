/*
 * Audio filter for the private Kodi/JBL adapter. LGPL 2.1 or later.
 * Interleaved float32, 48 kHz. The parent supplies one already-connected
 * socketpair endpoint; this filter never opens an address or launches a program.
 */
#include <errno.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#include "libavutil/channel_layout.h"
#include "libavutil/opt.h"
#include "avfilter.h"
#include "audio.h"
#include "formats.h"
#include "filters.h"

#define FRAMES 256

typedef struct BarPCMContext {
    const AVClass *class;
    int in_channels, out_channels;
    int fd, closed;
    AVFrame *pending;
} BarPCMContext;

#define OPT (AV_OPT_FLAG_AUDIO_PARAM | AV_OPT_FLAG_FILTERING_PARAM)
static const AVOption barpcm_options[] = {
    { "input",  "channels sent",     offsetof(BarPCMContext, in_channels),  AV_OPT_TYPE_INT, { .i64=6 }, 2, 12, OPT },
    { "output", "channels returned", offsetof(BarPCMContext, out_channels), AV_OPT_TYPE_INT, { .i64=6 }, 6, 8, OPT },
    { NULL }
};
AVFILTER_DEFINE_CLASS(barpcm);

static av_cold int init(AVFilterContext *ctx) {
    BarPCMContext *s = ctx->priv;
    const char *input = getenv("JBL_PCM_SOCKET");
    int fd, type = 0;
    char *end;
    struct sockaddr_storage a;
    socklen_t n = sizeof(a), tlen = sizeof(type);
    struct timeval timeout = { 5, 0 };
    s->fd = -1;
    if (!input || !*input) return AVERROR(EINVAL);
    fd = strtol(input, &end, 10);
    if (*end || fd < 3 || fd > 65535 ||
        getpeername(fd, (struct sockaddr *)&a, &n) < 0 || a.ss_family != AF_UNIX ||
        getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &tlen) < 0 || type != SOCK_STREAM ||
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) < 0 ||
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) < 0)
        return AVERROR(EINVAL);
    // FFmpeg dry-runs filter initialization before constructing the live graph.
    s->fd = dup(fd);
    if (s->fd < 0) return AVERROR(errno);
    return 0;
}

static av_cold void uninit(AVFilterContext *ctx) {
    BarPCMContext *s = ctx->priv;
    if (s->fd >= 3) close(s->fd);
    av_frame_free(&s->pending);
}

static int channel_config(int count, AVFilterFormatsConfig *cfg) {
    const AVChannelLayout stereo = AV_CHANNEL_LAYOUT_STEREO;
    const AVChannelLayout surround = AV_CHANNEL_LAYOUT_5POINT1;
    const AVChannelLayout full = AV_CHANNEL_LAYOUT_7POINT1;
    const AVChannelLayout top2 = AV_CHANNEL_LAYOUT_7POINT1POINT2;
    const AVChannelLayout top4 = AV_CHANNEL_LAYOUT_7POINT1POINT4;
    const AVChannelLayout *layout = count == 2 ? &stereo : count == 6 ? &surround :
                                    count == 8 ? &full : count == 10 ? &top2 : &top4;
    AVFilterChannelLayouts *layouts = NULL;
    int r;
    if (count != 2 && count != 6 && count != 8 && count != 10 && count != 12) return AVERROR(EINVAL);
    if ((r = ff_add_channel_layout(&layouts, layout)) < 0) return r;
    return ff_channel_layouts_ref(layouts, &cfg->channel_layouts);
}

static int query_formats(const AVFilterContext *ctx, AVFilterFormatsConfig **in, AVFilterFormatsConfig **out) {
    const BarPCMContext *s = ctx->priv;
    const int rates[] = { 48000, -1 };
    const enum AVSampleFormat formats[] = { AV_SAMPLE_FMT_FLT, AV_SAMPLE_FMT_NONE };
    int r;
    if ((r = ff_set_sample_formats_from_list2(ctx, in, out, formats)) < 0 ||
        (r = ff_set_common_samplerates_from_list2(ctx, in, out, rates)) < 0 ||
        (r = channel_config(s->in_channels, in[0])) < 0)
        return r;
    return channel_config(s->out_channels, out[0]);
}

static int transfer(int fd, uint8_t *p, size_t bytes, int sending) {
    while (bytes) {
        ssize_t n = sending ? send(fd, p, bytes, MSG_NOSIGNAL) : recv(fd, p, bytes, 0);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return AVERROR(n ? errno : EPIPE);
        bytes -= n;
        p += n;
    }
    return 0;
}

static void finish(BarPCMContext *s) {
    if (!s->closed) {
        shutdown(s->fd, SHUT_WR);
        s->closed = 1;
    }
}

static int receive_audio(AVFilterLink *out, BarPCMContext *s) {
    AVFrame *frame = s->pending;
    int r;
    if (!frame) return 0;
    if ((r = transfer(s->fd, frame->data[0], frame->nb_samples * s->out_channels * sizeof(float), 0)) < 0)
        return r;
    s->pending = NULL;
    return ff_filter_frame(out, frame);
}

static int activate(AVFilterContext *ctx) {
    BarPCMContext *s = ctx->priv;
    AVFilterLink *in = ctx->inputs[0], *out = ctx->outputs[0];
    AVFrame *src = NULL, *dst = NULL;
    int status, ret;
    int64_t pts;

    FF_FILTER_FORWARD_STATUS_BACK(out, in);
    ret = ff_inlink_consume_samples(in, FRAMES, FRAMES, &src);
    if (ret < 0) return ret;
    if (ret > 0) {
        if (s->closed || src->nb_samples < 1 || src->nb_samples > FRAMES) {
            ret = AVERROR_INVALIDDATA;
            goto failure;
        }
        dst = ff_get_audio_buffer(out, src->nb_samples);
        if (!dst) { ret = AVERROR(ENOMEM); goto failure; }
        if ((ret = av_frame_copy_props(dst, src)) < 0) goto failure;
        dst->pts = src->pts == AV_NOPTS_VALUE ? AV_NOPTS_VALUE : av_rescale_q(src->pts, in->time_base, out->time_base);
        dst->duration = av_rescale_q(src->nb_samples, (AVRational){1,48000}, out->time_base);
        ret = transfer(s->fd, src->data[0], src->nb_samples * s->in_channels * sizeof(float), 1);
        if (ret < 0) goto failure;
        /* A partial block is only possible at EOF. Release the worker's fread. */
        if (src->nb_samples < FRAMES) finish(s);
        av_frame_free(&src);
        /* One frame of lookahead. Return the previous timestamps with its samples. */
        if ((ret = receive_audio(out, s)) < 0) goto failure;
        s->pending = dst;
        ff_filter_set_ready(ctx, 100);
        return 0;
    }
    if (ff_inlink_acknowledge_status(in, &status, &pts)) {
        finish(s);
        if (status == AVERROR_EOF && (ret = receive_audio(out, s)) < 0) return ret;
        ff_outlink_set_status(out, status, pts);
        return 0;
    }
    FF_FILTER_FORWARD_WANTED(out, in);
    return FFERROR_NOT_READY;
failure:
    av_frame_free(&src);
    av_frame_free(&dst);
    return ret;
}

const FFFilter ff_af_barpcm = {
    .p.name        = "barpcm",
    .p.description = NULL_IF_CONFIG_SMALL("Exchange timestamped blocks with the private audio mixer."),
    .p.priv_class  = &barpcm_class,
    .priv_size     = sizeof(BarPCMContext),
    .init          = init,
    .uninit        = uninit,
    .activate      = activate,
    FILTER_INPUTS(ff_audio_default_filterpad),
    FILTER_OUTPUTS(ff_audio_default_filterpad),
    FILTER_QUERY_FUNC2(query_formats),
};
