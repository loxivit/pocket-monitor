/* pwstream - stream a PipeWire screen-share node to stdout as small BGR frames.
 * Part of 3DS Monitor (Linux).
 *
 *   pwstream <fd|-1> <node-id> <out-w> <out-h>
 *
 * Each source frame is shrunk (box filter) to fit inside out-w x out-h, keeping
 * its shape, centred on black, and written to stdout as raw BGR24
 * (out-w * out-h * 3 bytes, no header). Frames only go out when the screen
 * changed. Asks only for plain memory buffers, so any graphics driver works.
 * The first line on stderr is "SIZE <w> <h> <format>" once negotiated.
 */
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <pipewire/pipewire.h>
#include <spa/param/video/format-utils.h>
#include <spa/debug/types.h>

struct data {
    struct pw_main_loop *loop;
    struct pw_stream *stream;
    struct spa_video_info_raw info;
    int have_format;
    int ow, oh;          /* output size */
    int cw, ch, cx, cy;  /* content rect inside the output */
    int *x0, *x1;        /* source column range for each output column */
    uint8_t *out;
    int ri, gi, bi;
};

static void setup_scale(struct data *d)
{
    int sw = d->info.size.width, sh = d->info.size.height;
    /* fit inside ow x oh keeping the shape */
    if ((long)sw * d->oh > (long)sh * d->ow) {
        d->cw = d->ow;
        d->ch = (int)((long)sh * d->ow / sw);
    } else {
        d->ch = d->oh;
        d->cw = (int)((long)sw * d->oh / sh);
    }
    d->cx = (d->ow - d->cw) / 2;
    d->cy = (d->oh - d->ch) / 2;
    free(d->x0);
    free(d->x1);
    d->x0 = malloc(sizeof(int) * d->cw);
    d->x1 = malloc(sizeof(int) * d->cw);
    for (int x = 0; x < d->cw; x++) {
        d->x0[x] = (int)((long)x * sw / d->cw);
        d->x1[x] = (int)((long)(x + 1) * sw / d->cw);
        if (d->x1[x] <= d->x0[x]) d->x1[x] = d->x0[x] + 1;
    }
    memset(d->out, 0, (size_t)d->ow * d->oh * 3);
    switch (d->info.format) {
    case SPA_VIDEO_FORMAT_BGRx: case SPA_VIDEO_FORMAT_BGRA: d->bi = 0; d->gi = 1; d->ri = 2; break;
    case SPA_VIDEO_FORMAT_RGBx: case SPA_VIDEO_FORMAT_RGBA: d->ri = 0; d->gi = 1; d->bi = 2; break;
    case SPA_VIDEO_FORMAT_xRGB: case SPA_VIDEO_FORMAT_ARGB: d->ri = 1; d->gi = 2; d->bi = 3; break;
    default: d->bi = 1; d->gi = 2; d->ri = 3; break; /* xBGR / ABGR */
    }
}

static void shrink(struct data *d, const uint8_t *src, int stride)
{
    int sh = d->info.size.height;
    for (int y = 0; y < d->ch; y++) {
        int y0 = (int)((long)y * sh / d->ch), y1 = (int)((long)(y + 1) * sh / d->ch);
        if (y1 <= y0) y1 = y0 + 1;
        uint8_t *o = d->out + ((size_t)(y + d->cy) * d->ow + d->cx) * 3;
        for (int x = 0; x < d->cw; x++) {
            unsigned r = 0, g = 0, b = 0, n = 0;
            for (int yy = y0; yy < y1; yy++) {
                const uint8_t *p = src + (size_t)yy * stride + (size_t)d->x0[x] * 4;
                for (int xx = d->x0[x]; xx < d->x1[x]; xx++, p += 4) {
                    r += p[d->ri]; g += p[d->gi]; b += p[d->bi]; n++;
                }
            }
            o[x * 3 + 0] = (uint8_t)(b / n);
            o[x * 3 + 1] = (uint8_t)(g / n);
            o[x * 3 + 2] = (uint8_t)(r / n);
        }
    }
}

