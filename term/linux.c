#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pwd.h>
#include <signal.h>
#include <spawn.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/pidfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

int32_t shh_term_adopt(void) {
    return prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0);
}

static int child_pipe[2] = {-1, -1};

static void on_child_exit(int sig) {
    (void)sig;
    int saved = errno;
    const uint8_t pulse = 1;
    ssize_t ignored = write(child_pipe[1], &pulse, 1);
    (void)ignored;
    errno = saved;
}

// Only the dedicated subreaper owns this process-wide handler. Install it
// before spawning the PTY; no signal may be lost between waitpid and poll.
int32_t shh_term_watch_children(void) {
    if (pipe2(child_pipe, O_NONBLOCK | O_CLOEXEC)) return -1;
    struct sigaction action = {.sa_handler = on_child_exit, .sa_flags = SA_NOCLDSTOP};
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGCHLD, &action, NULL) < 0) {
        close(child_pipe[0]);
        close(child_pipe[1]);
        return -1;
    }
    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGCHLD);
    return pthread_sigmask(SIG_UNBLOCK, &signals, NULL) == 0 ? child_pipe[0] : -1;
}

// Only the dedicated worker calls this, after the PTY package has reaped
// its own child. Include Linux clone children using non-SIGCHLD termination.
int32_t shh_term_reap(void) {
    int status;
    pid_t pid;
    do { pid = waitpid(-1, &status, WNOHANG | __WALL); } while (pid < 0 && errno == EINTR);
    if (pid > 0) return 2;
    if (pid == 0) return 1;
    return errno == ECHILD ? 0 : -1;
}

int32_t shh_term_stop_child(int32_t pid) {
    int fd = pidfd_open(pid, 0);
    if (fd < 0) return -1;
    siginfo_t info = {0};
    // Never signal a bare PID from a /proc snapshot. Verify the pinned
    // process is still a child of this worker before sending the signal.
    int rc = waitid(P_PIDFD, fd, &info, WNOHANG | WEXITED | WNOWAIT | __WALL);
    if (rc == 0 && !info.si_pid) rc = pidfd_send_signal(fd, SIGKILL, NULL, 0);
    close(fd);
    return rc;
}

int32_t shh_term_account(uint8_t *buf, uint64_t len, int32_t field) {
    char tmp[16384];
    struct passwd entry, *user = NULL;
    if (getpwuid_r(geteuid(), &entry, tmp, sizeof tmp, &user) || !user) return -1;
    const char *s = field == 0 ? user->pw_name : field == 1 ? user->pw_dir : user->pw_shell;
    size_t n = strlen(s);
    if (n > len) return -1;
    memcpy(buf, s, n);
    return (int32_t)n;
}

static int same_user(int fd) {
    struct ucred who;
    socklen_t len = sizeof who;
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &who, &len) == 0 &&
        len == sizeof who && who.uid == geteuid()) return fd;
    close(fd);
    return -1;
}

// Blood 0.0.26's IoChild doesn't expose pipe readiness. Keep spawn,
// close-on-exec setup and the private duplex socket together here.
int32_t shh_term_spawn_channel(const uint8_t *packed, uint64_t len, uint64_t argc,
                               int32_t *channel, uint64_t n) {
    if (n != 1 || !argc || argc > len || argc >= SIZE_MAX / sizeof(char *)) return -1;
    char *args = malloc(len);
    char **argv = calloc(argc + 1, sizeof(*argv));
    if (!args || !argv) {
        free(args);
        free(argv);
        return -1;
    }
    memcpy(args, packed, len);
    char *at = args, *end = args + len;
    pid_t pid = -1;
    for (uint64_t i = 0; i < argc; i++) {
        char *nul = memchr(at, 0, end - at);
        if (!nul) goto done;
        argv[i] = at;
        at = nul + 1;
    }
    int fds[2];
    if (at != end || socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0, fds)) goto done;
    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attr;
    if (posix_spawn_file_actions_init(&actions)) goto close_pair;
    if (posix_spawnattr_init(&attr)) goto free_actions;
    sigset_t reset;
    sigemptyset(&reset);
    sigaddset(&reset, SIGPIPE);
    if (!posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSID | POSIX_SPAWN_SETSIGDEF) &&
        !posix_spawnattr_setsigdefault(&attr, &reset) &&
        !posix_spawn_file_actions_adddup2(&actions, fds[1], STDIN_FILENO) &&
        !posix_spawn_file_actions_adddup2(&actions, fds[1], STDOUT_FILENO) &&
        !posix_spawn_file_actions_addopen(&actions, STDERR_FILENO, "/dev/null", O_WRONLY, 0) &&
        !posix_spawn_file_actions_addclosefrom_np(&actions, 3)) {
        pid_t child;
        if (posix_spawn(&child, argv[0], &actions, &attr, argv, environ) == 0) {
            pid = child;
            *channel = fds[0];
        }
    }
    posix_spawnattr_destroy(&attr);
