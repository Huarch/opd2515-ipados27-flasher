// SPDX-License-Identifier: MIT
// OPD2515 iPadOS 27 pure-software remote screen capture & virtual HID control.
// Uses IOMobileFramebuffer for display capture and IOHIDUserDevice for native
// AppleUserHIDEventDriver touch / consumer-key / keyboard input.
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <ImageIO/ImageIO.h>
#import <arpa/inet.h>
#import <dlfcn.h>
#import <mach/mach.h>
#import <netinet/in.h>
#import <signal.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/socket.h>
#import <unistd.h>

typedef void *IOHIDUserDeviceRef;
typedef IOHIDUserDeviceRef (*UserDevCreate_fn)(CFAllocatorRef, CFDictionaryRef);
typedef int (*UserDevHandleReport_fn)(IOHIDUserDeviceRef, uint8_t *, CFIndex);
typedef void (*UserDevRegGetRep_fn)(IOHIDUserDeviceRef, int (*)(void *, int, uint32_t, uint8_t *, CFIndex *), void *);

typedef int (*IOMFBGetMainDisplay_fn)(void **conn);
typedef int (*IOMFBGetDisplaySize_fn)(void *conn, CGSize *sz);
typedef int (*IOMFBCopyLayerDisplayedSurface_fn)(void *conn, int layer, IOSurfaceRef *out);
typedef int (*IOMFBGetLayerDefaultSurface_fn)(void *conn, int layer, IOSurfaceRef *out);

typedef kern_return_t (*IOSurfaceLock_fn)(IOSurfaceRef buffer, uint32_t options, uint32_t *seed);
typedef kern_return_t (*IOSurfaceUnlock_fn)(IOSurfaceRef buffer, uint32_t options, uint32_t *seed);
typedef void *(*IOSurfaceGetBaseAddress_fn)(IOSurfaceRef buffer);
typedef size_t (*IOSurfaceGetBytesPerRow_fn)(IOSurfaceRef buffer);
typedef size_t (*IOSurfaceGetWidth_fn)(IOSurfaceRef buffer);
typedef size_t (*IOSurfaceGetHeight_fn)(IOSurfaceRef buffer);

static void *gIO = NULL, *gIOS = NULL, *gIOMFB = NULL;
static UserDevCreate_fn fnDevCreate = NULL;
static UserDevHandleReport_fn fnDevReport = NULL;
static UserDevRegGetRep_fn fnDevRegGet = NULL;

static IOHIDUserDeviceRef gTouchDev = NULL;
static IOHIDUserDeviceRef gConsumerDev = NULL;
static IOHIDUserDeviceRef gKbdDev = NULL;
static uint16_t gScanTime = 100;
static volatile sig_atomic_t gRunning = 1;

static void on_sig(int s) { (void)s; gRunning = 0; }

// ---- HID Report Descriptors ----
static const uint8_t kTouchDesc[] = {
    0x05, 0x0D, 0x09, 0x04, 0xA1, 0x01,
    0x85, 0x01, 0x09, 0x22, 0xA1, 0x02,
    0x09, 0x42, 0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x01, 0x81, 0x02, // Tip
    0x09, 0x32, 0x81, 0x02,                                                 // In Range
    0x09, 0x47, 0x81, 0x02,                                                 // Confidence
    0x95, 0x05, 0x81, 0x03,                                                 // pad
    0x75, 0x08, 0x09, 0x51, 0x25, 0x7F, 0x95, 0x01, 0x81, 0x02,             // Contact ID
    0x05, 0x01, 0x09, 0x30,
    0x55, 0x0E, 0x65, 0x11, 0x35, 0x00, 0x46, 0x4A, 0x05,                   // Phys X 13.54cm
    0x15, 0x00, 0x26, 0xFF, 0x7F, 0x75, 0x10, 0x95, 0x01, 0x81, 0x02,       // Log X 0..32767
    0x09, 0x31, 0x46, 0xEE, 0x07, 0x81, 0x02,                               // Y Phys 20.30cm
    0x55, 0x00, 0x65, 0x00, 0xC0,
    0x05, 0x0D, 0x09, 0x56, 0x66, 0x01, 0x10, 0x55, 0x0C,
    0x15, 0x00, 0x27, 0xFF, 0xFF, 0x00, 0x00, 0x75, 0x10, 0x95, 0x01, 0x81, 0x02, // Scan Time
    0x09, 0x54, 0x55, 0x00, 0x65, 0x00, 0x15, 0x00, 0x25, 0x0A, 0x75, 0x08, 0x95, 0x01, 0x81, 0x02, // Count
    0x85, 0x02, 0x09, 0x55, 0x15, 0x01, 0x25, 0x0A, 0x75, 0x08, 0x95, 0x01, 0xB1, 0x02, // Feature Max
    0xC0
};

