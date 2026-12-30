// Linux/RK3588 V4L2 常驻分时服务：常驻fd + STREAMON/DQBUF/STREAMOFF + 每轮requeue。
// 与 Windows ds_timeshare_server.exe 及 Python v4l2_timeshare_server.py 同协议：
//   "F <idx>\n" : STREAMON idx, 等首帧, STREAMOFF 让出USB等时带宽,
//                 输出 "OK <len>\n" + <len字节MJPG>
//   "Q\n"       : 退出
// 所有诊断日志走 stderr，stdout 仅供帧协议。
// 相比"按轮open/close"，常驻fd省去每轮设备打开开销(实测770ms->275ms/路)。
// 关键坑：STREAMOFF 会清空驱动缓冲队列，重新 STREAMON 前必须 requeue 全部buffer，
// 否则第2轮 DQBUF 永久阻塞。
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/select.h>
#include <linux/videodev2.h>
#include <time.h>

#define MAX_BYTES (2 * 1024 * 1024)
#define MAX_IDX 256
#define BUF_COUNT 4
#define SELECT_TIMEOUT_SEC 2
/* 跳过起流后前N帧再取数据：让传感器自动曝光先收敛。
 * 实测：SKIP=1缺段4%，SKIP=2缺段1%(p50=421ms最优)，SKIP=3缺段3%且更慢——定格2 */
#define SKIP_FRAMES 2

typedef struct { void* start; size_t len; } Buf;
typedef struct { int fd; Buf bufs[BUF_COUNT]; int nbuf; int streaming; } Cam;

static Cam g_cams[MAX_IDX];
static int g_width = 1920, g_height = 1080;
static int g_maxIdx = 0;

