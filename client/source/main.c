// 3ds-monitor client: shows a Windows monitor on the New 3DS (XL) top screen.
//
// The PC sends H.264 (Baseline, 1 slice/frame) already rotated to 240x400
// (or 240x800 in wide mode). The New 3DS hardware decoder (MVD) writes each
// frame straight into the top framebuffer, so the ARM11 never touches pixels.
// Bottom screen: status text, and its touch panel drives the PC mouse on the
// 3DS monitor. Protocol: ../PROTOCOL.md.

#include <3ds.h>
#include <arpa/inet.h>
#include <errno.h>
#include <stdarg.h>
#include <fcntl.h>
#include <malloc.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include <zlib.h>
#include <sys/stat.h>
#include <mbedtls/md.h>
#include "old3ds.h"
#include "bottom_bin.h"
#include "font_bin.h"
#include "top_bin.h"

#define BEACON_PORT 47171
#define DEFAULT_TCP_PORT 47172
#define PROTO_VERSION 1

#define T_HELLO 0x01
#define T_NAL 0x02
#define T_BOTTOM_IMAGE 0x03
#define T_BOTTOM_CONSOLE 0x04
#define T_CONFIG 0x05
#define T_TOUCH 0x10
#define T_BUTTONS 0x11
#define T_IDR_REQ 0x12
#define T_ACK 0x13
#define T_CHALLENGE 0x06
#define T_AUTH_RESULT 0x07
#define T_SOUND 0x08
#define T_FPS 0x09 // pictures per second the PC will send
#define T_AUTH_REQ 0x14
#define T_AUTH_RESP 0x15
#define T_PIN 0x16
#define T_STATUS 0x17
#define T_REPAIR 0x18
#define T_STICK 0x19 // circle pad + C-stick: 4 x s16 (cx, cy, csx, csy), sent while pushed
#define T_HELD 0x1A  // buttons held right now (A, L), sent when it changes: lets A press/drag
#define STICK_DEAD 18 // circle pad reports about +-156; ignore the wobble near the centre

#define SOC_BUF_SIZE 0x100000
#define RX_SIZE (1024 * 1024)
#define NAL_MAX (512 * 1024)
#define DATA_DIR "sdmc:/3ds/3dsmonitor"
#define HOST_FILE DATA_DIR "/host.txt"
#define ID_FILE DATA_DIR "/device.bin"   // this 3DS's random id (16 bytes)
#define KEYS_FILE DATA_DIR "/keys.bin"   // up to MAX_KEYS x (PC id 16 + key 16)
#define MAX_KEYS 8
#define BOTTOM_BYTES (240 * 320 * 2) // RGB565, framebuffer layout

static u32 *soc_buf;
static u8 *rx;      // TCP receive buffer (normal heap)
static u32 rx_len;
static u8 *nal_buf; // linear memory: MVD reads NAL units from here
static u8 *dummy_out;

static int sock = -1;
static bool mvd_ready;
static bool old_model; // original 3DS/2DS: software MPEG-1 instead of the MVD chip
static MVDSTD_Config mvd_cfg;
static u16 video_w = 400; // on-screen width: 400, or 800 in wide mode

// stats
static u32 st_frames, st_bytes, st_errors, st_total_errors;
static u64 st_t0, last_idr_req;
static u8 pc_fps;       // 0 = the PC didn't say
static u32 slices_seen; // picture slices handled since connect, acked to the PC for latency

// pairing: only PCs this 3DS paired with (PIN once) accept it
static u8 device_id[16];
static u8 keys[MAX_KEYS][32]; // PC id (16) + key (16)
static int nkeys;
static bool authed;           // handshake done; until then send nothing else
static u8 cur_host_id[16];
static enum { STOP_NONE, STOP_RETRY_ON_A } stop_reason;

// 3DS status sent to the PC every few seconds
static bool mcu_ok, ptm_ok;
static u64 last_status;

// click sound for stream-deck presses (needs the DSP firmware dump)
static bool ndsp_ok;
static s16 *click_pcm;
static ndspWaveBuf click_buf;
#define CLICK_RATE 32728
#define CLICK_SAMPLES 520 // ~16 ms

// bottom screen: status text (console) or an image the PC drew (stream deck)
static bool bottom_is_image;
static u8 *bottom_buf;

// battery saver: bottom backlight off after this many idle seconds (PC sets it)
static u32 backlight_timeout_s = 15;
static bool lcd_ok, backlight_off, swallow_touch;
static u64 last_activity;

