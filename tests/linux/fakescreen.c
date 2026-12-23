/* fake screen: a PipeWire video source sending BGRx frames in shared memory */
#include <stdio.h>
#include <string.h>
#include <pipewire/pipewire.h>
#include <spa/param/video/format-utils.h>
/* gcc fakescreen.c -o fakescreen $(pkg-config --cflags --libs libpipewire-0.3) */
#define W 1920   /* what KDE gives us */
#define H 1080
static struct pw_stream *st; static int n;
static int live;
static void tick(void *u, uint64_t e) { if (live) pw_stream_trigger_process(st); }
static void on_process(void *u) { static int c; if (c++ < 3) fprintf(stderr, "fake process\n");
    struct pw_buffer *b = pw_stream_dequeue_buffer(st); if (!b) return;
    struct spa_data *d = &b->buffer->datas[0]; if (!d->data || d->maxsize < W * H * 4) { pw_stream_queue_buffer(st, b); return; }
    uint8_t *p = d->data;
    for (int y = 0; y < H; y++) for (int x = 0; x < W; x++) {
        uint8_t *px = p + y * W * 4 + x * 4; px[0] = x * 255 / W; px[1] = y * 255 / H; px[2] = (n * 4) & 255; px[3] = 255; }
    d->chunk->offset = 0; d->chunk->stride = W * 4; d->chunk->size = W * H * 4; n++;
    pw_stream_queue_buffer(st, b);
}
static void on_param(void *u, uint32_t id, const struct spa_pod *param) {
    if (!param || id != SPA_PARAM_Format) return;
    uint8_t buf[512]; struct spa_pod_builder bl = SPA_POD_BUILDER_INIT(buf, sizeof buf);
    const struct spa_pod *ps[1];
    ps[0] = spa_pod_builder_add_object(&bl, SPA_TYPE_OBJECT_ParamBuffers, SPA_PARAM_Buffers,
        SPA_PARAM_BUFFERS_buffers, SPA_POD_CHOICE_RANGE_Int(4, 2, 8), SPA_PARAM_BUFFERS_blocks, SPA_POD_Int(1),
        SPA_PARAM_BUFFERS_size, SPA_POD_Int(W * H * 4), SPA_PARAM_BUFFERS_stride, SPA_POD_Int(W * 4),
        SPA_PARAM_BUFFERS_dataType, SPA_POD_CHOICE_FLAGS_Int(1 << SPA_DATA_MemFd));
    pw_stream_update_params(st, ps, 1);
}
static void on_state(void *u, enum pw_stream_state o, enum pw_stream_state s, const char *e) {
    live = (s == PW_STREAM_STATE_STREAMING); fprintf(stderr, "fake state %s %s\n", pw_stream_state_as_string(s), e ? e : ""); if (s == PW_STREAM_STATE_PAUSED) printf("NODE %u\n", pw_stream_get_node_id(st)), fflush(stdout); }
static const struct pw_stream_events ev = { PW_VERSION_STREAM_EVENTS, .state_changed = on_state, .param_changed = on_param, .process = on_process };
int main(int c, char **v) {
    pw_init(&c, &v); struct pw_main_loop *l = pw_main_loop_new(NULL);
    st = pw_stream_new_simple(pw_main_loop_get_loop(l), "fakescreen",
        pw_properties_new(PW_KEY_MEDIA_CLASS, "Video/Source", NULL), &ev, NULL);
    uint8_t buf[512]; struct spa_pod_builder bl = SPA_POD_BUILDER_INIT(buf, sizeof buf);
    const struct spa_pod *ps[1];
    ps[0] = spa_pod_builder_add_object(&bl, SPA_TYPE_OBJECT_Format, SPA_PARAM_EnumFormat,
        SPA_FORMAT_mediaType, SPA_POD_Id(SPA_MEDIA_TYPE_video), SPA_FORMAT_mediaSubtype, SPA_POD_Id(SPA_MEDIA_SUBTYPE_raw),
        SPA_FORMAT_VIDEO_format, SPA_POD_Id(SPA_VIDEO_FORMAT_BGRx), SPA_FORMAT_VIDEO_size, SPA_POD_Rectangle(&SPA_RECTANGLE(W, H)),
        SPA_FORMAT_VIDEO_framerate, SPA_POD_Fraction(&SPA_FRACTION(30, 1)));
    pw_stream_connect(st, PW_DIRECTION_OUTPUT, PW_ID_ANY, PW_STREAM_FLAG_DRIVER | PW_STREAM_FLAG_MAP_BUFFERS, ps, 1);
    struct spa_source *t = pw_loop_add_timer(pw_main_loop_get_loop(l), tick, NULL);
    struct timespec v1 = {0, 33333333}; pw_loop_update_timer(pw_main_loop_get_loop(l), t, &v1, &v1, false);
    pw_main_loop_run(l); return 0;
}