free_actions:
    posix_spawn_file_actions_destroy(&actions);
close_pair:
    close(fds[1]);
    if (pid < 0) close(fds[0]);
done:
    free(argv);
    free(args);
    return pid;
}

int32_t shh_term_wait_worker(int32_t pid) {
    if (pid <= 0) return -1;
    int status;
    pid_t done;
    do { done = waitpid(pid, &status, 0); } while (done < 0 && errno == EINTR);
    return done == pid && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
}

int32_t shh_term_peer_pid(int32_t fd) {
    struct ucred who;
    socklen_t len = sizeof who;
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &who, &len) ||
        len != sizeof who || who.uid != geteuid()) return -1;
    return who.pid;
}

int32_t shh_term_pin_process(int32_t pid) {
    return pid > 0 ? pidfd_open(pid, 0) : -1;
}

int32_t shh_term_peer_live(int32_t fd, int32_t pin) {
    struct pollfd fds[] = {{.fd = fd, .events = POLLIN | POLLRDHUP}, {.fd = pin, .events = POLLIN}};
    return poll(fds, 2, 0);
}

int32_t shh_term_session(uint32_t pid) {
    pid_t sid = getsid((pid_t)pid);
    return sid < 0 && errno == ESRCH ? 0 : sid;
}

int32_t shh_term_foreground(int32_t fd) { return tcgetpgrp(fd); }

int32_t shh_term_unix(const uint8_t *path, uint64_t len, int32_t server) {
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    if (!len || len >= sizeof addr.sun_path || memchr(path, 0, len)) return -1;
    memcpy(addr.sun_path, path, len);
    char *slash = strrchr(addr.sun_path, '/');
    if (!slash || addr.sun_path[0] != '/' || !slash[1]) return -1;
    *slash = '\0';
    struct stat parent;
    if (lstat(addr.sun_path, &parent) || !S_ISDIR(parent.st_mode) ||
        parent.st_uid != geteuid() || (parent.st_mode & 0777) != 0700) return -1;
    *slash = '/';
    if (!server) {
        struct stat st;
        if (lstat(addr.sun_path, &st) || !S_ISSOCK(st.st_mode) ||
            st.st_uid != geteuid() || (st.st_mode & 077)) return -1;
    }
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) return -1;
    if (server) {
        mode_t saved = umask(077);
        int rc = bind(fd, (struct sockaddr *)&addr, sizeof addr);
        umask(saved);
        if (!rc && !listen(fd, 8)) return fd;
    } else if (connect(fd, (struct sockaddr *)&addr, sizeof addr) == 0) {
        return same_user(fd);
    }
    close(fd);
    return -1;
}

int32_t shh_term_accept(int32_t listener) {
    int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
    return fd < 0 ? -1 : same_user(fd);
}

