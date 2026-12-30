#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <aclapi.h>
#include <winternl.h>
#include <stdint.h>
#include <wchar.h>

typedef union {
    TOKEN_USER user;
    BYTE bytes[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE];
} User;

static BOOL current_user(User *user) {
    HANDLE token;
    DWORD size;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return FALSE;
    BOOL ok = GetTokenInformation(token, TokenUser, user, sizeof(*user), &size);
    CloseHandle(token);
    return ok;
}

uint32_t shh_copy_ntfs(uint64_t raw) {
    WCHAR fs[8];
    return GetVolumeInformationByHandleW((HANDLE)(uintptr_t)raw, NULL, 0,
        NULL, NULL, NULL, fs, 8) && wcscmp(fs, L"NTFS") == 0;
}

uint32_t shh_copy_owner(uint64_t raw) {
    User user;
    if (!current_user(&user)) return 0;
    PSID owner = NULL;
    PACL acl = NULL;
    PSECURITY_DESCRIPTOR sd = NULL;
    if (GetSecurityInfo((HANDLE)(uintptr_t)raw, SE_FILE_OBJECT,
            OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
            &owner, NULL, &acl, NULL, &sd) != ERROR_SUCCESS) return 0;
    ACCESS_ALLOWED_ACE *ace = NULL;
    SECURITY_DESCRIPTOR_CONTROL control;
    DWORD revision;
    BOOL ok = owner && EqualSid(owner, user.user.User.Sid) && acl && acl->AceCount == 1
        && GetSecurityDescriptorControl(sd, &control, &revision) && (control & SE_DACL_PROTECTED)
        && GetAce(acl, 0, (void **)&ace) && ace->Header.AceType == ACCESS_ALLOWED_ACE_TYPE
        && ace->Header.AceFlags == 0 && ace->Mask == FILE_ALL_ACCESS
        && EqualSid(&ace->SidStart, user.user.User.Sid);
    LocalFree(sd);
    return ok;
}

uint32_t shh_copy_child(uint64_t parent, const WCHAR *leaf, uint32_t units,
                        uint32_t directory, uint32_t create, uint64_t *result) {
    if (units == 0 || units > 255) return 0xc000000d;
    UNICODE_STRING name = {(USHORT)(units * sizeof(WCHAR)), (USHORT)(units * sizeof(WCHAR)), (PWSTR)leaf};
    OBJECT_ATTRIBUTES object;
    InitializeObjectAttributes(&object, &name, OBJ_CASE_INSENSITIVE, (HANDLE)(uintptr_t)parent, NULL);
    User user;
    union { ACL acl; BYTE bytes[sizeof(ACL) + sizeof(ACCESS_ALLOWED_ACE) + SECURITY_MAX_SID_SIZE]; } list;
    SECURITY_DESCRIPTOR sd;
    if (create) {
        if (!current_user(&user)) return 0xc0000022;
        PSID sid = user.user.User.Sid;
        if (!InitializeSecurityDescriptor(&sd, SECURITY_DESCRIPTOR_REVISION)
            || !SetSecurityDescriptorOwner(&sd, sid, FALSE)
            || !InitializeAcl(&list.acl, sizeof(list), ACL_REVISION)
            || !AddAccessAllowedAce(&list.acl, ACL_REVISION, FILE_ALL_ACCESS, sid)
            || !SetSecurityDescriptorDacl(&sd, TRUE, &list.acl, FALSE)
            || !SetSecurityDescriptorControl(&sd, SE_DACL_PROTECTED, SE_DACL_PROTECTED)) return 0xc0000022;
        object.SecurityDescriptor = &sd;
    }
    HANDLE h = NULL;
    IO_STATUS_BLOCK io;
    ULONG sharing = FILE_SHARE_READ | FILE_SHARE_WRITE;
    if (!directory && !create) sharing |= FILE_SHARE_DELETE;
    NTSTATUS status = NtCreateFile(&h, GENERIC_READ | SYNCHRONIZE, &object, &io, NULL,
        FILE_ATTRIBUTE_NORMAL, sharing,
        create ? FILE_CREATE : FILE_OPEN, FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT |
        (directory ? FILE_DIRECTORY_FILE : FILE_NON_DIRECTORY_FILE), NULL, 0);
    if (status == 0) *result = (uint64_t)(uintptr_t)h;
    return (uint32_t)status;
}
