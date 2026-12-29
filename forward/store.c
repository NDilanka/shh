#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <openssl/evp.h>
#include <stdbool.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

bool shh_forward_digest(const unsigned char *data, size_t size, unsigned char *out, size_t capacity) {
    size_t written = 0;
    return capacity == 32 && EVP_Q_digest(NULL, "SHA256", NULL, data, size, out, &written)
        && written == capacity;
}

int shh_forward_count(int dir, int limit) {
    int copy = openat(dir, ".", O_DIRECTORY | O_RDONLY | O_CLOEXEC);
    if (copy < 0) return -1;
    DIR *d = fdopendir(copy);
    if (!d) { close(copy); return -1; }
    int count = 0;
    while (count < limit) {
        errno = 0;
        struct dirent *entry = readdir(d);
        if (!entry) {
            if (errno) count = -1;
            break;
        }
        if (strcmp(entry->d_name, ".") && strcmp(entry->d_name, "..")) count++;
    }
    closedir(d);
    return count;
}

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
