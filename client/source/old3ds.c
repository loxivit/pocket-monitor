/* Old 3DS / 2DS video: no hardware H.264 decoder, so the PC sends MPEG-1 and we
 * decode it in software with pl_mpeg (MIT, https://github.com/phoboslab/pl_mpeg).
 * Builds on the 3DS and on a PC (for testing).
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define PL_MPEG_IMPLEMENTATION
#define PLM_NO_STDIO
#include "pl_mpeg.h"
#include "old3ds.h"

static plm_buffer_t *buf;
static plm_video_t *vid;

int m1_start(void)
{
    m1_stop();
    buf = plm_buffer_create_for_appending(256 * 1024);
    if (!buf) return 0;
    vid = plm_video_create_with_buffer(buf, 1);
    if (!vid) {
        plm_buffer_destroy(buf);
        buf = NULL;
        return 0;
    }
    plm_video_set_no_delay(vid, 1); /* the PC never sends B-frames */
    return 1;
}

void m1_stop(void)
{
    if (vid) plm_video_destroy(vid); /* also frees buf */
    else if (buf) plm_buffer_destroy(buf);
    vid = NULL;
    buf = NULL;
}

static inline uint16_t rgb565(int y, int r, int g, int b)
{
    int R = y + r, G = y - g, B = y + b;
    R = R < 0 ? 0 : R > 255 ? 255 : R;
    G = G < 0 ? 0 : G > 255 ? 255 : G;
    B = B < 0 ? 0 : B > 255 ? 255 : B;
    return (uint16_t)(((R >> 3) << 11) | ((G >> 2) << 5) | (B >> 3));
}

int m1_decode(const uint8_t *data, size_t len, uint16_t *dst, int w, int h, int show)
{
    if (!vid || !len) return 0;
    plm_buffer_write(buf, (uint8_t *)data, len);
    /* Each packet from the PC is exactly one picture. pl_mpeg normally waits for
     * the next picture's start code to know this one is complete (one frame of
     * lag); saying "the stream ends here" makes it decode right away. The next
     * write clears the flag again. */
    buf->has_ended = 1;
    plm_frame_t *f = plm_video_decode(vid);
    buf->has_ended = 0;
    if (!f) return 0;
    if (!show) return 2; /* decoded to stay in step, not drawn */
    if ((int)f->width != w || (int)f->height != h) return -1;
    /* YCbCr 4:2:0 -> RGB565, same maths as pl_mpeg's own converters */
    int yw = f->y.width, cw = f->cb.width;
    for (int row = 0; row < h / 2; row++) {
        const uint8_t *y0 = f->y.data + row * 2 * yw, *y1 = y0 + yw;
        const uint8_t *cr = f->cr.data + row * cw, *cb = f->cb.data + row * cw;
        uint16_t *d0 = dst + row * 2 * w, *d1 = d0 + w;
        for (int col = 0; col < w / 2; col++) {
            int vr = cr[col] - 128, vb = cb[col] - 128;
            int r = (vr * 104597) >> 16, g = (vb * 25674 + vr * 53278) >> 16, b = (vb * 132201) >> 16;
            d0[col * 2]     = rgb565(((y0[col * 2] - 16) * 76309) >> 16, r, g, b);
            d0[col * 2 + 1] = rgb565(((y0[col * 2 + 1] - 16) * 76309) >> 16, r, g, b);
            d1[col * 2]     = rgb565(((y1[col * 2] - 16) * 76309) >> 16, r, g, b);
            d1[col * 2 + 1] = rgb565(((y1[col * 2 + 1] - 16) * 76309) >> 16, r, g, b);
        }
    }
    return 1;
}
