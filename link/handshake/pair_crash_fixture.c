/* Test-only: stop a disposable SHH process at its next directory sync. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>

static _Thread_local int armed;
static _Thread_local unsigned seen;

static void checkpoint(const char *event, const char *path) {
    const char *expected_event = getenv("SHH_TEST_EVENT");
    const char *expected_leaf = getenv("SHH_TEST_LEAF");
    const char *target = getenv("SHH_TEST_COUNT");
    const char *leaf = strrchr(path, '/');
    leaf = leaf ? leaf + 1 : path;
    if (expected_event && expected_leaf && target &&
        !strcmp(expected_event, event) && !strcmp(expected_leaf, leaf) &&
        ++seen == strtoul(target, NULL, 10)) armed = 1;
}

int renameat(int src_fd, const char *src, int dst_fd, const char *dst) {
    int (*next)(int, const char *, int, const char *) = dlsym(RTLD_NEXT, "renameat");
    int result = next(src_fd, src, dst_fd, dst);
    if (result == 0) checkpoint("rename", dst);
    return result;
}

int linkat(int src_fd, const char *src, int dst_fd, const char *dst, int flags) {
    int (*next)(int, const char *, int, const char *, int) = dlsym(RTLD_NEXT, "linkat");
    int result = next(src_fd, src, dst_fd, dst, flags);
    if (result == 0) checkpoint("link", dst);
    return result;
}

int unlinkat(int fd, const char *path, int flags) {
    int (*next)(int, const char *, int) = dlsym(RTLD_NEXT, "unlinkat");
    int result = next(fd, path, flags);
    if (result == 0) checkpoint("unlink", path);
    return result;
}

int fsync(int fd) {
    int (*next)(int) = dlsym(RTLD_NEXT, "fsync");
    if (!armed) return next(fd);
    armed = 0;
    if (getenv("SHH_TEST_SYNC_ERROR")) {
        errno = EIO;
        return -1;
    }
    int result = next(fd);
    if (result == 0) raise(SIGSTOP);
    return result;
}