// status texts, drawn over the artwork. Pictures and font come from tools/make_screens.py,
// which also checks that every status() text fits (title line + 7 lines).
#define CELL_W 24 // one character's picture in the font
#define CELL_H 24
#define CELL_PAD 2
#define FONT_BYTES (2 * 95 * (1 + CELL_W * CELL_H)) // body and title size: widths, then pictures
#define HELP_TEXT "A click   L right-click   Y play/pause   X fullscreen\n" \
                  "R stream deck / touchpad   D-pad scroll\n" \
                  "SELECT pull PC window here   START quit"
static u16 art_bottom[240 * 320], canvas[240 * 320]; // RGB565, framebuffer layout
static u8 font[FONT_BYTES];
static bool top_is_art;

static void load_art(void)
{
    uLongf n = sizeof(art_bottom), m = sizeof(font);
    uncompress((u8 *)art_bottom, &n, bottom_bin, bottom_bin_size);
    uncompress(font, &m, font_bin, font_bin_size);
}

// size: 0 = body, 1 = title
static void draw_text(int x, int y, int size, u16 color, const char *s)
{
    int x0 = x;
    for (; *s; s++) {
        if (*s == '\n') {
            x = x0;
            y += size ? 20 : 16;
            continue;
        }
        if (*s < ' ' || *s > '~') continue;
        int g = size * 95 + *s - ' ';
        const u8 *cell = font + 2 * 95 + g * CELL_W * CELL_H;
        for (int cy = 0; cy < CELL_H; cy++) {
            for (int cx = 0; cx < CELL_W; cx++) {
                int a = cell[cy * CELL_W + cx], px = x - CELL_PAD + cx, py = y + cy;
                if (!a || px < 0 || px >= 320 || py < 0 || py >= 240) continue;
                u16 *p = &canvas[px * 240 + 239 - py];
                int r = *p >> 11, gr = (*p >> 5) & 63, b = *p & 31;
                r += ((color >> 11) - r) * a / 255;
                gr += (((color >> 5) & 63) - gr) * a / 255;
                b += ((color & 31) - b) * a / 255;
                *p = (u16)(r << 11 | gr << 5 | b);
            }
        }
        x += font[g];
    }
}

// The first line is the title.
static void status(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void status(const char *fmt, ...)
{
    if (bottom_is_image) return;
    char text[512];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof(text), fmt, ap);
    va_end(ap);
    char *body = strchr(text, '\n');
    if (body) *body++ = 0;
    memcpy(canvas, art_bottom, sizeof(canvas));
    draw_text(40, 40, 1, 0xFFFF, text);
    if (body) draw_text(40, 62, 0, 0xE79F, body);
    draw_text(12, 188, 0, 0x09CE, HELP_TEXT);
    u8 *fb = gfxGetFramebuffer(GFX_BOTTOM, GFX_LEFT, NULL, NULL);
    memcpy(fb, canvas, sizeof(canvas));
    GSPGPU_FlushDataCache(fb, sizeof(canvas));
}

// Waits until one of these buttons is pressed. Counts as START if the app is being closed.
static u32 wait_key(u32 keys)
{
    while (aptMainLoop()) {
        hidScanInput();
        u32 k = hidKeysDown() & keys;
        if (k) return k;
        gspWaitForVBlank();
    }
    return KEY_START;
}

// Name and artwork on the top screen while there is no picture from the PC.
static void show_top_art(void)
{
    if (top_is_art) return;
    top_is_art = true;
    gfxSetWide(false);
    gspWaitForVBlank(); // the last video picture is on screen: don't draw into it
    u8 *fb = gfxGetFramebuffer(GFX_TOP, GFX_LEFT, NULL, NULL);
    uLongf n = 240 * 400 * 2;
    uncompress(fb, &n, top_bin, top_bin_size);
    GSPGPU_FlushDataCache(fb, 240 * 400 * 2);
    gfxSwapBuffersGpu();
    gspWaitForVBlank();
}

// ---------------------------------------------------------------- network

static void close_sock(void)
{
    if (sock >= 0) {
        close(sock);
        sock = -1;
    }
    rx_len = 0;
}

static bool send_pkt(u8 type, const void *payload, u32 plen)
{
    u8 buf[64];
    u32 len = plen + 1;
    if (sock < 0 || plen > sizeof(buf) - 5) return false;
    if (!authed && type != T_AUTH_REQ && type != T_AUTH_RESP && type != T_PIN && type != T_REPAIR)
        return false; // the PC only listens to the handshake until it accepts us
    memcpy(buf, &len, 4); // 3DS is little-endian, as is the wire format
    buf[4] = type;
    if (plen) memcpy(buf + 5, payload, plen);
    // Input packets are tiny; if the socket is momentarily full, drop it.
    return send(sock, buf, 5 + plen, 0) == (ssize_t)(5 + plen);
}

static void request_idr(void)
{
    if (!authed) return;
    u64 now = osGetTime();
    if (now - last_idr_req < 500) return;
    last_idr_req = now;
    send_pkt(T_IDR_REQ, NULL, 0);
}