static int write_all(const uint8_t *p, size_t n)
{
    while (n) {
        ssize_t w = write(1, p, n);
        if (w < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        p += w;
        n -= (size_t)w;
    }
    return 0;
}

static void on_process(void *userdata)
{
    struct data *d = userdata;
    struct pw_buffer *b = pw_stream_dequeue_buffer(d->stream);
    if (!b) return;
    struct spa_data *sd = &b->buffer->datas[0];
    if (d->have_format && sd->data && sd->chunk && sd->chunk->size > 0 &&
        !(sd->chunk->flags & SPA_CHUNK_FLAG_CORRUPTED)) {
        int stride = sd->chunk->stride ? sd->chunk->stride : (int)d->info.size.width * 4;
        shrink(d, (const uint8_t *)sd->data + sd->chunk->offset, stride);
        if (write_all(d->out, (size_t)d->ow * d->oh * 3) < 0) pw_main_loop_quit(d->loop);
    }
    pw_stream_queue_buffer(d->stream, b);
}

static void on_param_changed(void *userdata, uint32_t id, const struct spa_pod *param)
{
    struct data *d = userdata;
    if (!param || id != SPA_PARAM_Format) return;
    uint32_t mt, ms;
    if (spa_format_parse(param, &mt, &ms) < 0 || mt != SPA_MEDIA_TYPE_video || ms != SPA_MEDIA_SUBTYPE_raw)
        return;
    if (spa_format_video_raw_parse(param, &d->info) < 0) return;
    setup_scale(d);
    d->have_format = 1;
    fprintf(stderr, "SIZE %u %u %s\n", d->info.size.width, d->info.size.height,
            spa_debug_type_find_short_name(spa_type_video_format, d->info.format));
    fflush(stderr);
    uint8_t pbuf[1024];
    struct spa_pod_builder bld = SPA_POD_BUILDER_INIT(pbuf, sizeof(pbuf));
    const struct spa_pod *params[1];
    params[0] = spa_pod_builder_add_object(&bld, SPA_TYPE_OBJECT_ParamBuffers, SPA_PARAM_Buffers,
        SPA_PARAM_BUFFERS_buffers, SPA_POD_CHOICE_RANGE_Int(4, 2, 16),
        SPA_PARAM_BUFFERS_blocks, SPA_POD_Int(1),
        SPA_PARAM_BUFFERS_dataType, SPA_POD_CHOICE_FLAGS_Int((1 << SPA_DATA_MemFd) | (1 << SPA_DATA_MemPtr)));
    pw_stream_update_params(d->stream, params, 1);
}

static void on_state_changed(void *userdata, enum pw_stream_state old, enum pw_stream_state state,
                             const char *error)
{
    struct data *d = userdata;
    (void)old;
    fprintf(stderr, "STATE %s%s%s\n", pw_stream_state_as_string(state), error ? " " : "", error ? error : "");
    fflush(stderr);
    if (state == PW_STREAM_STATE_ERROR || state == PW_STREAM_STATE_UNCONNECTED) pw_main_loop_quit(d->loop);
}

static const struct pw_stream_events events = {
    PW_VERSION_STREAM_EVENTS,
    .state_changed = on_state_changed,
    .param_changed = on_param_changed,
    .process = on_process,
};

int main(int argc, char **argv)
{
    if (argc != 5) {
        fprintf(stderr, "usage: pwstream <fd|-1> <node-id> <out-w> <out-h>\n");
        return 2;
    }
    signal(SIGPIPE, SIG_IGN);
    struct data d = {0};
    int fd = atoi(argv[1]);
    uint32_t node = (uint32_t)strtoul(argv[2], NULL, 10);
    d.ow = atoi(argv[3]);
    d.oh = atoi(argv[4]);
    if (d.ow < 16 || d.oh < 16) return 2;
    d.out = calloc((size_t)d.ow * d.oh, 3);

    pw_init(&argc, &argv);
    d.loop = pw_main_loop_new(NULL);
    struct pw_context *ctx = pw_context_new(pw_main_loop_get_loop(d.loop), NULL, 0);
    struct pw_core *core = fd >= 0 ? pw_context_connect_fd(ctx, fd, NULL, 0) : pw_context_connect(ctx, NULL, 0);
    if (!core) {
        fprintf(stderr, "STATE error connect-failed\n");
        return 1;
    }
    d.stream = pw_stream_new(core, "3ds-monitor",
        pw_properties_new(PW_KEY_MEDIA_TYPE, "Video", PW_KEY_MEDIA_CATEGORY, "Capture",
                          PW_KEY_MEDIA_ROLE, "Screen", NULL));
    struct spa_hook listener;
    pw_stream_add_listener(d.stream, &listener, &events, &d);
    uint8_t pbuf[1024];
    struct spa_pod_builder bld = SPA_POD_BUILDER_INIT(pbuf, sizeof(pbuf));
    const struct spa_pod *params[1];
    params[0] = spa_pod_builder_add_object(&bld, SPA_TYPE_OBJECT_Format, SPA_PARAM_EnumFormat,
        SPA_FORMAT_mediaType, SPA_POD_Id(SPA_MEDIA_TYPE_video),
        SPA_FORMAT_mediaSubtype, SPA_POD_Id(SPA_MEDIA_SUBTYPE_raw),
        SPA_FORMAT_VIDEO_format, SPA_POD_CHOICE_ENUM_Id(9,
            SPA_VIDEO_FORMAT_BGRx, SPA_VIDEO_FORMAT_BGRx, SPA_VIDEO_FORMAT_RGBx,
            SPA_VIDEO_FORMAT_BGRA, SPA_VIDEO_FORMAT_RGBA, SPA_VIDEO_FORMAT_xRGB,
            SPA_VIDEO_FORMAT_xBGR, SPA_VIDEO_FORMAT_ARGB, SPA_VIDEO_FORMAT_ABGR),
        SPA_FORMAT_VIDEO_size, SPA_POD_CHOICE_RANGE_Rectangle(
            &SPA_RECTANGLE(1920, 1080), &SPA_RECTANGLE(1, 1), &SPA_RECTANGLE(8192, 8192)),
        SPA_FORMAT_VIDEO_framerate, SPA_POD_CHOICE_RANGE_Fraction(
            &SPA_FRACTION(60, 1), &SPA_FRACTION(0, 1), &SPA_FRACTION(1000, 1)));
    if (pw_stream_connect(d.stream, PW_DIRECTION_INPUT, node,
                          PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS, params, 1) < 0) {
        fprintf(stderr, "STATE error stream-connect-failed\n");
        return 1;
    }
    pw_main_loop_run(d.loop);
    pw_stream_destroy(d.stream);
    pw_core_disconnect(core);
    pw_context_destroy(ctx);
    pw_main_loop_destroy(d.loop);
    pw_deinit();
    return 0;
}
