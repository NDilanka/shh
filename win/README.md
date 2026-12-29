# Windows connection checks

**Experimental, not reviewed for security. Do not use on real machines.** These are developer checks on Windows x64, not a downloadable `shh.exe`.

The [Windows probe](../.github/workflows/windows-probe.yml) checks plain Blood, a Win32 console and the same [live SHH connection test](../link/handshake/identity_tests.blood) as Linux. The server and client bind to IPv4 loopback on OS-assigned ports. No real device credentials are needed.

## Reproduce the connection check

Use a fresh checkout and an x64 Visual Studio developer PowerShell with PowerShell 7.4+, the Windows SDK, Clang and LLD, CMake, Perl, Git, tar and [Blood v0.0.26 for Windows x64](https://github.com/anomalyco/blood/releases/tag/v0.0.26). Check the compiler ZIP against the SHA-256 in the workflow before unpacking it. From the repository root:

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
& .\win\native.ps1
$pin = "$PWD\build\win64\pin"
$env:INCLUDE = "$pin\include;$env:INCLUDE"
$env:LIB = "$pin\lib;$env:LIB"
$cache = [System.IO.Directory]::CreateTempSubdirectory().FullName
$env:BLOOD_DB = "$cache\db"
$env:BLOOD_CACHE_DIR = "$cache\cache"
blood pkg fetch
blood test --engine native link/handshake/identity_tests.blood
```

`native.ps1` verifies both archives against [the shared pins](../link/quic/SHA256SUMS), builds OpenSSL 3.5.10 and ngtcp2 1.27.1 including its OpenSSL backend, checks for X25519MLKEM768, and prepends `pin\bin` to the current process's PATH. It stages both licenses in `pin`. No system installation. Use a fresh checkout for each build. This test build disables OpenSSL assembly and is not a performance baseline.

The identity test checks the exact library versions, negotiated group, machine certificate and per-connection device proof. The workflow also runs Blood's eight-stream UDP loopback test and a negative check for a wrong hostname and unrelated trust anchor. It copies throwaway test fixtures from the pinned Blood source only on the runner.

The console check sends synthetic keys, Ctrl-C and a resize event to a real off-screen Win32 console, reads its colour attribute and checks mode and code page restoration on close. It does not test physical keys, dragging a window in Windows Terminal, crash recovery or the laptop.