static bool read_host_file(char *ip, size_t iplen, u16 *port)
{
    FILE *f = fopen(HOST_FILE, "r");
    if (!f) return false;
    char line[64] = {0};
    bool ok = fgets(line, sizeof(line), f) != NULL;
    fclose(f);
    if (!ok) return false;
    char *nl = strpbrk(line, "\r\n");
    if (nl) *nl = 0;
    char *colon = strchr(line, ':');
    *port = DEFAULT_TCP_PORT;
    if (colon) {
        *colon = 0;
        *port = (u16)atoi(colon + 1);
    }
    if (!line[0]) return false;
    snprintf(ip, iplen, "%s", line);
    return true;
}

// ---------------------------------------------------------------- pairing

static void load_identity(void)
{
    mkdir("sdmc:/3ds", 0777);
    mkdir(DATA_DIR, 0777);
    FILE *f = fopen(ID_FILE, "rb");
    bool ok = f && fread(device_id, 1, 16, f) == 16;
    if (f) fclose(f);
    if (!ok) {
        if (R_FAILED(PS_GenerateRandomBytes(device_id, 16))) { // fallback: time-based
            u64 t = svcGetSystemTick() ^ osGetTime();
            for (int i = 0; i < 16; i++) device_id[i] = (u8)(t >> ((i % 8) * 8)) ^ (u8)(i * 37);
        }
        f = fopen(ID_FILE, "wb");
        if (f) {
            fwrite(device_id, 1, 16, f);
            fclose(f);
        }
    }
    f = fopen(KEYS_FILE, "rb");
    nkeys = 0;
    if (f) {
        nkeys = fread(keys, 32, MAX_KEYS, f);
        fclose(f);
    }
}

static const u8 *key_for(const u8 *host_id)
{
    for (int i = 0; i < nkeys; i++)
        if (!memcmp(keys[i], host_id, 16)) return keys[i] + 16;
    return NULL;
}

static void save_key(const u8 *host_id, const u8 *key)
{
    int slot = -1;
    for (int i = 0; i < nkeys; i++)
        if (!memcmp(keys[i], host_id, 16)) slot = i;
    if (slot < 0) {
        if (nkeys < MAX_KEYS) slot = nkeys++;
        else { // full: drop the oldest
            memmove(keys[0], keys[1], 32 * (MAX_KEYS - 1));
            slot = MAX_KEYS - 1;
        }
    }
    memcpy(keys[slot], host_id, 16);
    memcpy(keys[slot] + 16, key, 16);
    FILE *f = fopen(KEYS_FILE, "wb");
    if (f) {
        fwrite(keys, 32, nkeys, f);
        fclose(f);
    }
}

// Number pad (the system keyboard applet). Returns false if cancelled.
static bool ask_pin(u32 *pin, bool retry)
{
    SwkbdState kb;
    char buf[8] = {0};
    swkbdInit(&kb, SWKBD_TYPE_NUMPAD, 2, 4);
    swkbdSetValidation(&kb, SWKBD_FIXEDLEN, 0, 0);
    swkbdSetHintText(&kb, retry ? "Wrong PIN - try again" : "PIN shown on the PC");
    swkbdSetButton(&kb, SWKBD_BUTTON_LEFT, "Cancel", false);
    swkbdSetButton(&kb, SWKBD_BUTTON_RIGHT, "Pair", true);
    if (swkbdInputText(&kb, buf, sizeof(buf)) != SWKBD_BUTTON_RIGHT || strlen(buf) != 4) return false;
    *pin = (u32)atoi(buf);
    return true;
}

// Handshake messages from the PC. Returns false to drop the connection.
static bool handle_auth(u8 type, const u8 *p, u32 len)
{
    if (type == T_CHALLENGE && len >= 33) {
        memcpy(cur_host_id, p, 16);
        const u8 *nonce = p + 16;
        u8 mode = p[32];
        if (mode == 2) { // this PC doesn't require pairing
            authed = true;
            request_idr();
            return true;
        }
        if (mode == 0) {
            const u8 *key = key_for(cur_host_id);
            if (!key) return send_pkt(T_REPAIR, NULL, 0), true; // lost our key: pair again
            u8 msg[32], mac[32];
            memcpy(msg, nonce, 16);
            memcpy(msg + 16, cur_host_id, 16);
            mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), key, 16, msg, 32, mac);
            send_pkt(T_AUTH_RESP, mac, 32);
            return true;
        }
        status("Pair with this PC\nType the 4-digit PIN the PC is showing.\n\nMissed it? Right-click the tray icon\nby the PC's clock.\n");
        u32 pin;
        if (!ask_pin(&pin, false)) {
            stop_reason = STOP_RETRY_ON_A;
            status("Pairing cancelled\nPress A to try again.\n");
            return false;
        }
        send_pkt(T_PIN, &pin, 4);
        return true;
    }
    if (type == T_AUTH_RESULT && len >= 1) {
        if (p[0] == 1) {
            if (len >= 17) save_key(cur_host_id, p + 1);
            authed = true;
            request_idr();
            return true;
        }
        if (p[0] == 2) { // wrong PIN, tries left
            u32 pin;
            if (!ask_pin(&pin, true)) {
                stop_reason = STOP_RETRY_ON_A;
                status("Pairing cancelled\nPress A to try again.\n");
                return false;
            }
            send_pkt(T_PIN, &pin, 4);
            return true;
        }
        stop_reason = STOP_RETRY_ON_A;
        status("The PC refused this 3DS\nOn the PC: right-click the tray icon and\nlook at Paired 3DS.\n\nWrong PIN 3 times? Wait a while first.\nPress A to try again.\n");
        return false;
    }
    return true;
}

