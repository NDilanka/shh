#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <unistd.h>

enum { OUTPUT_SLOTS = 4 };

struct shh_output_block {
    size_t size;
    bool error;
    uint8_t bytes[32768];
};

struct shh_output {
    pthread_t thread;
    int start;
    int done;
    int sinks[2];
    bool regular[2];
    atomic_size_t submitted;
    atomic_size_t written;
    atomic_bool notified;
    atomic_bool failed;
    atomic_bool stop;
    struct shh_output_block blocks[OUTPUT_SLOTS];
};

int shh_forward_output_pipe(int fd) {
    struct stat expected, actual;
    int flags = fcntl(fd, F_GETFL);
    if (fd < 0 || flags < 0 || (flags & (O_DIRECT | O_ASYNC)) ||
        (flags & O_ACCMODE) == O_RDONLY || fstat(fd, &expected) != 0 || !S_ISFIFO(expected.st_mode)) return -1;
    char path[40];
    int n = snprintf(path, sizeof(path), "/proc/self/fd/%d", fd);
    if (n < 0 || (size_t)n >= sizeof(path)) return -1;
    // dup would share O_NONBLOCK with the caller. Reopen only a verified
    // pipe; files need their original offsets and terminals their own flags.
    int opened = open(path, O_WRONLY | O_NONBLOCK | O_CLOEXEC | O_NOCTTY);
    if (opened < 0) return -1;
    if (fstat(opened, &actual) != 0 || !S_ISFIFO(actual.st_mode) ||
        actual.st_dev != expected.st_dev || actual.st_ino != expected.st_ino || opened < 3) {
        close(opened);
        return -1;
    }
    return opened;
}

static int signal_event(int fd, eventfd_t count) {
    int rc;
    do { rc = eventfd_write(fd, count); } while (rc < 0 && errno == EINTR);
    return rc;
}

static int read_event(int fd, eventfd_t *n) {
    int rc;
    do { rc = eventfd_read(fd, n); } while (rc < 0 && errno == EINTR);
    return rc;
}

static int new_event(int flags) {
    int fd = eventfd(0, flags | EFD_CLOEXEC);
    if (fd < 0 || fd >= 3) return fd;
    int moved = fcntl(fd, F_DUPFD_CLOEXEC, 3);
    close(fd);
    return moved;
}

static bool write_output(int fd, struct iovec *blocks, int count) {
    while (count) {
        ssize_t n = writev(fd, blocks, count);
        if (n > 0) {
            while (count && (size_t)n >= blocks->iov_len) {
                n -= (ssize_t)blocks->iov_len;
                ++blocks;
                --count;
            }
            if (count) {
                blocks->iov_base = (uint8_t *)blocks->iov_base + n;
                blocks->iov_len -= (size_t)n;
            }
        } else if (n < 0 && errno == EINTR) {
            continue;
        } else if (n < 0 && errno == EAGAIN) {
            struct pollfd ready = {.fd = fd, .events = POLLOUT};
            int rc = poll(&ready, 1, -1);
            if (rc < 0 && errno == EINTR) continue;
            if (rc <= 0 || !(ready.revents & POLLOUT)) return false;
        } else {
            return false;
        }
    }
    return true;
}

static void *output_worker(void *arg) {
    struct shh_output *out = arg;
    size_t next = 0;
    for (;;) {
        size_t end = atomic_load_explicit(&out->submitted, memory_order_acquire);
        if (next == end) {
            if (atomic_load_explicit(&out->stop, memory_order_acquire)) break;
            eventfd_t count;
            if (read_event(out->start, &count) < 0) break;
            // Acquire submissions that observed the earlier notification
            // after we took it; they need not have rung the doorbell again.
            atomic_exchange_explicit(&out->notified, false, memory_order_acq_rel);
            continue;
        }
        size_t first = next;
        bool ok = true;
        do {
            bool error = out->blocks[next % OUTPUT_SLOTS].error;
            struct iovec blocks[OUTPUT_SLOTS];
            int count = 0;
            do {
                struct shh_output_block *block = &out->blocks[next++ % OUTPUT_SLOTS];
                blocks[count++] = (struct iovec){.iov_base = block->bytes, .iov_len = block->size};
            } while (out->regular[error] && next != end && out->blocks[next % OUTPUT_SLOTS].error == error);
            ok = write_output(out->sinks[error], blocks, count);
        } while (ok && next != end);
        atomic_store_explicit(&out->written, next, memory_order_release);
        if (!ok) atomic_store_explicit(&out->failed, true, memory_order_release);
        if (signal_event(out->done, next - first) < 0 || !ok) break;
    }
    return NULL;
}

