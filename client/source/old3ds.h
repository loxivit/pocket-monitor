#pragma once
#include <stddef.h>
#include <stdint.h>

/* Software MPEG-1 decoding for the original 3DS (see old3ds.c). */
int m1_start(void);
void m1_stop(void);
/* One packet = one picture. If show, writes w*h RGB565 pixels to dst.
 * Returns 1 = frame drawn, 2 = decoded but not drawn (show = 0),
 * 0 = nothing yet / bad data, -1 = size mismatch. */
int m1_decode(const uint8_t *data, size_t len, uint16_t *dst, int w, int h, int show);