// ---------------------------------------------------------------- sound / status

static void sound_init(void)
{
    ndsp_ok = R_SUCCEEDED(ndspInit());
    if (!ndsp_ok) return; // no DSP firmware dump: presses stay silent
    click_pcm = linearAlloc(CLICK_SAMPLES * sizeof(s16));
    if (!click_pcm) {
        ndspExit();
        ndsp_ok = false;
        return;
    }
    // a short, soft tick: a 2.4 kHz tone with a fast decay
    for (int i = 0; i < CLICK_SAMPLES; i++) {
        float t = (float)i / CLICK_RATE;
        float env = 1.0f;
        for (int k = 0; k < i / 60; k++) env *= 0.62f;
        float x = t * 2400.0f;
        float tri = 4.0f * (x - (int)x) - 2.0f;
        tri = tri > 1.0f ? 2.0f - tri : (tri < -1.0f ? -2.0f - tri : tri);
        click_pcm[i] = (s16)(tri * env * 9000.0f);
    }
    DSP_FlushDataCache(click_pcm, CLICK_SAMPLES * sizeof(s16));
    ndspSetOutputMode(NDSP_OUTPUT_STEREO);
    ndspChnReset(0);
    ndspChnSetInterp(0, NDSP_INTERP_LINEAR);
    ndspChnSetRate(0, CLICK_RATE);
    ndspChnSetFormat(0, NDSP_FORMAT_MONO_PCM16);
    float mix[12] = {0.8f, 0.8f};
    ndspChnSetMix(0, mix);
    memset(&click_buf, 0, sizeof(click_buf));
    click_buf.data_vaddr = click_pcm;
    click_buf.nsamples = CLICK_SAMPLES;
    click_buf.status = NDSP_WBUF_DONE;
}

static void play_click(void)
{
    if (!ndsp_ok) return;
    if (click_buf.status != NDSP_WBUF_DONE && click_buf.status != NDSP_WBUF_FREE) {
        ndspChnWaveBufClear(0); // still playing the last one: restart it
    }
    click_buf.status = NDSP_WBUF_FREE;
    ndspChnWaveBufAdd(0, &click_buf);
}

static void send_status(void)
{
    u8 st[3] = {0, 0, osGetWifiStrength()};
    u8 v = 0;
    if (mcu_ok && R_SUCCEEDED(MCUHWC_GetBatteryLevel(&v))) st[0] = v > 100 ? 100 : v;
    else if (ptm_ok && R_SUCCEEDED(PTMU_GetBatteryLevel(&v))) st[0] = v * 20; // 0-5 steps
    if (ptm_ok && R_SUCCEEDED(PTMU_GetBatteryChargeState(&v))) st[1] = v;
    send_pkt(T_STATUS, st, 3);
}

// Wait for the PC's UDP beacon. Returns false if the user quits.
static bool discover(char *ip, size_t iplen, u16 *port)
{
    if (read_host_file(ip, iplen, port)) return true;

    int us = socket(AF_INET, SOCK_DGRAM, 0);
    if (us < 0) {
        status("Network problem\nUDP socket failed (errno %d)\n\nPress START to quit.\n", errno);
        wait_key(KEY_START);
        return false;
    }
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons(BEACON_PORT);
    a.sin_addr.s_addr = INADDR_ANY;
    if (bind(us, (struct sockaddr *)&a, sizeof(a)) < 0) {
        status("Network problem\nUDP bind failed (errno %d)\n\nPress START to quit.\n", errno);
        close(us);
        wait_key(KEY_START);
        return false;
    }
    fcntl(us, F_SETFL, fcntl(us, F_GETFL, 0) | O_NONBLOCK);

    struct in_addr me = {.s_addr = gethostid()};
    status("Looking for your PC...\n"
           "Start Pocket Monitor on the PC. Same\n"
           "Wi-Fi as this 3DS (%s).\n"
           "Get the PC app free:\n"
           "github.com/loxivit/pocket-monitor\n\n"
           "Not found? Put the PC's IP address in\n"
           "/3ds/3dsmonitor/host.txt (SD card)\n",
           inet_ntoa(me));

    bool found = false;
    while (aptMainLoop()) {
        hidScanInput();
        if (hidKeysDown() & KEY_START) break;
        u8 buf[64];
        struct sockaddr_in from;
        socklen_t fl = sizeof(from);
        ssize_t n = recvfrom(us, buf, sizeof(buf), 0, (struct sockaddr *)&from, &fl);
        if (n >= 9 && memcmp(buf, "3DSMON1", 7) == 0) {
            snprintf(ip, iplen, "%s", inet_ntoa(from.sin_addr));
            *port = (u16)(buf[7] | (buf[8] << 8));
            found = true;
            break;
        }
        gspWaitForVBlank();
    }
    close(us);
    return found;
}

