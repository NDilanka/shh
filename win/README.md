# Windows client preview

**Experimental, not reviewed for security. Do not use on real machines.** These are developer checks on Windows x64, not a downloadable `shh.exe`.

The [paired client workflow](../.github/workflows/windows-paired.yml) builds `remote.windows.main` as a native Windows executable. It supports pairing, command and status requests, terminal create, list and attach, and `shh cp FROM TO` with exactly one `NAME:relative-path` operand. Copy comparison, forwarding, SSH import and `--tool` stop locally with no request sent. The client keeps records in protected Local AppData, not `HOME`, and needs a real local console for interactive terminals. There is no Windows daemon in this preview.

Windows copy supports one regular file on local, case-insensitive NTFS. It refuses folder transfers, links and names Windows cannot store. A path with a drive letter must be absolute. Relative paths inherit the spelling of the working directory. If that spelling differs from the name stored on NTFS, supply an absolute path using the stored spelling.

Uploads advertise private Unix mode `0600` and refuse Windows files marked read-only. Downloads require that the Linux file already have mode `0600`; common `0644` files are refused without replacing an existing Windows destination. SHH does not translate NTFS DACLs to or from Unix permissions. Access and modification times written to NTFS are rounded down to a 100-nanosecond tick.

On Windows, a download stages the file under its destination leaf name inside a private `.shh-partials` directory beside the destination. This differs from Linux's `.shh-part-<hash>` naming. A partial that cannot be safely resumed is not removed or reused automatically.

The paired test partner binds only to loopback. It signs in the client and checks binary command I/O and terminal protocol frames, but does not execute programs or run a shell. The console checks cover synthetic input, a resize and restoration. Neither check proves a Windows-to-Linux session, a physical Windows Terminal session or recovery after sleep.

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

For the client fixture, use Python 3.12 or later and a throwaway Windows runner account with no existing SHH directory. From the same developer PowerShell:

```powershell
blood build remote.windows.main -o "$cache\shh.exe"
blood build storeprobe.peer.main -o "$cache\peer.exe"
python win/cli_tests.py "$cache\shh.exe"
python win/paired_tests.py "$cache\shh.exe" "$cache\peer.exe"
python win/paired_terminal.py "$cache\shh.exe" "$cache\peer.exe"
```

Keep the executable at its explicit test path. Do not replace an installed `shh` or `ssh`.

`native.ps1` verifies both archives against [the shared pins](../link/quic/SHA256SUMS), builds OpenSSL 3.5.10 and ngtcp2 1.27.1 including its OpenSSL backend, checks for X25519MLKEM768, and prepends `pin\bin` to the current process's PATH. It stages both licenses in `pin`. No system installation. Use a fresh checkout for each build. This test build disables OpenSSL assembly and is not a performance baseline.

The identity test checks the exact library versions, negotiated group, machine certificate and per-connection device proof. The workflow also runs Blood's eight-stream UDP loopback test and a negative check for a wrong hostname and unrelated trust anchor. It copies throwaway test fixtures from the pinned Blood source only on the runner.

The console check sends synthetic keys, Ctrl-C and a resize event to a real off-screen Win32 console, reads its colour attribute and checks mode and code page restoration on close. It does not test physical keys, dragging a window in Windows Terminal, crash recovery or the laptop.
