#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

int shh_forward_store(const char *path, size_t size) {
    if (!size || path[size - 1]) return -1;
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW);
    if (fd < 0) return -1;
    struct stat s;
    if (fstat(fd, &s) || s.st_uid != geteuid() || (s.st_mode & 0777) != 0700) {
        close(fd);
        return -1;
    }
    return fd;
}

int shh_forward_record(int dir, const char *name, size_t size, bool create) {
    if (!size || name[size - 1] || strchr(name, '/')) return -1;
    int flags = O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK;
    if (create) flags |= O_CREAT | O_EXCL | O_WRONLY;
    else flags |= O_RDONLY;
    int fd = openat(dir, name, flags, 0600);
    if (fd < 0) return !create && errno == ENOENT ? -2 : -1;
    struct stat s;
    if (fstat(fd, &s) || !S_ISREG(s.st_mode) || s.st_nlink != 1
        || s.st_uid != geteuid() || (s.st_mode & 0777) != 0600) {
        close(fd);
        return -1;
    }
    return fd;
}