static bool connect_host(const char *ip, u16 port)
{
    status("Connecting...\n%s:%u\n", ip, port);
    sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) return false;
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    if (inet_aton(ip, &a.sin_addr) == 0 || connect(sock, (struct sockaddr *)&a, sizeof(a)) < 0) {
        close_sock();
        return false;
    }
    int one = 1;
    setsockopt(sock, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    fcntl(sock, F_SETFL, fcntl(sock, F_GETFL, 0) | O_NONBLOCK);
    rx_len = 0;
    authed = false;
    u8 hello[18];
    hello[0] = 1; // handshake version
    memcpy(hello + 1, device_id, 16);
    hello[17] = old_model ? 1 : 0; // the PC sends MPEG-1 to an original 3DS
    send_pkt(T_AUTH_REQ, hello, 18);
    return true;
}

// ---------------------------------------------------------------- video

static bool mvd_start(void)
{
    if (mvd_ready) {
        mvdstdExit();
        mvd_ready = false;
    }
    Result r = mvdstdInit(MVDMODE_VIDEOPROCESSING, MVD_INPUT_H264, MVD_OUTPUT_BGR565,
                          MVD_DEFAULT_WORKBUF_SIZE, NULL);
    if (R_FAILED(r)) {
        status("Video chip didn't start\nError 0x%08lx\n\n"
               "Needs a New 3DS or New 3DS XL\n"
               "with an up-to-date Luma3DS.\n\n"
               "Press A to try again.\n",
               r);
        return false;
    }
    // Stream is 240 wide x video_w tall: the framebuffer's native layout.
    mvdstdGenerateDefaultConfig(&mvd_cfg, 240, video_w, 240, video_w, NULL, (u32 *)dummy_out,
                                (u32 *)dummy_out);
    mvd_ready = true;
    return true;
}

// A swap only takes effect at the next screen refresh. Until then the "back"
// buffer is still on screen, and drawing into it tears the picture.
static void wait_for_swap(void)
{
    for (int i = 0; i < 40 && gspIsPresentPending(GSP_SCREEN_TOP); i++) // 20 ms at most
        svcSleepThread(500000);
    // At up to 30 fps, take two refreshes per picture: Wi-Fi delivers them unevenly
    // and this evens them out. Not on the original 3DS: it needs the time to decode.
    if (!old_model && pc_fps && pc_fps <= 30) gspWaitForVBlank();
}

static void decode_nal(const u8 *p, u32 len)
{
    if (!mvd_ready || len < 4 || len > NAL_MAX) return;
    memcpy(nal_buf, p, len);
    GSPGPU_FlushDataCache(nal_buf, len);
    Result r = mvdstdProcessVideoFrame(nal_buf, len, 0, NULL);
    if (!MVD_CHECKNALUPROC_SUCCESS(r)) {
        st_errors++;
        st_total_errors++;
        request_idr();
        return;
    }
    if (r == MVD_STATUS_PARAMSET || r == MVD_STATUS_INCOMPLETEPROCESSING) return;

    u8 *fb = gfxGetFramebuffer(GFX_TOP, GFX_LEFT, NULL, NULL);
    mvd_cfg.physaddr_outdata0 = osConvertVirtToPhys(fb);
    wait_for_swap();
    r = mvdstdRenderVideoFrame(&mvd_cfg, true);
    if (r != MVD_STATUS_OK) {
        st_errors++;
        st_total_errors++;
        request_idr();
        return;
    }
    gfxSwapBuffersGpu();
    st_frames++;
}

