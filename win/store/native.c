#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <aclapi.h>
#include <wincrypt.h>
#include <dpapi.h>
#include <shlobj.h>
#include <stdint.h>
#include <string.h>

uint32_t shh_local_app_data(uint8_t *out, size_t cap) {
    WCHAR *parent = NULL;
    if (cap > INT_MAX || FAILED(SHGetKnownFolderPath(&FOLDERID_LocalAppData, 0, NULL, &parent))) return 0;
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, parent, -1, (char *)out, (int)cap, NULL, NULL);
    CoTaskMemFree(parent);
    return n > 0 ? (uint32_t)n - 1 : 0;
}

uint32_t shh_dpapi(uint32_t protect, const uint8_t *alias, size_t alen,
                   const uint8_t *bytes, size_t n, uint8_t *out, size_t cap) {
    if (alen > MAXDWORD || n > MAXDWORD) return 0;
    DATA_BLOB input = {(DWORD)n, (BYTE *)bytes}, entropy = {(DWORD)alen, (BYTE *)alias};
    DATA_BLOB result = {0};
    BOOL ok = protect
        ? CryptProtectData(&input, NULL, &entropy, NULL, NULL, CRYPTPROTECT_UI_FORBIDDEN, &result)
        : CryptUnprotectData(&input, NULL, &entropy, NULL, NULL, CRYPTPROTECT_UI_FORBIDDEN, &result);
    if (!ok) return 0;
    DWORD length = result.cbData <= cap ? result.cbData : 0;
    if (length) memcpy(out, result.pbData, length);
    SecureZeroMemory(result.pbData, result.cbData);
    LocalFree(result.pbData);
    return length;
}

static BOOL owner_only(HANDLE h, PSID user, BOOL directory) {
    BY_HANDLE_FILE_INFORMATION info;
    if (!GetFileInformationByHandle(h, &info) ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
        !!(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != directory ||
        (!directory && info.nNumberOfLinks != 1)) return FALSE;
    PSECURITY_DESCRIPTOR sd = NULL;
    PSID owner = NULL;
    PACL acl = NULL;
    if (GetSecurityInfo(h, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                        &owner, NULL, &acl, NULL, &sd) != ERROR_SUCCESS) return FALSE;
    SECURITY_DESCRIPTOR_CONTROL control;
    DWORD rev;
    ACCESS_ALLOWED_ACE *ace = NULL;
    BOOL ok = owner && EqualSid(owner, user) && acl && acl->AceCount == 1 &&
        GetSecurityDescriptorControl(sd, &control, &rev) && (control & SE_DACL_PROTECTED) &&
        GetAce(acl, 0, (void **)&ace) && ace->Header.AceType == ACCESS_ALLOWED_ACE_TYPE &&
        ace->Header.AceFlags == 0 && ace->Mask == FILE_ALL_ACCESS && EqualSid(&ace->SidStart, user);
    LocalFree(sd);
    return ok;
}

/* Restrict the root to one directory directly under the user's known folder.
 * In particular, never accept an arbitrary path supplied via an environment variable. */
static BOOL trusted_root(const uint8_t *root, size_t len, WCHAR *path) {
    if (!len || len >= MAX_PATH * 4 || memchr(root, 0, len)) return FALSE;
    int n = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, (const char *)root, (int)len, path, MAX_PATH - 1);
    if (!n) return FALSE;
    path[n] = 0;
    WCHAR *parent = NULL;
    if (FAILED(SHGetKnownFolderPath(&FOLDERID_LocalAppData, 0, NULL, &parent))) return FALSE;
    size_t k = wcslen(parent);
    BOOL match = k > 2 && n > k + 1 && path[1] == L':' && path[2] == L'\\' &&
        path[k] == L'\\' && CompareStringOrdinal(path, (int)k, parent, (int)k, TRUE) == CSTR_EQUAL;
    CoTaskMemFree(parent);
    if (!match || wcspbrk(path + k + 1, L"\\/:") || path[n-1] == L'.' || path[n-1] == L' ') return FALSE;
    path[k] = 0;
    DWORD attrs = GetFileAttributesW(path);
    path[k] = L'\\';
    return attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_REPARSE_POINT);
}