static const uint8_t kConsumerDesc[] = {
    0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01,
    0x85, 0x01, 0x15, 0x00, 0x26, 0xFF, 0x03,
    0x19, 0x00, 0x2A, 0xFF, 0x03, 0x75, 0x10, 0x95, 0x01, 0x81, 0x00,
    0xC0
};

// Standard 6KRO boot keyboard (Report ID 1: modifier, reserved, 6 keycodes)
static const uint8_t kKeyboardDesc[] = {
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01,
    0x85, 0x01,
    0x05, 0x07, 0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02, // modifiers
    0x95, 0x01, 0x75, 0x08, 0x81, 0x01, // reserved
    0x95, 0x06, 0x75, 0x08, 0x15, 0x00, 0x25, 0x65,
    0x05, 0x07, 0x19, 0x00, 0x29, 0x65, 0x81, 0x00, // keycodes
    0xC0
};

static int onTouchGetReport(void *refcon, int type, uint32_t reportID, uint8_t *report, CFIndex *reportLength) {
    (void)refcon; (void)type;
    if (reportID == 2 && *reportLength >= 2) {
        report[0] = 2; report[1] = 10; *reportLength = 2; return 0;
    }
    return -1;
}

static void load_fw(void) {
    gIO = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_NOW);
    gIOS = dlopen("/System/Library/Frameworks/IOSurface.framework/IOSurface", RTLD_NOW);
    gIOMFB = dlopen("/System/Library/PrivateFrameworks/IOMobileFramebuffer.framework/IOMobileFramebuffer", RTLD_NOW);
    if (gIO) {
        fnDevCreate = (UserDevCreate_fn)dlsym(gIO, "IOHIDUserDeviceCreate");
        fnDevReport = (UserDevHandleReport_fn)dlsym(gIO, "IOHIDUserDeviceHandleReport");
        fnDevRegGet = (UserDevRegGetRep_fn)dlsym(gIO, "IOHIDUserDeviceRegisterGetReportCallback");
    }
}

static void ensure_touch(int waitMs) {
    if (gTouchDev || !fnDevCreate) return;
    NSDictionary *props = @{
        @"ReportDescriptor": [NSData dataWithBytes:kTouchDesc length:sizeof(kTouchDesc)],
        @"Product": @"OPD2515 Virtual Touch",
        @"Manufacturer": @"UniXNU",
        @"PrimaryUsagePage": @(0x0D),
        @"PrimaryUsage": @(0x04),
        @"DisplayIntegrated": @YES,
        @"Built-In": @YES,
        @"Transport": @"Virtual",
        @"VendorID": @(0x05AC),
        @"ProductID": @(0x9997),
    };
    gTouchDev = fnDevCreate(kCFAllocatorDefault, (__bridge CFDictionaryRef)props);
    if (gTouchDev && fnDevRegGet) fnDevRegGet(gTouchDev, onTouchGetReport, NULL);
    if (gTouchDev && waitMs > 0) usleep((useconds_t)waitMs * 1000);
}

static void ensure_consumer(int waitMs) {
    if (gConsumerDev || !fnDevCreate) return;
    NSDictionary *props = @{
        @"ReportDescriptor": [NSData dataWithBytes:kConsumerDesc length:sizeof(kConsumerDesc)],
        @"Product": @"OPD2515 Virtual Keys",
        @"Manufacturer": @"UniXNU",
        @"PrimaryUsagePage": @(0x0C),
        @"PrimaryUsage": @(0x01),
        @"Built-In": @YES,
        @"Transport": @"Virtual",
        @"VendorID": @(0x05AC),
        @"ProductID": @(0x9998),
    };
    gConsumerDev = fnDevCreate(kCFAllocatorDefault, (__bridge CFDictionaryRef)props);
    if (gConsumerDev && waitMs > 0) usleep((useconds_t)waitMs * 1000);
}