static bool handle_hello(const u8 *p, u32 len)
{
    if (len < 6) return false;
    u16 w = p[0] | (p[1] << 8);
    bool wide = p[4] != 0;
    if (p[5] != PROTO_VERSION || (w != 400 && w != 800)) {
        status("Versions don't match\n"
               "The PC sent v%u, %u px.\n"
               "Update Pocket Monitor on the PC and\n"
               "on this 3DS together.\n\n"
               "Press A to try again.\n",
               p[5], w);
        return false;
    }
    video_w = w;
    top_is_art = false;
    if (old_model) {
        if (w != 400) {
            status("Turn Wide mode off\nThis 3DS can't show it. On the PC:\nright-click the tray icon.\n\nPress A to try again.\n");
            return false;
        }
        if (!m1_start()) {
            status("Out of memory\nThe video decoder didn't fit.\n\nPress A to try again.\n");
            return false;
        }
        return true;
    }
    gfxSetWide(wide && w == 800);
    return mvd_start();
}

static void backlight_on(void)
{
    if (lcd_ok && backlight_off) GSPLCD_PowerOnBacklight(GSPLCD_SCREEN_BOTTOM);
    backlight_off = false;
}

static void show_console(void)
{
    bottom_is_image = false;
}

static void show_bottom_image(const u8 *p, u32 len)
{
    if (len < 2 || p[0] != 1) return; // 1 = zlib(RGB565)
    uLongf out = BOTTOM_BYTES;
    if (uncompress(bottom_buf, &out, p + 1, len - 1) != Z_OK || out != BOTTOM_BYTES) return;
    u8 *fb = gfxGetFramebuffer(GFX_BOTTOM, GFX_LEFT, NULL, NULL);
    memcpy(fb, bottom_buf, BOTTOM_BYTES);
    GSPGPU_FlushDataCache(fb, BOTTOM_BYTES);
    bottom_is_image = true;
}

// Parse every complete packet in rx. Returns false on protocol error.
static bool process_rx(void)
{
    u32 off = 0;
    while (rx_len - off >= 5) {
        u32 len;
        memcpy(&len, rx + off, 4);
        if (len < 1 || len > RX_SIZE - 5) return false;
        if (rx_len - off < 4 + len) break;
        u8 type = rx[off + 4];
        const u8 *pl = rx + off + 5;
        u32 plen = len - 1;
        if (type == T_CHALLENGE || type == T_AUTH_RESULT) {
            if (!handle_auth(type, pl, plen)) return false;
        } else if (type == T_SOUND) {
            play_click();
        } else if (type == T_HELLO && !authed) {
            // A PC app from before pairing existed: it streams but would never hear our
            // touches or buttons (we stay silent until logged in). Say so instead.
            stop_reason = STOP_RETRY_ON_A;
            status("The PC app is too old\nOn the PC: quit it from the tray and\nstart the newest copy.\n\nThen press A to try again.\n");
            return false;
        } else if (type == T_HELLO) {
            if (!handle_hello(pl, plen)) {
                if (plen >= 6) stop_reason = STOP_RETRY_ON_A; // it said why: keep that on screen
                return false;
            }
            request_idr();
        } else if (type == T_BOTTOM_IMAGE) {
            show_bottom_image(pl, plen);
        } else if (type == T_BOTTOM_CONSOLE) {
            show_console();
            st_t0 = 0; // redraw the status text right away
        } else if (type == T_FPS) {
            if (plen >= 1) pc_fps = pl[0];
        } else if (type == T_CONFIG) {
            if (plen >= 2) backlight_timeout_s = pl[0] | (pl[1] << 8);
        } else if (type == T_NAL && old_model) {
            // [show flag][one MPEG-1 picture]; only shown pictures are drawn and acked
            if (plen >= 2) {
                u16 *fb = (u16 *)gfxGetFramebuffer(GFX_TOP, GFX_LEFT, NULL, NULL);
                if (pl[0]) wait_for_swap();
                int r = m1_decode(pl + 1, plen - 1, fb, 240, 400, pl[0]);
                if (pl[0]) {
                    if (r == 1) {
                        gfxFlushBuffers();
                        gfxSwapBuffers();
                        st_frames++;
                    } else {
                        st_errors++;
                        st_total_errors++;
                        if (r <= 0) request_idr();
                    }
                    slices_seen++;
                    send_pkt(T_ACK, &slices_seen, 4);
                }
            }
        } else if (type == T_NAL) {
            decode_nal(pl, plen);
            u8 nt = plen >= 4 ? (pl[3] & 0x1f) : 0;
            if (nt == 1 || nt == 5) { // one slice = one frame; ack even if decoding failed
                slices_seen++;
                send_pkt(T_ACK, &slices_seen, 4);
            }
        }
        off += 4 + len;
    }
    if (off) {
        memmove(rx, rx + off, rx_len - off);
        rx_len -= off;
    }
    return true;
}

// ---------------------------------------------------------------- input