static void destroy_output(struct shh_output *out) {
    if (out->start >= 0) close(out->start);
    if (out->done >= 0) close(out->done);
    for (size_t i = 0; i < 2; ++i) {
        if (out->sinks[i] >= 0) close(out->sinks[i]);
    }
    free(out);
}

uint64_t shh_forward_output_open(int output, int error) {
    struct shh_output *out = calloc(1, sizeof(*out));
    if (!out) return 0;
    // Keep the caller's file description, including its offset and flags.
    // A competing pipe writer can consume readiness before any write size.
    out->sinks[0] = fcntl(output, F_DUPFD_CLOEXEC, 3);
    out->sinks[1] = fcntl(error, F_DUPFD_CLOEXEC, 3);
    for (size_t i = 0; i < 2; ++i) {
        struct stat st;
        out->regular[i] = out->sinks[i] >= 0 && fstat(out->sinks[i], &st) == 0 && S_ISREG(st.st_mode);
    }
    out->start = new_event(0);
    out->done = new_event(EFD_NONBLOCK);
    atomic_init(&out->submitted, 0);
    atomic_init(&out->written, 0);
    atomic_init(&out->notified, false);
    atomic_init(&out->failed, false);
    atomic_init(&out->stop, false);
    if (out->start < 0 || out->done < 0 ||
        pthread_create(&out->thread, NULL, output_worker, out) != 0) {
        destroy_output(out);
        return 0;
    }
    return (uintptr_t)out;
}

int shh_forward_output_ready_fd(uint64_t handle) {
    return ((struct shh_output *)(uintptr_t)handle)->done;
}

bool shh_forward_output_submit(uint64_t handle, bool error, const uint8_t *bytes, size_t size) {
    struct shh_output *out = (struct shh_output *)(uintptr_t)handle;
    size_t next = atomic_load_explicit(&out->submitted, memory_order_relaxed);
    struct shh_output_block *block = &out->blocks[next % OUTPUT_SLOTS];
    if (!size || size > sizeof(block->bytes) ||
        next - atomic_load_explicit(&out->written, memory_order_acquire) >= OUTPUT_SLOTS) return false;
    memcpy(block->bytes, bytes, size);
    block->size = size;
    block->error = error;
    atomic_store_explicit(&out->submitted, next + 1, memory_order_release);
    return atomic_exchange_explicit(&out->notified, true, memory_order_acq_rel) ||
        signal_event(out->start, 1) == 0;
}

int shh_forward_output_take(uint64_t handle) {
    struct shh_output *out = (struct shh_output *)(uintptr_t)handle;
    eventfd_t count;
    if (read_event(out->done, &count) < 0) return errno == EAGAIN ? 0 : -1;
    if (atomic_load_explicit(&out->failed, memory_order_acquire)) return -1;
    return (int)count;
}

void shh_forward_output_close(uint64_t handle, bool busy) {
    struct shh_output *out = (struct shh_output *)(uintptr_t)handle;
    if (busy) {
        // The worker holds no lock at its blocking cancellation points.
        pthread_cancel(out->thread);
    } else {
        atomic_store_explicit(&out->stop, true, memory_order_release);
        signal_event(out->start, 1);
    }
    pthread_join(out->thread, NULL);
    destroy_output(out);
}