uint64_t shh_store_open(const uint8_t *root, size_t len, const uint8_t *name, size_t n, uint32_t create) {
    WCHAR path[MAX_PATH];
    if (!trusted_root(root, len, path) || !n || n > 140 || wcslen(path) + n + 2 > MAX_PATH) return 0;
    HANDLE token;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return 0;
    union { TOKEN_USER u; BYTE buf[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE]; } user;
    DWORD needed;
    BOOL ok = GetTokenInformation(token, TokenUser, &user, sizeof(user), &needed);
    CloseHandle(token);
    if (!ok) return 0;
    PSID sid = user.u.User.Sid;
    union { ACL acl; BYTE bytes[sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + SECURITY_MAX_SID_SIZE]; } access;
    SECURITY_DESCRIPTOR sd;
    if (!InitializeSecurityDescriptor(&sd, SECURITY_DESCRIPTOR_REVISION) ||
        !SetSecurityDescriptorOwner(&sd, sid, FALSE) ||
        !InitializeAcl(&access.acl, sizeof(access), ACL_REVISION) ||
        !AddAccessAllowedAce(&access.acl, ACL_REVISION, FILE_ALL_ACCESS, sid) ||
        !SetSecurityDescriptorDacl(&sd, TRUE, &access.acl, FALSE) ||
        !SetSecurityDescriptorControl(&sd, SE_DACL_PROTECTED, SE_DACL_PROTECTED)) return 0;
    SECURITY_ATTRIBUTES sa = {sizeof(sa), &sd, FALSE};
    if (create && !CreateDirectoryW(path, &sa) && GetLastError() != ERROR_ALREADY_EXISTS) return 0;
    HANDLE dir = CreateFileW(path, READ_CONTROL | FILE_READ_ATTRIBUTES, FILE_SHARE_READ | FILE_SHARE_WRITE,
                            NULL, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (dir == INVALID_HANDLE_VALUE) return 0;
    HANDLE file = INVALID_HANDLE_VALUE;
    if (owner_only(dir, sid, TRUE)) {
        size_t pos = wcslen(path);
        path[pos++] = L'\\';
        for (size_t i = 0; i < n; ++i) path[pos++] = name[i];
        path[pos] = 0;
        file = CreateFileW(path, READ_CONTROL | FILE_READ_ATTRIBUTES | (create ? GENERIC_WRITE : GENERIC_READ),
                           create ? 0 : FILE_SHARE_READ, create ? &sa : NULL, create ? CREATE_NEW : OPEN_EXISTING,
                           FILE_FLAG_OPEN_REPARSE_POINT | (create ? FILE_FLAG_WRITE_THROUGH : 0), NULL);
    }
    CloseHandle(dir);
    if (file == INVALID_HANDLE_VALUE) return 0;
    if (!owner_only(file, sid, FALSE)) {
        CloseHandle(file);
        return 0;
    }
    return (uint64_t)(uintptr_t)file;
}

uint32_t shh_store_read(uint64_t file, uint8_t *out, size_t cap) {
    HANDLE h = (HANDLE)(uintptr_t)file;
    LARGE_INTEGER size;
    DWORD n;
    if (!GetFileSizeEx(h, &size) || size.QuadPart <= 0 || size.QuadPart > (LONGLONG)cap ||
        !ReadFile(h, out, (DWORD)size.QuadPart, &n, NULL) || n != size.QuadPart) return 0;
    return n;
}

int32_t shh_store_commit(uint64_t file, const uint8_t *data, size_t len) {
    HANDLE h = (HANDLE)(uintptr_t)file;
    DWORD n;
    return len <= MAXDWORD && WriteFile(h, data, (DWORD)len, &n, NULL) && n == len && FlushFileBuffers(h);
}