static bool touch_down;
static touchPosition last_touch;
static bool cstick_ok;            // New 3DS C-stick available (irrst)
static bool stick_active;         // a stick was pushed at the last send
static u32 held_sent = 0xFFFFFFFF; // last T_HELD sent (reset on each connection)

static bool outside_dead(const circlePosition *c)
{
    return c->dx * c->dx + c->dy * c->dy > STICK_DEAD * STICK_DEAD;
}

static void send_input(void)
{
    u32 held = hidKeysHeld();
    u32 down = hidKeysDown();
    u64 now = osGetTime();
    circlePosition cp = {0, 0}, cs = {0, 0};
    hidCircleRead(&cp);
    if (cstick_ok) {
        irrstScanInput();
        irrstCstickRead(&cs);
    }
    bool sticks = outside_dead(&cp) || outside_dead(&cs);
    if (down || (held & KEY_TOUCH) || sticks) {
        last_activity = now;
        if (backlight_off) {
            backlight_on();
            // the tap that wakes the screen shouldn't also click something
            if (held & KEY_TOUCH) swallow_touch = true;
        }
    } else if (lcd_ok && backlight_timeout_s && !backlight_off &&
               now - last_activity > backlight_timeout_s * 1000ULL) {
        GSPLCD_PowerOffBacklight(GSPLCD_SCREEN_BOTTOM);
        backlight_off = true;
    }
    if (swallow_touch) {
        if (!(held & KEY_TOUCH)) swallow_touch = false;
        held &= ~KEY_TOUCH;
    }

    // held A/L first, so the PC knows this app does press-and-hold before it sees the press
    u32 hmask = held & (KEY_A | KEY_L);
    if (hmask != held_sent && send_pkt(T_HELD, &hmask, 4)) held_sent = hmask;

    if (sticks || stick_active) { // stream while pushed, then one zero packet on release
        s16 sp[4] = {0, 0, 0, 0};
        if (outside_dead(&cp)) { sp[0] = cp.dx; sp[1] = cp.dy; }
        if (outside_dead(&cs)) { sp[2] = cs.dx; sp[3] = cs.dy; }
        if (send_pkt(T_STICK, sp, sizeof sp)) stick_active = sticks;
    }

    u32 rep = hidKeysDownRepeat();
    u32 send_mask = (down | (rep & (KEY_DUP | KEY_DDOWN | KEY_DLEFT | KEY_DRIGHT))) & ~KEY_START;
    // only the main buttons the host knows about
    send_mask &= KEY_A | KEY_B | KEY_SELECT | KEY_DRIGHT | KEY_DLEFT | KEY_DUP | KEY_DDOWN |
                 KEY_R | KEY_L | KEY_X | KEY_Y;
    if (send_mask) send_pkt(T_BUTTONS, &send_mask, 4);

    if (held & KEY_TOUCH) {
        touchPosition t;
        hidTouchRead(&t);
        if (!touch_down || t.px != last_touch.px || t.py != last_touch.py) {
            u8 pl[5] = {1, t.px & 0xff, t.px >> 8, t.py & 0xff, t.py >> 8};
            send_pkt(T_TOUCH, pl, 5);
            last_touch = t;
            touch_down = true;
        }
    } else if (touch_down) {
        u8 pl[5] = {0, last_touch.px & 0xff, last_touch.px >> 8, last_touch.py & 0xff,
                    last_touch.py >> 8};
        send_pkt(T_TOUCH, pl, 5);
        touch_down = false;
    }
}

// ---------------------------------------------------------------- main

// Returns false if the user quit.
static bool stream(const char *ip)
{
    st_frames = st_bytes = st_errors = st_total_errors = 0;
    slices_seen = 0;
    pc_fps = 0;
    last_activity = osGetTime();
    swallow_touch = false;
    st_t0 = osGetTime();
    u64 last_input = 0;
    touch_down = false;
    held_sent = 0xFFFFFFFF;
    stick_active = false;
    request_idr();

    while (aptMainLoop()) {
        u64 now = osGetTime();
        if (now - last_input >= 16) { // ~60 Hz input, independent of video rate
            last_input = now;
            hidScanInput();
            if (hidKeysDown() & KEY_START) return false;
            send_input();
        }
        if (authed && now - last_status >= 5000) { // battery / Wi-Fi for the PC
            last_status = now;
            send_status();
        }

        bool got = false;
        while (rx_len < RX_SIZE) {
            ssize_t n = recv(sock, rx + rx_len, RX_SIZE - rx_len, 0);
            if (n > 0) {
                rx_len += n;
                st_bytes += n;
                got = true;
                continue;
            }
            if (n == 0) {
                status("Disconnected\nThe PC closed the connection.\n");
                return true;
            }
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            status("Connection lost\nTrying again... (errno %d)\n", errno);
            return true;
        }
        if (got && !process_rx()) {
            if (stop_reason == STOP_NONE) status("Reconnecting...\nThe PC sent something unreadable.\n");
            return true;
        }

        if (now - st_t0 >= 1000) {
            float dt = (now - st_t0) / 1000.0f;
            status("Connected\n%s\n"
                   "%u x 240%s, %.1f fps\n"
                   "%lu kbps"
                   ", errors: %lu (%lu total)\n\n"
                   "Touch here to move the PC's mouse.\n"
                   "Hold the stylus down to drag.\n"
                   "HOME is off in this app.\n",
                   ip, video_w, video_w == 800 ? " (wide)" : "", st_frames / dt,
                   (unsigned long)(st_bytes * 8 / dt / 1000), (unsigned long)st_errors,
                   (unsigned long)st_total_errors);
            st_t0 = now;
            st_frames = st_bytes = st_errors = 0;
        }
        if (!got) svcSleepThread(1000000); // 1 ms
    }
    return false;
}

