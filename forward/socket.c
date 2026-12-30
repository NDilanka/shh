#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

_Static_assert(ATOMIC_INT_LOCK_FREE == 2, "forward counters must be lock-free");

int shh_forward_add(unsigned pool, int delta) {
    static atomic_int counters[3];
    return atomic_fetch_add_explicit(&counters[pool], delta, memory_order_relaxed);
}

static bool path_component(const char *name) {
    return *name && strcmp(name, ".") && strcmp(name, "..");
}

static int private_parent(const char *path, size_t size) {
    char copy[sizeof(((struct sockaddr_un *)0)->sun_path)];
    if (!size || size > sizeof(copy) || path[0] != '/' || strnlen(path, size) != size - 1) return -1;
    memcpy(copy, path, size);
    char *leaf = strrchr(copy, '/');
    if (leaf == copy || !path_component(leaf + 1)) return -1;
    *leaf = 0;
    int parent = open("/", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (parent < 0) return -1;
    for (char *name = copy + 1; ; ) {
        char *slash = strchr(name, '/');
        if (slash) *slash = 0;
        if (!path_component(name)) break;
        int next = openat(parent, name, O_PATH | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        if (next < 0) break;
        close(parent);
        parent = next;
        struct stat st;
        if (fstat(parent, &st) || (st.st_uid != 0 && st.st_uid != geteuid()) ||
            ((st.st_mode & 0022) && !(st.st_mode & S_ISVTX))) break;
        if (!slash) {
            if (st.st_uid == geteuid() && !(st.st_mode & 0077)) return parent;
            break;
        }
        name = slash + 1;
    }
    close(parent);
    return -1;
}

static bool owned_socket(int parent, const char *leaf, struct stat *st) {
    return !fstatat(parent, leaf, st, AT_SYMLINK_NOFOLLOW) &&
        S_ISSOCK(st->st_mode) && st->st_uid == geteuid();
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

bool shh_forward_unlink(const char *path, size_t size, uint64_t inode, int directory) {
    struct stat s;
    if (!size || strnlen(path, size) != size - 1 || directory < 0) return false;
    const char *leaf = strrchr(path, '/');
    if (!leaf || !path_component(++leaf)) return false;
    if (fstatat(directory, leaf, &s, AT_SYMLINK_NOFOLLOW)) return errno == ENOENT;
    if (s.st_ino != inode) return true;
    if (!S_ISSOCK(s.st_mode) || s.st_uid != geteuid()) return false;
    return !unlinkat(directory, leaf, 0) || errno == ENOENT;
}

int shh_forward_socket(uint16_t port, const char *path, size_t size,
                       bool listener, uint16_t *bound, uint64_t *inode, int *directory) {
    struct sockaddr_un local = {.sun_family = AF_UNIX};
    struct sockaddr_in tcp = {.sin_family = AF_INET, .sin_port = htons(port),
                              .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    int parent = -1;
    int fd = -1;
    const char *leaf = NULL;
    if (size) {
        parent = private_parent(path, size);
        if (parent < 0) return -1;
        leaf = strrchr(path, '/') + 1;
        struct stat s;
        if (!listener && !owned_socket(parent, leaf, &s)) goto failed;
        // Keep the checked directory as the kernel's path anchor, not the original spelling.
        int n = snprintf(local.sun_path, sizeof(local.sun_path), "/proc/self/fd/%d/%s", parent, leaf);
        if (n < 0 || (size_t)n >= sizeof(local.sun_path)) goto failed;
    }
    struct sockaddr *addr = size ? (struct sockaddr *)&local : (struct sockaddr *)&tcp;
    socklen_t len = size ? sizeof(local) : sizeof(tcp);
    fd = socket(addr->sa_family, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) goto failed;
    if (!listener) {
        if (connect(fd, addr, len) == 0 || errno == EINPROGRESS) {
            if (parent >= 0) close(parent);
            return fd;
        }
        goto failed;
    }
    if (bind(fd, addr, len)) goto failed;
    if (size) {
        struct stat s;
        if (!owned_socket(parent, leaf, &s)) goto failed;
        *inode = s.st_ino;
        if (fchmodat(parent, leaf, 0600, AT_SYMLINK_NOFOLLOW)) goto failed;
    } else {
        if (getsockname(fd, addr, &len)) goto failed;
        *bound = ntohs(tcp.sin_port);
    }
    if (listen(fd, 512) == 0) {
        *directory = parent;
        return fd;
    }
failed:
    if (*inode) shh_forward_unlink(path, size, *inode, parent);
    if (fd >= 0) close(fd);
    if (parent >= 0) close(parent);
    return -1;
}
