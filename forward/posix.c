#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

int shh_forward_config(const char *home, size_t size) {
    if (!size || home[size - 1]) return -1;
    int root = open(home, O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW);
    if (root < 0) return -1;
    int dir = openat(root, ".ssh", O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW);
    close(root);
    if (dir < 0) return -1;
    int fd = openat(dir, "config", O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    close(dir);
    if (fd < 0) return -1;
    struct stat s;
    if (fstat(fd, &s) || !S_ISREG(s.st_mode) || s.st_nlink != 1 || s.st_uid != geteuid()) {
        close(fd);
        return -1;
    }
    return fd;
}

// Expose the parent pipe descriptors together for poll(2). IoChild hides them.
int shh_forward_spawn(const char *args, size_t size, int *input, int *output, int *error) {
    if (!size || args[size - 1]) return -EINVAL;
    char **argv = calloc(size + 1, sizeof(*argv));
    if (!argv) return -ENOMEM;
    for (size_t i = 0, n = 0; i < size; i += strlen(args + i) + 1)
        argv[n++] = (char *)args + i;

    int pipes[3][2] = {{-1, -1}, {-1, -1}, {-1, -1}};
    int pid = -1;
    posix_spawnattr_t attr;
    posix_spawn_file_actions_t actions;
    int rc = posix_spawnattr_init(&attr);
    if (rc) goto done;
    rc = posix_spawn_file_actions_init(&actions);
    if (rc) goto destroy_attr;

    sigset_t empty, reset;
    sigemptyset(&empty);
    sigemptyset(&reset);
    sigaddset(&reset, SIGPIPE);
    if ((rc = posix_spawnattr_setsigmask(&attr, &empty)) ||
        (rc = posix_spawnattr_setsigdefault(&attr, &reset)) ||
        (rc = posix_spawnattr_setpgroup(&attr, 0)) ||
        (rc = posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGDEF |
              POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETPGROUP))) goto cleanup;

    for (int i = 0; i < 3; i++) {
        if (pipe2(pipes[i], O_CLOEXEC) < 0) { rc = errno; goto cleanup; }
        if (pipes[i][0] < 3 || pipes[i][1] < 3) { rc = EBADF; goto cleanup; }
        if (fcntl(pipes[i][!i], F_SETFL, O_NONBLOCK) < 0) { rc = errno; goto cleanup; }
        if ((rc = posix_spawn_file_actions_adddup2(&actions, pipes[i][!!i], i))) goto cleanup;
    }
    if ((rc = posix_spawn_file_actions_addclosefrom_np(&actions, 3))) goto cleanup;
    // Never pass daemon credentials or SSH_AUTH_SOCK into a job.
    static const char *const keys[] = {"PATH=", "HOME=", "USER=", "LOGNAME=", "SHELL=", "LANG=", "LC_ALL="};
    char *env[sizeof(keys) / sizeof(*keys) + 1] = {0};
    size_t nenv = 0;
    for (size_t i = 0; i < sizeof(keys) / sizeof(*keys); ++i) {
        for (char **e = environ; *e; ++e) {
            if (!strncmp(*e, keys[i], strlen(keys[i]))) {
                env[nenv++] = *e;
                break;
            }
        }
    }
    rc = posix_spawnp(&pid, argv[0], &actions, &attr, argv, env);
    if (!rc) {
        *input = pipes[0][1];
        *output = pipes[1][0];
        *error = pipes[2][0];
        pipes[0][1] = pipes[1][0] = pipes[2][0] = -1;
    }
cleanup:
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < 2; j++)
            if (pipes[i][j] >= 0) close(pipes[i][j]);
    posix_spawn_file_actions_destroy(&actions);
destroy_attr:
    posix_spawnattr_destroy(&attr);
done:
    free(argv);
    return rc ? -rc : pid;
}