static void ensure_kbd(int waitMs) {
    if (gKbdDev || !fnDevCreate) return;
    NSDictionary *props = @{
        @"ReportDescriptor": [NSData dataWithBytes:kKeyboardDesc length:sizeof(kKeyboardDesc)],
        @"Product": @"OPD2515 Virtual Keyboard",
        @"Manufacturer": @"UniXNU",
        @"PrimaryUsagePage": @(0x01),
        @"PrimaryUsage": @(0x06),
        @"Built-In": @YES,
        @"Transport": @"Virtual",
        @"VendorID": @(0x05AC),
        @"ProductID": @(0x9996),
    };
    gKbdDev = fnDevCreate(kCFAllocatorDefault, (__bridge CFDictionaryRef)props);
    if (gKbdDev && waitMs > 0) usleep((useconds_t)waitMs * 1000);
}

// ---- Actions ----
static void send_touch(float nx, float ny, BOOL down) {
    if (!gTouchDev || !fnDevReport) return;
    if (nx < 0) nx = 0; if (nx > 1) nx = 1;
    if (ny < 0) ny = 0; if (ny > 1) ny = 1;
    uint16_t ix = (uint16_t)(nx * 32767.0f);
    uint16_t iy = (uint16_t)(ny * 32767.0f);
    uint8_t rep[10] = {
        1, down ? 0x07 : 0x04, 1,
        (uint8_t)(ix & 0xFF), (uint8_t)(ix >> 8),
        (uint8_t)(iy & 0xFF), (uint8_t)(iy >> 8),
        (uint8_t)(gScanTime & 0xFF), (uint8_t)(gScanTime >> 8),
        down ? 1 : 0
    };
    fnDevReport(gTouchDev, rep, sizeof(rep));
    gScanTime += 160;
}

static void do_tap(float nx, float ny, int holdMs) {
    send_touch(nx, ny, YES);
    usleep((useconds_t)(holdMs > 0 ? holdMs : 60) * 1000);
    send_touch(nx, ny, NO);
}

static void do_swipe(float x1, float y1, float x2, float y2, int durMs, int steps) {
    if (steps < 2) steps = 12;
    int stepUs = (durMs > 0 ? durMs : 300) * 1000 / steps;
    for (int i = 0; i <= steps; i++) {
        float t = (float)i / (float)steps;
        send_touch(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, i < steps);
        if (i < steps) usleep((useconds_t)stepUs);
    }
}

static void do_consumer(uint16_t usage, int holdMs) {
    if (!gConsumerDev || !fnDevReport) return;
    uint8_t down[3] = {1, (uint8_t)(usage & 0xFF), (uint8_t)(usage >> 8)};
    uint8_t up[3] = {1, 0, 0};
    fnDevReport(gConsumerDev, down, sizeof(down));
    usleep((useconds_t)(holdMs > 0 ? holdMs : 80) * 1000);
    fnDevReport(gConsumerDev, up, sizeof(up));
}

static uint16_t named_consumer_usage(const char *nm) {
    if (strcasecmp(nm, "home") == 0) return 0x0040;
    if (strcasecmp(nm, "power") == 0 || strcasecmp(nm, "lock") == 0 || strcasecmp(nm, "wake") == 0) return 0x0030;
    if (strcasecmp(nm, "volup") == 0) return 0x00E9;
    if (strcasecmp(nm, "voldown") == 0) return 0x00EA;
    if (strcasecmp(nm, "mute") == 0) return 0x00E2;
    if (strcasecmp(nm, "play") == 0) return 0x00CD;
    return (uint16_t)strtoul(nm, NULL, 0);
}

static void send_kbd(uint8_t mod, uint8_t key, int holdMs) {
    if (!gKbdDev || !fnDevReport) return;
    uint8_t down[9] = {1, mod, 0, key, 0, 0, 0, 0, 0};
    uint8_t up[9] = {1, 0, 0, 0, 0, 0, 0, 0, 0};
    fnDevReport(gKbdDev, down, sizeof(down));
    usleep((useconds_t)(holdMs > 0 ? holdMs : 30) * 1000);
    fnDevReport(gKbdDev, up, sizeof(up));
    usleep(25 * 1000);
}

