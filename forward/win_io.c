#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <stdint.h>

/* A console is signaled even for resize and key-up records. A cooked read
 * would then block indefinitely and hide the remote exit or cancellation. */
static int stdin_ready(void) {
    HANDLE h = GetStdHandle(STD_INPUT_HANDLE);
    if (!h || h == INVALID_HANDLE_VALUE) return -1;
    DWORD mode, count;
    if (GetConsoleMode(h, &mode)) {
        if (!GetNumberOfConsoleInputEvents(h, &count)) return -1;
        if (!count) return 0;
        if (count > 65536) return -1;
        INPUT_RECORD *records = HeapAlloc(GetProcessHeap(), 0, count * sizeof(*records));
        if (!records) return -1;
        int ready = -1;
        if (PeekConsoleInputW(h, records, count, &count)) {
            ready = 0;
            for (DWORD i = 0; i < count; ++i) {
                KEY_EVENT_RECORD key = records[i].Event.KeyEvent;
                if (records[i].EventType != KEY_EVENT || !key.bKeyDown || !key.uChar.UnicodeChar) continue;
                if (!(mode & ENABLE_LINE_INPUT) || key.uChar.UnicodeChar == L'\r') {
                    ready = 1;
                    break;
                }
            }
        }
        HeapFree(GetProcessHeap(), 0, records);
        return ready;
    }
    if (GetFileType(h) != FILE_TYPE_PIPE) return 1;
    if (PeekNamedPipe(h, NULL, 0, NULL, &count, NULL)) return count > 0;
    return GetLastError() == ERROR_BROKEN_PIPE ? 1 : -1;
}

/* Socket read/write use bits 1/4. The other bits (2/8) are standard I/O.
 * WSAPoll cannot wait on CRT pipes, so bound the wait when reading stdin. */
int32_t shh_forward_win_wait(uint64_t socket, int32_t events) {
    int ready = events & 8;
    if (events & 2) {
        int input = stdin_ready();
        if (input < 0) return -1;
        if (input) ready |= 2;
    }
    WSAPOLLFD fd = {(SOCKET)socket, 0, 0};
    if (events & 1) fd.events |= POLLRDNORM;
    if (events & 4) fd.events |= POLLWRNORM;
    if (!fd.events) return ready ? ready : -1;
    int timeout = ready ? 0 : (events & 2) ? 10 : -1;
    if (WSAPoll(&fd, 1, timeout) == SOCKET_ERROR || fd.revents & POLLNVAL) return -1;
    if (fd.revents & (POLLERR | POLLHUP)) ready |= events & 5;
    if (fd.revents & POLLRDNORM) ready |= 1;
    if (fd.revents & POLLWRNORM) ready |= 4;
    return ready;
}

int64_t shh_forward_win_read(int32_t fd, uint8_t *data, size_t cap) {
    if (fd != 0 || !cap || cap > MAXDWORD) return -1;
    DWORD n;
    if (ReadFile(GetStdHandle(STD_INPUT_HANDLE), data, (DWORD)cap, &n, NULL)) return n;
    return GetLastError() == ERROR_BROKEN_PIPE ? 0 : -1;
}

int64_t shh_forward_win_write(int32_t fd, const uint8_t *data, size_t len) {
    if ((fd != 1 && fd != 2) || !len) return -1;
    HANDLE h = GetStdHandle(fd == 1 ? STD_OUTPUT_HANDLE : STD_ERROR_HANDLE);
    DWORD n;
    if (!WriteFile(h, data, (DWORD)(len < 4096 ? len : 4096), &n, NULL)) return -1;
    return n;
}