int32_t shh_term_nonblock(int32_t fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 ? -1 : fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

int32_t shh_term_close(int32_t fd) { return close(fd); }
int32_t shh_term_end(int32_t fd) { return shutdown(fd, SHUT_WR); }

int32_t shh_term_hungup(int32_t fd) {
    struct pollfd p = {.fd = fd, .events = POLLRDHUP};
    int rc = poll(&p, 1, 0);
    if (rc < 0) return errno != EINTR;
    return (p.revents & (POLLRDHUP | POLLHUP | POLLERR | POLLNVAL)) != 0;
}

int32_t shh_term_isatty(int32_t fd) { return isatty(fd); }

static int result(ssize_t n) {
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return -2;
    return (int)n;
}

int32_t shh_term_read(int32_t fd, uint8_t *buf, uint64_t len) {
    return result(read(fd, buf, len));
}

int32_t shh_term_write(int32_t fd, const uint8_t *buf, uint64_t len) {
    ssize_t n = send(fd, buf, len, MSG_NOSIGNAL);
    if (n < 0 && errno == ENOTSOCK) n = write(fd, buf, len);
    return result(n);
}

int32_t shh_term_poll(const int32_t *fds, uint64_t n, uint32_t events, int32_t ms) {
    struct pollfd p[8];
    if (n > 8) return -1;
    for (unsigned i = 0; i < n; i++) {
        p[i].fd = fds[i];
        p[i].events = ((events >> (2*i)) & 1 ? POLLIN : 0) |
                      ((events >> (2*i)) & 2 ? POLLOUT : 0) |
                      ((events >> (16+i)) & 1 ? POLLRDHUP : 0);
    }
    int rc = poll(p, n, ms);
    if (rc < 0) return errno == EINTR ? 0 : -1;
    int mask = 0;
    for (unsigned i = 0; i < n; i++) {
        if (p[i].revents & (POLLIN|POLLERR|POLLHUP|POLLNVAL)) mask |= 1 << (2*i);
        if (p[i].revents & POLLOUT) mask |= 2 << (2*i);
        if ((events & (1U << (16+i))) && (p[i].revents & (POLLRDHUP|POLLERR|POLLHUP|POLLNVAL)))
            mask |= 1 << (16+i);
    }
    return mask;
}

uint64_t shh_term_size(int32_t fd) {
    struct winsize size;
    if (ioctl(fd, TIOCGWINSZ, &size)) return 0;
    return ((uint64_t)size.ws_row << 16) | size.ws_col;
}

static int resize_pipe[2] = {-1, -1};
static int resize_hook;
static struct sigaction resize_previous;

static void on_resize(int sig) {
    (void)sig;
    int saved = errno;
    const uint8_t pulse = 1;
    ssize_t ignored = write(resize_pipe[1], &pulse, 1);
    (void)ignored;
    errno = saved;
}

int32_t shh_term_resize_fd(void) {
    return resize_hook ? resize_pipe[0] : -1;
}

static void start_resize_watch(void) {
    sigset_t blocked;
    if (pthread_sigmask(SIG_SETMASK, NULL, &blocked) != 0 || sigismember(&blocked, SIGWINCH) ||
        sigaction(SIGWINCH, NULL, &resize_previous) || resize_previous.sa_handler != SIG_DFL) return;
    // Keep these two CLOEXEC descriptors for the process lifetime: an
    // in-flight handler may still write after the old disposition is restored.
    if (resize_pipe[0] < 0 && pipe2(resize_pipe, O_NONBLOCK | O_CLOEXEC)) return;
    struct sigaction action = {.sa_handler = on_resize};
    sigemptyset(&action.sa_mask);
    if (sigaction(SIGWINCH, &action, NULL) == 0) resize_hook = 1;
}

// A separate file description avoids changing O_NONBLOCK in the invoking shell.
// A guard retains only the tty and a pipe: even SIGKILL closes the write end.
static int guard_pipe = -1;
static pid_t guard;
static int raw_tty(const char *path, const uint8_t *reset, uint64_t len) {
    if (guard_pipe >= 0) return -1;
    int tty = open(path, O_RDWR | O_CLOEXEC | O_NONBLOCK | O_NOCTTY);
    struct termios saved;
    int fds[2];
    if (tty < 0) return -1;
    if (tcgetattr(tty, &saved) || pipe2(fds, O_CLOEXEC)) {
        close(tty);
        return -1;
    }
    guard = fork();
    if (!guard) {
        setsid();
        if (dup2(tty, 0) < 0 || dup2(fds[0], 1) < 0) _exit(1);
        close_range(2, ~0U, 0);
        char c;
        while (read(1, &c, 1) < 0 && errno == EINTR) {}
        ssize_t ignored = write(0, reset, len);
        (void)ignored;
        tcsetattr(0, TCSANOW, &saved);
        _exit(0);
    }
    close(fds[0]);
    struct termios raw = saved;
    cfmakeraw(&raw);
    if (guard < 0 || tcsetattr(tty, TCSANOW, &raw)) {
        close(fds[1]);
        close(tty);
        return -1;
    }
    guard_pipe = fds[1];
    start_resize_watch();
    return tty;
}

int32_t shh_term_raw(const uint8_t *reset, uint64_t len) {
    if (!isatty(0) || !isatty(1)) return -1;
    return raw_tty("/dev/tty", reset, len);
}

// Ansible can supply a tty as stdin without a controlling terminal or tty stdout.
int32_t shh_term_raw_input(void) {
    if (!isatty(0)) return -1;
    return raw_tty("/proc/self/fd/0", (const uint8_t *)"", 0);
}

int32_t shh_term_restore(void) {
    if (resize_hook) {
        sigaction(SIGWINCH, &resize_previous, NULL);
        resize_hook = 0;
    }
    close(guard_pipe);
    guard_pipe = -1;
    int status;
    while (waitpid(guard, &status, 0) < 0) if (errno != EINTR) return -1;
    return status;
}