static long long nowMs(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int camOpen(Cam* c, int idx) {
    char path[64];
    snprintf(path, sizeof(path), "/dev/video%d", idx);
    c->fd = open(path, O_RDWR);
    if (c->fd < 0) {
        fprintf(stderr, "  open %s failed: %s\n", path, strerror(errno));
        return -1;
    }
    struct v4l2_format fmt;
    memset(&fmt, 0, sizeof(fmt));
    fmt.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    fmt.fmt.pix.width = g_width;
    fmt.fmt.pix.height = g_height;
    fmt.fmt.pix.pixelformat = v4l2_fourcc('M', 'J', 'P', 'G');
    fmt.fmt.pix.field = V4L2_FIELD_ANY;
    if (ioctl(c->fd, VIDIOC_S_FMT, &fmt) < 0) {
        fprintf(stderr, "  S_FMT %d failed: %s\n", idx, strerror(errno));
        return -1;
    }
    struct v4l2_requestbuffers req;
    memset(&req, 0, sizeof(req));
    req.count = BUF_COUNT;
    req.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    req.memory = V4L2_MEMORY_MMAP;
    if (ioctl(c->fd, VIDIOC_REQBUFS, &req) < 0) {
        fprintf(stderr, "  REQBUFS %d failed: %s\n", idx, strerror(errno));
        return -1;
    }
    c->nbuf = req.count;
    for (int i = 0; i < req.count; ++i) {
        struct v4l2_buffer b;
        memset(&b, 0, sizeof(b));
        b.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        b.memory = V4L2_MEMORY_MMAP;
        b.index = i;
        if (ioctl(c->fd, VIDIOC_QUERYBUF, &b) < 0) {
            fprintf(stderr, "  QUERYBUF %d failed: %s\n", idx, strerror(errno));
            return -1;
        }
        c->bufs[i].len = b.length;
        c->bufs[i].start = mmap(NULL, b.length, PROT_READ | PROT_WRITE,
                                MAP_SHARED, c->fd, b.m.offset);
        if (c->bufs[i].start == MAP_FAILED) {
            fprintf(stderr, "  mmap %d failed: %s\n", idx, strerror(errno));
            return -1;
        }
    }
    c->streaming = 0;
    return 0;
}

// @brief STREAMOFF会清空驱动缓冲队列，重新STREAMON前须requeue全部buffer
static void requeueAll(Cam* c) {
    for (int i = 0; i < c->nbuf; ++i) {
        struct v4l2_buffer q;
        memset(&q, 0, sizeof(q));
        q.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        q.memory = V4L2_MEMORY_MMAP;
        q.index = i;
        ioctl(c->fd, VIDIOC_QBUF, &q);
    }
}

// @brief 分时抓一帧：requeue->STREAMON->等首帧->STREAMOFF让出带宽
static int camGrab(Cam* c, void* out, int* outlen) {
    requeueAll(c);
    enum v4l2_buf_type t = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    long long started = nowMs();
    if (ioctl(c->fd, VIDIOC_STREAMON, &t) < 0) {
        fprintf(stderr, "  STREAMON failed: %s\n", strerror(errno));
        return -1;
    }
    c->streaming = 1;
    /* 跳过起流后的前SKIP_FRAMES帧再取数据：刚起流时传感器自动曝光尚未收敛，
     * 首帧色带边缘低对比度段易丢失(实测并行场景约3~4%帧缺首段判missing)。
     * 前SKIP_FRAMES-1帧DQBUF后立即QBUF归还，最后一帧留数据(其buffer由
     * 下一轮requeueAll全量归还，无需单独QBUF)。 */
    int flen = 0;
    int r = 0;
    for (int skip = 0; skip < SKIP_FRAMES; ++skip) {
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(c->fd, &fds);
        struct timeval tv = {SELECT_TIMEOUT_SEC, 0};
        r = select(c->fd + 1, &fds, NULL, NULL, &tv);
        if (r <= 0)
            break;
        struct v4l2_buffer b;
        memset(&b, 0, sizeof(b));
        b.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        b.memory = V4L2_MEMORY_MMAP;
        if (ioctl(c->fd, VIDIOC_DQBUF, &b) < 0)
            break;
        if (skip == SKIP_FRAMES - 1) {
            /* 最后一帧：取数据给调用方 */
            flen = (int)b.bytesused;
            if (flen > 0 && flen <= MAX_BYTES)
                memcpy(out, c->bufs[b.index].start, flen);
        } else {
            /* 中间帧：立即归还队列 */
            ioctl(c->fd, VIDIOC_QBUF, &b);
        }
    }
    if (ioctl(c->fd, VIDIOC_STREAMOFF, &t) < 0)
        fprintf(stderr, "  STREAMOFF failed: %s\n", strerror(errno));
    c->streaming = 0;
    fprintf(stderr, "  F%d total=%lldms flen=%d\n", c->fd, nowMs() - started, flen);
    if (r > 0 && flen > 0) { *outlen = flen; return 0; }
    return -1;
}

static void camClose(Cam* c) {
    if (c->streaming) {
        enum v4l2_buf_type t = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        ioctl(c->fd, VIDIOC_STREAMOFF, &t);
    }
    for (int i = 0; i < c->nbuf; ++i)
        if (c->bufs[i].start) munmap(c->bufs[i].start, c->bufs[i].len);
    if (c->fd >= 0) close(c->fd);
}

// @brief 解析逗号分隔索引串，返回合法索引个数
static int parseIndexes(const char* arg, int* out, int cap) {
    int n = 0;
    const char* p = arg;
    while (*p && n < cap) {
        char* end = NULL;
        long v = strtol(p, &end, 10);
        if (end != p && v >= 1 && v < MAX_IDX) out[n++] = (int)v;
        p = (*end == ',') ? end + 1 : end;
        if (end == p) break;
    }
    return n;
}

int main(int argc, char** argv) {
    setvbuf(stdout, NULL, _IONBF, 0);
    const char* idxArg = argc >= 2 ? argv[1] : "1,2";
    if (argc >= 4) { g_width = atoi(argv[2]); g_height = atoi(argv[3]); }
    int idxList[MAX_IDX];
    int n = parseIndexes(idxArg, idxList, MAX_IDX);
    long long t0 = nowMs();
    for (int k = 0; k < n; ++k) {
        int i = idxList[k];
        if (i > g_maxIdx) g_maxIdx = i;
        if (!g_cams[i].fd && camOpen(&g_cams[i], i) != 0) {
            /* 单路设备掉线/未接入时跳过它，不拖垮同域其它相机；
             * 取帧循环见到未打开的索引会返回 ERR bad_idx，上层按该路掉线降级 */
            fprintf(stderr, "BUILD_SKIP %d\n", i);
            continue;
        }
    }
    fprintf(stderr, "READY n=%d max=%d %dx%d build=%lldms\n",
            n, g_maxIdx, g_width, g_height, nowMs() - t0);

    static unsigned char outBuf[MAX_BYTES];
    char line[64];
    while (fgets(line, sizeof(line), stdin)) {
        if (line[0] == 'Q') break;
        if (line[0] != 'F') continue;
        int idx = atoi(line + 1);
        if (idx < 1 || idx > g_maxIdx || !g_cams[idx].fd) {
            printf("ERR bad_idx\n");
            continue;
        }
        int flen = 0;
        if (camGrab(&g_cams[idx], outBuf, &flen) != 0) {
            printf("ERR no_frame idx=%d\n", idx);
            continue;
        }
        printf("OK %d\n", flen);
        fwrite(outBuf, 1, flen, stdout);
    }
    for (int i = 1; i <= g_maxIdx; ++i)
        if (g_cams[i].fd) camClose(&g_cams[i]);
    return 0;
}