static BOOL ascii_to_hid(char c, uint8_t *mod, uint8_t *key) {
    *mod = 0; *key = 0;
    if (c >= 'a' && c <= 'z') { *key = 0x04 + (c - 'a'); return YES; }
    if (c >= 'A' && c <= 'Z') { *mod = 0x02; *key = 0x04 + (c - 'A'); return YES; }
    if (c >= '1' && c <= '9') { *key = 0x1E + (c - '1'); return YES; }
    if (c == '0') { *key = 0x27; return YES; }
    switch (c) {
        case '\n': case '\r': *key = 0x28; return YES;
        case '\b': *key = 0x2A; return YES;
        case '\t': *key = 0x2B; return YES;
        case ' ':  *key = 0x2C; return YES;
        case '-':  *key = 0x2D; return YES;
        case '_':  *mod = 0x02; *key = 0x2D; return YES;
        case '=':  *key = 0x2E; return YES;
        case '+':  *mod = 0x02; *key = 0x2E; return YES;
        case '[':  *key = 0x2F; return YES;
        case '{':  *mod = 0x02; *key = 0x2F; return YES;
        case ']':  *key = 0x30; return YES;
        case '}':  *mod = 0x02; *key = 0x30; return YES;
        case '\\': *key = 0x31; return YES;
        case '|':  *mod = 0x02; *key = 0x31; return YES;
        case ';':  *key = 0x33; return YES;
        case ':':  *mod = 0x02; *key = 0x33; return YES;
        case '\'': *key = 0x34; return YES;
        case '"':  *mod = 0x02; *key = 0x34; return YES;
        case '`':  *key = 0x35; return YES;
        case '~':  *mod = 0x02; *key = 0x35; return YES;
        case ',':  *key = 0x36; return YES;
        case '<':  *mod = 0x02; *key = 0x36; return YES;
        case '.':  *key = 0x37; return YES;
        case '>':  *mod = 0x02; *key = 0x37; return YES;
        case '/':  *key = 0x38; return YES;
        case '?':  *mod = 0x02; *key = 0x38; return YES;
        case '!':  *mod = 0x02; *key = 0x1E; return YES;
        case '@':  *mod = 0x02; *key = 0x1F; return YES;
        case '#':  *mod = 0x02; *key = 0x20; return YES;
        case '$':  *mod = 0x02; *key = 0x21; return YES;
        case '%':  *mod = 0x02; *key = 0x22; return YES;
        case '^':  *mod = 0x02; *key = 0x23; return YES;
        case '&':  *mod = 0x02; *key = 0x24; return YES;
        case '*':  *mod = 0x02; *key = 0x25; return YES;
        case '(':  *mod = 0x02; *key = 0x26; return YES;
        case ')':  *mod = 0x02; *key = 0x27; return YES;
        default: return NO;
    }
}

static uint8_t named_hid_key(const char *s) {
    if (strcasecmp(s, "enter") == 0 || strcasecmp(s, "return") == 0) return 0x28;
    if (strcasecmp(s, "esc") == 0 || strcasecmp(s, "escape") == 0) return 0x29;
    if (strcasecmp(s, "bs") == 0 || strcasecmp(s, "backspace") == 0) return 0x2A;
    if (strcasecmp(s, "tab") == 0) return 0x2B;
    if (strcasecmp(s, "space") == 0) return 0x2C;
    if (strcasecmp(s, "right") == 0) return 0x4F;
    if (strcasecmp(s, "left") == 0) return 0x50;
    if (strcasecmp(s, "down") == 0) return 0x51;
    if (strcasecmp(s, "up") == 0) return 0x52;
    if (strlen(s) == 1) {
        uint8_t m = 0, k = 0;
        if (ascii_to_hid(s[0], &m, &k)) return k;
    }
    return (uint8_t)strtoul(s, NULL, 0);
}

