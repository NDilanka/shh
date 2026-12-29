#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

_Static_assert(ATOMIC_INT_LOCK_FREE == 2, "forward counters must be lock-free");

int shh_forward_add(unsigned pool, int delta) {
    static atomic_int counters[36];
    if (pool >= sizeof(counters) / sizeof(counters[0])) return INT_MAX;
    return atomic_fetch_add_explicit(&counters[pool], delta, memory_order_relaxed);
}

uint64_t shh_forward_now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec * 1000000000 + (uint64_t)t.tv_nsec;
}

static bool private_directory(const char *path) {
    char parent[sizeof(((struct sockaddr_un *)0)->sun_path)];
    memcpy(parent, path, strlen(path) + 1);
    char *slash = strrchr(parent, '/');
    if (!slash || slash == parent) return false;
    *slash = 0;
    struct stat s;
    return !lstat(parent, &s) && S_ISDIR(s.st_mode) && s.st_uid == geteuid()
        && !(s.st_mode & 0077);
}

int shh_forward_accept(int fd) {
    return accept4(fd, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
}

void shh_forward_abort(int fd) {
    struct linger reset = {.l_onoff = 1, .l_linger = 0};
    setsockopt(fd, SOL_SOCKET, SO_LINGER, &reset, sizeof(reset));
}

bool shh_forward_connected(int fd) {
    int error;
    socklen_t len = sizeof(error);
    return getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) == 0 && !error;
}

bool shh_forward_unlink(const char *path, size_t size, uint64_t inode) {
    struct stat s;
    if (!size || path[size - 1]) return false;
    if (lstat(path, &s)) return errno == ENOENT;
    if (!S_ISSOCK(s.st_mode) || s.st_ino != inode || s.st_uid != geteuid()) return false;
    return !unlink(path) || errno == ENOENT;
}

int shh_forward_socket(uint16_t port, const char *path, size_t size,
                       bool listener, uint16_t *bound, uint64_t *inode) {
    struct sockaddr_un local = {.sun_family = AF_UNIX};
    struct sockaddr_in tcp = {.sin_family = AF_INET, .sin_port = htons(port),
                              .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    if (size && (size > sizeof(local.sun_path) || path[size - 1] || !private_directory(path))) return -1;
    if (size) memcpy(local.sun_path, path, size);
    struct sockaddr *addr = size ? (struct sockaddr *)&local : (struct sockaddr *)&tcp;
    socklen_t len = size ? sizeof(local) : sizeof(tcp);
    int fd = socket(addr->sa_family, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return -1;
    if (!listener) {
        if (connect(fd, addr, len) == 0 || errno == EINPROGRESS) return fd;
        goto failed;
    }
    if (bind(fd, addr, len)) goto failed;
    if (size) {
        struct stat s;
        if (lstat(path, &s) || !S_ISSOCK(s.st_mode) || s.st_uid != geteuid()) goto failed;
        *inode = s.st_ino;
        if (chmod(path, 0600)) goto failed;
    } else {
        if (getsockname(fd, addr, &len)) goto failed;
        *bound = ntohs(tcp.sin_port);
    }
    if (listen(fd, 512) == 0) return fd;
failed:
    if (*inode) shh_forward_unlink(path, size, *inode);
    close(fd);
    return -1;
}
