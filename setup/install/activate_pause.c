/* Test-only: pause a disposable installer at durable lifecycle boundaries. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int renameat(int src_fd, const char *src, int dst_fd, const char *dst) {
    int (*next)(int, const char *, int, const char *) = dlsym(RTLD_NEXT, "renameat");
    const char *mode = getenv("SHH_TEST_ACTIVATION");
    int match = mode && !strncmp(src, ".current-", 9) && !strcmp(dst, "current");
    if (mode && !strcmp(mode, "before-init") && !strcmp(dst, ".shh-install")) raise(SIGSTOP);
    if (match && !strcmp(mode, "before")) raise(SIGSTOP);
    int result = next(src_fd, src, dst_fd, dst);
    if (match && result == 0 && !strcmp(mode, "after")) raise(SIGSTOP);
    if (result == 0 && mode && !strcmp(mode, "after-init") && !strcmp(dst, ".shh-install"))
        raise(SIGSTOP);
    if (result == 0 && mode && !strcmp(mode, "after-generation") &&
        !strncmp(src, ".stage-", 7) && strlen(dst) == 64)
        raise(SIGSTOP);
    return result;
}

int fsync(int fd) {
    int (*next)(int) = dlsym(RTLD_NEXT, "fsync");
    int result = next(fd);
    const char *mode = getenv("SHH_TEST_ACTIVATION");
    if (result == 0 && mode && !strcmp(mode, "after-first-program")) {
        char proc[64], path[4096];
        snprintf(proc, sizeof(proc), "/proc/self/fd/%d", fd);
        ssize_t len = readlink(proc, path, sizeof(path) - 1);
        if (len >= 4) {
            path[len] = '\0';
            if (!strcmp(path + len - 4, "/shh") && strstr(path, "/versions/.stage-"))
                raise(SIGSTOP);
        }
    }
    return result;
}

int unlinkat(int fd, const char *name, int flags) {
    int (*next)(int, const char *, int) = dlsym(RTLD_NEXT, "unlinkat");
    int result = next(fd, name, flags);
    const char *mode = getenv("SHH_TEST_ACTIVATION");
    if (result == 0 && mode && !strcmp(mode, "after-remove-file") && !strcmp(name, "SHA256SUMS"))
        raise(SIGSTOP);
    return result;
}