static NSData *capture_image_data(int maxDim, BOOL png, double quality, size_t *outW, size_t *outH) {
    IOMFBGetMainDisplay_fn getMain = (IOMFBGetMainDisplay_fn)dlsym(gIOMFB, "IOMobileFramebufferGetMainDisplay");
    IOMFBCopyLayerDisplayedSurface_fn copyDisp = (IOMFBCopyLayerDisplayedSurface_fn)dlsym(gIOMFB, "IOMobileFramebufferCopyLayerDisplayedSurface");
    IOMFBGetLayerDefaultSurface_fn getDef = (IOMFBGetLayerDefaultSurface_fn)dlsym(gIOMFB, "IOMobileFramebufferGetLayerDefaultSurface");
    IOSurfaceLock_fn lock = (IOSurfaceLock_fn)dlsym(gIOS, "IOSurfaceLock");
    IOSurfaceUnlock_fn unlock = (IOSurfaceUnlock_fn)dlsym(gIOS, "IOSurfaceUnlock");
    IOSurfaceGetBaseAddress_fn getBase = (IOSurfaceGetBaseAddress_fn)dlsym(gIOS, "IOSurfaceGetBaseAddress");
    IOSurfaceGetBytesPerRow_fn getBPR = (IOSurfaceGetBytesPerRow_fn)dlsym(gIOS, "IOSurfaceGetBytesPerRow");
    IOSurfaceGetWidth_fn getW = (IOSurfaceGetWidth_fn)dlsym(gIOS, "IOSurfaceGetWidth");
    IOSurfaceGetHeight_fn getH = (IOSurfaceGetHeight_fn)dlsym(gIOS, "IOSurfaceGetHeight");

    void *conn = NULL;
    int kr = getMain ? getMain(&conn) : -1;
    if (kr != 0 || !conn) {
        fprintf(stderr, "iomfb getMain kr=0x%x conn=%p\n", kr, conn);
        return nil;
    }
    IOSurfaceRef surf = NULL;
    BOOL needRelease = NO;
    int cr = copyDisp ? copyDisp(conn, 0, &surf) : -1;
    if (cr == 0 && surf) {
        needRelease = YES;
    } else {
        int dr = getDef ? getDef(conn, 0, &surf) : -1;
        if (dr != 0 || !surf) {
            fprintf(stderr, "iomfb copy=0x%x def=0x%x surf=%p\n", cr, dr, surf);
            return nil;
        }
    }
    lock(surf, 1, NULL);
    void *base = getBase(surf);
    size_t w = getW(surf), h = getH(surf), bpr = getBPR(surf);
    if (outW) *outW = w;
    if (outH) *outH = h;
    if (!base || !w || !h) {
        unlock(surf, 1, NULL);
        if (needRelease) CFRelease(surf);
        return nil;
    }
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGBitmapInfo bi = kCGBitmapByteOrder32Little | kCGImageAlphaNoneSkipFirst;
    CGDataProviderRef prov = CGDataProviderCreateWithData(NULL, base, bpr * h, NULL);
    CGImageRef full = CGImageCreate(w, h, 8, 32, bpr, cs, bi, prov, NULL, false, kCGRenderingIntentDefault);
    CGImageRef img = full;
    BOOL scaled = NO;
    if (maxDim > 0 && ((int)w > maxDim || (int)h > maxDim)) {
        double sc = (double)maxDim / (double)(w > h ? w : h);
        size_t nw = (size_t)(w * sc), nh = (size_t)(h * sc);
        CGContextRef ctx = CGBitmapContextCreate(NULL, nw, nh, 8, nw * 4, cs, bi);
        if (ctx) {
            CGContextSetInterpolationQuality(ctx, kCGInterpolationMedium);
            CGContextDrawImage(ctx, CGRectMake(0, 0, nw, nh), full);
            img = CGBitmapContextCreateImage(ctx);
            scaled = (img != NULL);
            CGContextRelease(ctx);
        }
    }
    NSMutableData *buf = [NSMutableData data];
    CGImageDestinationRef dst = CGImageDestinationCreateWithData(
        (__bridge CFMutableDataRef)buf, png ? CFSTR("public.png") : CFSTR("public.jpeg"), 1, NULL);
    if (dst && img) {
        NSDictionary *opts = png ? @{} : @{(__bridge NSString *)kCGImageDestinationLossyCompressionQuality: @(quality)};
        CGImageDestinationAddImage(dst, img, (__bridge CFDictionaryRef)opts);
        CGImageDestinationFinalize(dst);
    }
    if (dst) CFRelease(dst);
    if (scaled && img) CGImageRelease(img);
    if (full) CGImageRelease(full);
    if (prov) CGDataProviderRelease(prov);
    CGColorSpaceRelease(cs);
    unlock(surf, 1, NULL);
    if (needRelease) CFRelease(surf);
    return buf.length ? buf : nil;
}