int main(void)
{
    osSetSpeedupEnable(true);
    gfxInit(GSP_RGB565_OES, GSP_BGR8_OES, false);
    consoleInit(GFX_BOTTOM, NULL); // sets the bottom screen up as one RGB565 buffer
    load_art();
    hidSetRepeatParameters(20, 5); // d-pad repeat: 320 ms delay, then every 80 ms

    bool is_new = false;
    APT_CheckNew3DS(&is_new);

    soc_buf = memalign(0x1000, SOC_BUF_SIZE);
    rx = malloc(RX_SIZE);
    nal_buf = linearMemAlign(NAL_MAX, 0x40);
    dummy_out = linearMemAlign(0x1000, 0x40);
    bottom_buf = malloc(BOTTOM_BYTES);
    lcd_ok = R_SUCCEEDED(gspLcdInit());
    psInit();
    mcu_ok = R_SUCCEEDED(mcuHwcInit());
    ptm_ok = R_SUCCEEDED(ptmuInit());
    load_identity();
    sound_init();
    // Going to the HOME Menu while streaming hangs the console (seen on hardware;
    // releasing the decoder first didn't help), so HOME is off. START quits.
    aptSetHomeAllowed(false);
    cstick_ok = is_new && R_SUCCEEDED(irrstInit());

    bool ok = true;
    old_model = !is_new; // works, in software video mode (lower frame rate)
    if (!soc_buf || !rx || !nal_buf || !dummy_out || !bottom_buf) {
        status("Out of memory\nPress START to quit.\n");
        ok = false;
    } else if (R_FAILED(socInit(soc_buf, SOC_BUF_SIZE))) {
        status("Network problem\nCouldn't start the network.\nPress START to quit.\n");
        ok = false;
    }

    while (ok && aptMainLoop()) {
        show_top_art();
        if (gethostid() == 0) {
            status("No Wi-Fi\nTurn on Wi-Fi, then press A.\n");
            if (wait_key(KEY_A | KEY_START) & KEY_START) break;
            continue;
        }
        char ip[48];
        u16 port;
        if (!discover(ip, sizeof(ip), &port)) break;
        if (!connect_host(ip, port)) {
            status("Can't reach the PC\n%s:%u\nTrying again in 2 seconds...\n\nHold START to quit.\n", ip, port);
            u32 quit = 0;
            for (int i = 0; i < 40 && !quit; i++) { // 2 s; HOME is off, so START must work here
                svcSleepThread(50000000LL);
                hidScanInput();
                quit = hidKeysHeld() & KEY_START;
            }
            if (quit) break;
            continue;
        }
        stop_reason = STOP_NONE;
        bool keep_going = stream(ip);
        close_sock();
        backlight_on();
        if (bottom_is_image) {
            show_console();
            status("Disconnected\nLooking for the PC again...\n");
        }
        if (keep_going && stop_reason == STOP_RETRY_ON_A) { // a message the user has to read
            if (wait_key(KEY_A | KEY_START) & KEY_START) break;
            continue;
        }
        if (!keep_going) break;
        svcSleepThread(1000000000LL);
    }

    if (!ok) wait_key(KEY_START); // leave the error on screen
    close_sock();
    backlight_on();
    if (lcd_ok) gspLcdExit();
    free(bottom_buf);
    if (ndsp_ok) {
        ndspExit();
        linearFree(click_pcm);
    }
    if (mcu_ok) mcuHwcExit();
    if (ptm_ok) ptmuExit();
    psExit();
    if (mvd_ready) mvdstdExit();
    m1_stop();
    if (cstick_ok) irrstExit();
    socExit();
    if (nal_buf) linearFree(nal_buf);
    if (dummy_out) linearFree(dummy_out);
    free(rx);
    free(soc_buf);
    gfxExit();
    return 0;
}
