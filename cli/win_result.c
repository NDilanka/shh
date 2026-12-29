#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <io.h>
#include <stdint.h>
#include <stdlib.h>

/* An invalid CRT descriptor otherwise invokes the process termination handler. */
static void __cdecl invalid_fd(const wchar_t *expression, const wchar_t *function,
                               const wchar_t *file, unsigned line, uintptr_t reserved) {}

static HANDLE result_handle(int fd) {
    if (fd < 3) return INVALID_HANDLE_VALUE;
    _invalid_parameter_handler prev = _set_thread_local_invalid_parameter_handler(invalid_fd);
    intptr_t raw = _get_osfhandle(fd);
    _set_thread_local_invalid_parameter_handler(prev);
    return raw < 0 ? INVALID_HANDLE_VALUE : (HANDLE)raw;
}

int32_t shh_result_reserve(int32_t fd) {
    HANDLE h = result_handle(fd);
    DWORD flags, n;
    if (h == INVALID_HANDLE_VALUE || !GetHandleInformation(h, &flags) ||
        !(flags & HANDLE_FLAG_INHERIT)) return 0;
    DWORD type = GetFileType(h);
    if (type != FILE_TYPE_DISK && type != FILE_TYPE_PIPE) return 0;
    if (h == GetStdHandle(STD_INPUT_HANDLE) || h == GetStdHandle(STD_OUTPUT_HANDLE) ||
        h == GetStdHandle(STD_ERROR_HANDLE)) return 0;
    if (!SetHandleInformation(h, HANDLE_FLAG_INHERIT, 0) ||
        !GetHandleInformation(h, &flags) || (flags & HANDLE_FLAG_INHERIT)) return 0;
    return WriteFile(h, "", 0, &n, NULL) || GetLastError() == ERROR_BROKEN_PIPE;
}

int32_t shh_result_write(int32_t fd, const uint8_t *line, size_t len) {
    HANDLE h = result_handle(fd);
    DWORD flags, n;
    if (h == INVALID_HANDLE_VALUE || !GetHandleInformation(h, &flags) ||
        (flags & HANDLE_FLAG_INHERIT) || len > MAXDWORD) return 0;
    return WriteFile(h, line, (DWORD)len, &n, NULL) && n == len;
}