// ---- Optional low-latency HTTP daemon mode (token required from env OPD_CTRL_TOKEN) ----
static void send_http(int fd, int code, const char *status, const char *ctype, const void *bytes, size_t len) {
    char hdr[512];
    int hlen = snprintf(hdr, sizeof(hdr),
        "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n",
        code, status, ctype, len);
    (void)write(fd, hdr, (size_t)hlen);
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = write(fd, (const uint8_t *)bytes + sent, len - sent);
        if (n <= 0) break;
        sent += (size_t)n;
    }
}

static void send_json(int fd, int code, NSDictionary *obj) {
    NSData *d = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil];
    send_http(fd, code, code == 200 ? "OK" : "Error", "application/json", d.bytes, d.length);
}

static int run_serve(int port) {
    const char *envTok = getenv("OPD_CTRL_TOKEN");
    if (!envTok || strlen(envTok) < 16) {
        fprintf(stderr, "OPD_CTRL_TOKEN missing\n");
        return 2;
    }
    NSString *authTok = [NSString stringWithUTF8String:envTok];
    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    signal(SIGPIPE, SIG_IGN);

    // Attach all 3 virtual HID devices once so every action is <30ms
    ensure_touch(0);
    ensure_consumer(0);
    ensure_kbd(0);
    usleep(1200 * 1000);

    int sfd = socket(AF_INET, SOCK_STREAM, 0);
    int yes = 1;
    setsockopt(sfd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(sfd, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(sfd, 16) != 0) {
        perror("bind/listen");
        close(sfd);
        return 3;
    }
    printf("[opd_ctrl] serving on :%d\n", port);
    while (gRunning) {
        fd_set fds; FD_ZERO(&fds); FD_SET(sfd, &fds);
        struct timeval tv = {1, 0};
        if (select(sfd + 1, &fds, NULL, NULL, &tv) <= 0) continue;
        int cfd = accept(sfd, NULL, NULL);
        if (cfd < 0) continue;
        @autoreleasepool {
            char buf[65536];
            ssize_t total = 0, n = 0;
            struct timeval rtv = {2, 0};
            setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &rtv, sizeof(rtv));
            while (total < (ssize_t)sizeof(buf) - 1 && (n = read(cfd, buf + total, sizeof(buf) - 1 - total)) > 0) {
                total += n;
                buf[total] = '\0';
                char *sep = strstr(buf, "\r\n\r\n");
                if (sep) {
                    const char *cl = strcasestr(buf, "Content-Length:");
                    int need = cl ? atoi(cl + 15) : 0;
                    if ((buf + total) - (sep + 4) >= need) break;
                }
            }
            if (total <= 0) { close(cfd); continue; }
            NSString *raw = [[NSString alloc] initWithBytes:buf length:(NSUInteger)total encoding:NSUTF8StringEncoding];
            NSRange sepR = [raw rangeOfString:@"\r\n\r\n"];
            if (sepR.location == NSNotFound) { close(cfd); continue; }
            NSArray *hdrLines = [[raw substringToIndex:sepR.location] componentsSeparatedByString:@"\r\n"];
            NSArray *reqParts = [hdrLines.firstObject componentsSeparatedByString:@" "];
            if (reqParts.count < 2) { close(cfd); continue; }
            NSString *method = reqParts[0];
            NSString *fullPath = reqParts[1];
            NSString *tok = nil;
            for (NSUInteger i = 1; i < hdrLines.count; i++) {
                NSRange cr = [hdrLines[i] rangeOfString:@":"];
                if (cr.location != NSNotFound &&
                    [[hdrLines[i] substringToIndex:cr.location] caseInsensitiveCompare:@"X-OPD-Token"] == NSOrderedSame) {
                    tok = [[hdrLines[i] substringFromIndex:cr.location + 1] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
                }
            }
            if (!tok || ![tok isEqualToString:authTok]) {
                send_json(cfd, 401, @{@"ok": @NO, @"error": @"unauthorized"});
                close(cfd); continue;
            }
            NSURLComponents *uc = [NSURLComponents componentsWithString:[@"http://x" stringByAppendingString:fullPath]];
            NSString *path = uc.path ?: @"/";
            NSMutableDictionary *q = [NSMutableDictionary dictionary];
            for (NSURLQueryItem *qi in uc.queryItems) if (qi.value) q[qi.name] = qi.value;
            NSString *bodyStr = [raw substringFromIndex:sepR.location + 4];
            NSDictionary *j = bodyStr.length ? [NSJSONSerialization JSONObjectWithData:[bodyStr dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil] : @{};
            if (![j isKindOfClass:[NSDictionary class]]) j = @{};

            if ([path isEqualToString:@"/ping"]) {
                send_json(cfd, 200, @{@"ok": @YES, @"service": @"opd-ctrl", @"pid": @(getpid()),
                                      @"touch": @(gTouchDev != NULL), @"consumer": @(gConsumerDev != NULL), @"kbd": @(gKbdDev != NULL)});
            } else if ([path isEqualToString:@"/stop"]) {
                send_json(cfd, 200, @{@"ok": @YES});
                gRunning = 0;
            } else if ([path isEqualToString:@"/shot"]) {
                int maxDim = q[@"max"] ? [q[@"max"] intValue] : 1024;
                BOOL png = [q[@"fmt"] isEqualToString:@"png"];
                double qual = q[@"q"] ? [q[@"q"] doubleValue] : 0.80;
                size_t w = 0, h = 0;
                NSData *img = capture_image_data(maxDim, png, qual, &w, &h);
                if (img) send_http(cfd, 200, "OK", png ? "image/png" : "image/jpeg", img.bytes, img.length);
                else send_json(cfd, 500, @{@"ok": @NO, @"error": @"capture failed"});
            } else if ([method isEqualToString:@"POST"] && [path isEqualToString:@"/tap"]) {
                do_tap([j[@"x"] floatValue], [j[@"y"] floatValue], j[@"ms"] ? [j[@"ms"] intValue] : 60);
                send_json(cfd, 200, @{@"ok": @YES});
            } else if ([method isEqualToString:@"POST"] && [path isEqualToString:@"/swipe"]) {
                do_swipe([j[@"x1"] floatValue], [j[@"y1"] floatValue], [j[@"x2"] floatValue], [j[@"y2"] floatValue],
                         j[@"ms"] ? [j[@"ms"] intValue] : 300, j[@"steps"] ? [j[@"steps"] intValue] : 16);
                send_json(cfd, 200, @{@"ok": @YES});
            } else if ([method isEqualToString:@"POST"] && [path isEqualToString:@"/key"]) {
                NSString *nm = [j[@"name"] isKindOfClass:[NSString class]] ? j[@"name"] : @"home";
                int ms = j[@"ms"] ? [j[@"ms"] intValue] : 80;
                do_consumer(named_consumer_usage(nm.UTF8String), ms);
                send_json(cfd, 200, @{@"ok": @YES});
            } else if ([method isEqualToString:@"POST"] && [path isEqualToString:@"/combo"]) {
                uint8_t mod = j[@"mod"] ? (uint8_t)[j[@"mod"] intValue] : 0;
                NSString *nm = [j[@"key"] isKindOfClass:[NSString class]] ? j[@"key"] : @"";
                send_kbd(mod, named_hid_key(nm.UTF8String), j[@"ms"] ? [j[@"ms"] intValue] : 50);
                send_json(cfd, 200, @{@"ok": @YES});
            } else if ([method isEqualToString:@"POST"] && [path isEqualToString:@"/type"]) {
                NSString *txt = [j[@"text"] isKindOfClass:[NSString class]] ? j[@"text"] : @"";
                const char *s = txt.UTF8String ?: "";
                int sent = 0;
                for (const char *p = s; *p; p++) {
                    uint8_t m = 0, k = 0;
                    if (ascii_to_hid(*p, &m, &k)) { send_kbd(m, k, 20); sent++; }
                }
                send_json(cfd, 200, @{@"ok": @YES, @"sent": @(sent)});
            } else {
                send_json(cfd, 404, @{@"ok": @NO, @"error": @"not found"});
            }
            close(cfd);
        }
    }
    close(sfd);
    if (gTouchDev) CFRelease((CFTypeRef)gTouchDev);
    if (gConsumerDev) CFRelease((CFTypeRef)gConsumerDev);
    if (gKbdDev) CFRelease((CFTypeRef)gKbdDev);
    return 0;
}

int main(int argc, char **argv) {
    setvbuf(stdout, NULL, _IONBF, 0);
    @autoreleasepool {
        load_fw();
        const char *cmd = argc >= 2 ? argv[1] : "shot";
        if (strcmp(cmd, "shot") == 0) {
            const char *outPath = argc >= 3 ? argv[2] : "/private/var/tmp/opd_shot.jpg";
            int maxDim = argc >= 4 ? atoi(argv[3]) : 1024;
            BOOL png = strstr(outPath, ".png") != NULL;
            size_t w = 0, h = 0;
            NSData *img = capture_image_data(maxDim, png, 0.80, &w, &h);
            if (!img) { fprintf(stderr, "capture failed\n"); return 2; }
            if (![img writeToFile:[NSString stringWithUTF8String:outPath] atomically:YES]) return 3;
            printf("{\"ok\":true,\"w\":%zu,\"h\":%zu,\"bytes\":%lu,\"path\":\"%s\"}\n",
                   w, h, (unsigned long)img.length, outPath);
            return 0;
        }
        if (strcmp(cmd, "tap") == 0 && argc >= 4) {
            ensure_touch(1200);
            if (!gTouchDev) { fprintf(stderr, "failed to create virtual touch device\n"); return 2; }
            do_tap(atof(argv[2]), atof(argv[3]), argc >= 5 ? atoi(argv[4]) : 60);
            usleep(300 * 1000);
            if (gTouchDev) CFRelease((CFTypeRef)gTouchDev);
            return 0;
        }
        if (strcmp(cmd, "swipe") == 0 && argc >= 6) {
            ensure_touch(1200);
            if (!gTouchDev) { fprintf(stderr, "failed to create virtual touch device\n"); return 2; }
            do_swipe(atof(argv[2]), atof(argv[3]), atof(argv[4]), atof(argv[5]),
                     argc >= 7 ? atoi(argv[6]) : 300, argc >= 8 ? atoi(argv[7]) : 16);
            usleep(350 * 1000);
            if (gTouchDev) CFRelease((CFTypeRef)gTouchDev);
            return 0;
        }
        if (strcmp(cmd, "key") == 0 && argc >= 3) {
            ensure_consumer(1200);
            if (!gConsumerDev) { fprintf(stderr, "failed to create virtual consumer device\n"); return 2; }
            do_consumer(named_consumer_usage(argv[2]), argc >= 4 ? atoi(argv[3]) : 80);
            usleep(350 * 1000);
            if (gConsumerDev) CFRelease((CFTypeRef)gConsumerDev);
            return 0;
        }
        if (strcmp(cmd, "combo") == 0 && argc >= 4) {
            ensure_kbd(1200);
            if (!gKbdDev) { fprintf(stderr, "failed to create virtual keyboard device\n"); return 2; }
            send_kbd((uint8_t)strtoul(argv[2], NULL, 0), named_hid_key(argv[3]), 50);
            usleep(300 * 1000);
            if (gKbdDev) CFRelease((CFTypeRef)gKbdDev);
            return 0;
        }
        if (strcmp(cmd, "type") == 0 && argc >= 3) {
            ensure_kbd(1200);
            if (!gKbdDev) { fprintf(stderr, "failed to create virtual keyboard device\n"); return 2; }
            for (const char *p = argv[2]; *p; p++) {
                uint8_t m = 0, k = 0;
                if (ascii_to_hid(*p, &m, &k)) send_kbd(m, k, 20);
            }
            usleep(300 * 1000);
            if (gKbdDev) CFRelease((CFTypeRef)gKbdDev);
            return 0;
        }
        if (strcmp(cmd, "serve") == 0) {
            return run_serve(argc >= 3 ? atoi(argv[2]) : 2729);
        }
        fprintf(stderr, "usage: opd_ctrl shot|tap|swipe|key|combo|type|serve\n");
        return 64;
    }
}
