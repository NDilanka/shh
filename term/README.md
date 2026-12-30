# Terminal client and Linux worker (experiment)

**Not reviewed for security. Use only in private test environments.** The standalone fixtures use local stream pairs or a test-only loopback peer, without authentication. The production connection layer owns listening, encryption and authentication.

## Integration

With Blood 0.0.26 at the repository root:

```sh
blood pkg fetch
blood test --engine native term/
blood check term/
blood lint term/
blood build term.worker.main -o build/shh-term-worker
blood build term.local.main -o build/term-local
```

Install `shh-term-worker` beside `shhd`. Wire `term.Sys` at both roots and the standard host services. At the client root on both platforms, also provide `term.Tty`, `terminal.HostSys`, `std.os.Libc`, `std.os.ExitCleanup`, `winconsole.Native` and `std.sys.Env` (via `std.sys.Host`). Include `win/terminal` in the workspace. Client packages need `winconsole` and Blood's `terminal` with `.Env` and `allow_ffi: true`.

The Windows interactive client retains one `winconsole.Console` across reconnects and passes borrowed sockets to the adapter. History uses binary stdout and needs no console. `term/tests/windows` is a scripted peer for testing these paths in private Windows consoles, not a server. Linux still uses the tty guard and the Linux worker uses `pty` and `vt`.

The Linux client waits for socket, tty or SIGWINCH readiness. Writers fall back to the 80 ms size check if the resize signal is unavailable. Use `python3 -B term/tests/idle.py build/term-local --event-driven` to check the idle wait with `strace` and verify resize without input. `--blocked` exercises the fallback.

- Client: `let c = term.Client.start(.Create, "")?` and `defer c.close()`. Existing sessions take `.Attach`, `.View` or `.History` and the machine-assigned ID. Send `c.opener()`'s kind and params, wait for accept, then call `term.run(mut c, mut stream)`. On `.Resume` keep **this same client**, reauthenticate, open exactly that continuation, wait for accept and call `run` again. `.Unknown` is not a request to retry. `c.session()` returns the ID once received. History is raw terminal output, including escape sequences; save to a private file.
- Host: reject invalid openers with `term.valid_params(request)`. For creation follow the registration steps below. For `attach` look up `term.worker_id(request)` instead. Pass `.Some(access)` to `term.serve(mut stream, request, access)?` with current owner and share grants. Close live streams on removal. Use `term.describe(worker)` to show authorized sessions on connect, when listing, and before ending one or removing its owner. `term.revoke(worker, removal)` distinguishes stopping owned work, detaching a guest and unconfirmed cleanup. Retry unresolved removals before accepting connections. Keep unresolved jobs revoked and pending.
- A new authorized writer replaces the previous one and sets the size. Its input, including Ctrl-C, goes to the PTY; no local predictive echo. A read-only viewer has no input or resize rights. One writer, viewer and history fetch may run together. Device/generation plus a fresh writer lease bind reconnects. A worker reports the exact PTY write offset, including short writes. Only the unaccepted suffix may resume. A receipt proves PTY acceptance, not program execution.
- On reconnect the worker draws the current screen before live output. Slow readers get replacement screens instead of a growing display queue. A separate 128 MiB memory ring holds PTY bytes; a history request emits explicit missing ranges if it has wrapped.
- No timer ends a known running, background or stopped job. The default detached idle limit is seven days. Set `SHH_IDLE_DAYS=never` or a positive day count up to 3650 on the daemon before creation. Expiry requires a shell prompt marker (OSC 133 B), no subsequent input/output, foreground shell and no other detected session processes. If uncertain, keep the terminal. Stop an unwanted terminal explicitly. A worker is independent of the connection and daemon process, not its service cgroup or the machine. A service manager that stops an entire cgroup needs a separate worker scope or service.

## One-shot command PTY

The command dispatcher owns the authenticated `exec` opener, `exec` and `terminal` grants, cancellation and durable request claim. A production host must reserve the exact launch under its registry lock, then call `serve_reserved_command`. The standalone `serve_command` has no durable registration and must not be used by a daemon that reports device-removal completion. Neither entry point takes a retry, attach, status query or duplicate request. For direct execution supply the checked program and exact argument vector. For an existing shell-string request supply the account shell as `program` and `["-c", script]` as `args`.

```blood
pub enum CommandOutcome { Exit(u8), Signal(u8), Unknown }
pub struct CommandLaunch { pub program: str; pub args: Vec<str>; pub size: u64 }
pub struct CommandCompletion { pub outcome: CommandOutcome; pub stopped: bool }
pub fn serve_command(mut stream: link.Stream, launch: CommandLaunch, cancel: i32,
    record: CommandOutcome -> bool) -> CommandCompletion
    needs { term.Sys, std.sys.Net, std.sys.Process, std.sys.Fs }

pub fn reserve_command(directory: str, principal: link.Principal, request: Option<str>) -> CommandReservation
    needs { std.os.Libc, std.sys.Random } fails { std.os.Errno }
pub fn serve_reserved_command(mut stream: link.Stream, launch: CommandLaunch, cancel: i32,
    move reservation: CommandReservation, record: CommandOutcome -> bool) -> CommandCompletion
    needs { term.Sys, std.sys.Net, std.sys.Fs, std.os.Libc }

pub fn CommandClient.open(force: bool) -> CommandClient
    needs { term.Sys, term.Tty, terminal.HostSys, std.os.Libc, std.os.ExitCleanup, std.sys.Env }
    fails { std.sys.IoError }
pub fn CommandClient.size(c: CommandClient) -> u64
pub fn run_command(mut c: CommandClient, mut stream: link.Stream) -> CommandOutcome
    needs { term.Sys, std.sys.Net, std.sys.Stdio, terminal.HostSys, std.os.Libc, std.os.ExitCleanup, winconsole.Native }
pub fn CommandClient.close(move c: CommandClient) -> bool
    needs { term.Sys, term.Tty, terminal.HostSys, std.os.Libc, std.os.ExitCleanup }
```

- Prepare the local client before submitting. Include `c.size()` (rows shifted left 16 plus columns) in the tracked opener. `force=true` is Linux `-tt`, including piped input or a PTY on stdin with captured stdout. The caller owns `-t` fallback, result reporting and the deferred close even on refusal. Windows console wiring and redirected Windows handles are not tested by this fixture.
- The caller passes an accepted stream to each pump. Keep the stream open while the existing connection recovers; bounded queues preserve bytes without starting a second job. A real close/reset or a readable cancellation fd stops the command. `-1` means no cancellation fd. The client never commits a result without both a complete typed frame and a clean stream finish. There is no session ID or resume route.
- The worker PTY merges stdout and stderr. The client writes those bytes to stdout only. Input is full-duplex and local pipe EOF stops reads without closing the PTY or injecting a byte. Use ordinary exec for exact pipe EOF semantics. No local echo, durable transcript or input replay.
- On Linux, loss of the output reader closes the attachment even if stdout is blocked or no more output is arriving. A full pipe with a live reader is not a disconnect. A one-shot command stops and the client reports Unknown, not a received exit status. For a persistent terminal, only the attachment ends and the remote shell can be reattached.
- The Linux one-shot worker closes its PTY and reaps its descendants before reporting a stop. The supervisor closes their private channel on cancellation and reaps only that worker; channel loss on supervisor death starts the same cleanup even if output is blocked. Work delegated outside the worker's process tree is not proved stopped. `stopped` does not mean the command succeeded, and an unknown outcome is not stop evidence. The `record` callback persists the observed status before the final frame. Returning false withholds a definitive result.
- Durable mode saves an exact one-shot launch under `command-runs` before spawning. Pass the tracked request ID when there is one, otherwise `.None`. The worker writes a matching receipt, independently of the result ledger. The supervisor confirms the receipt before returning a known result. Startup and removal retry can retire a launch only with matching proof, including after daemon death. The records never create an attachable session. Keep the directory with the rest of the host state.

Run the one-shot fixture where the worker and fixture executable are siblings, as an ordinary user:

```sh
unshare --user --map-current-user --keep-caps --mount --propagation private \
  --pid --fork --mount-proc python3 -B term/tests/command_pty.py build/term-local
```

The fixture uses the real worker and local pump with a synthetic login account and two closed loopback endpoints. It gates both directions for 30 seconds without resetting the stream; it does not simulate QUIC migration or verify production command-ledger dispatch. Add `--idle-trace readiness` to check the relay and worker have no idle poll timeouts with `strace`.

`cli/check_command_receipts.py BUILD` exercises the durable worker and the production removal scan together in private user, network and PID namespaces. It uses the local one-shot entry point, not the production command-dispatch or Ansible adapter.

## Linux worker registration

1. Serialize registration and removal. Persist `link.Worker` with kind `terminal`, a fresh single-use ID (1–255 ASCII letters, numbers, `_` or `-`) and a unique absolute socket path under a persistent same-UID 0700 directory with no symlink components. Never restart a worker with that ID.
2. `term.start(worker, request)?` returns a positive **child PID**. Reap only that PID, nonblocking. Other commands may run at the same time. `.Invalid` guarantees no launch attempt or new sidecars. Keep the registration on every other error: an attempted launch may already have created a job. The launcher reaps a failed child before returning an error.
3. Use `term.stopped(worker)` for cleanup proof, never the PID, exit code, boot ID, socket state or a timeout. After a positive result, delete and sync the registry entry **before** `term.forget(worker)`. Both functions require only `std.os.Libc`. `term.revoke` also uses `term.Sys`.

The worker becomes a Linux child subreaper before PTY creation. It retains status and removal service for jobs that outlive the shell. Explicit removal may kill adopted children; a PID from `/proc` must be pinned with a pidfd and verified as a child first. Only the dedicated worker waits on all children, after closing the PTY. It needs kernel `ECHILD`, listener closure and socket unlink before publishing the stopped receipt and acknowledging removal. This covers descendants, not work handed off to an unrelated service.

The private `.launch` and `.stopped` files beside the socket bind the same worker identity, socket, boot ID and random launch nonce. Each is a single-link 0600 file published by exclusive temporary creation, file sync, rename and directory sync. Missing or damaged evidence means unknown, including after a worker crash or reboot. These records are accounting, not protection against the same account modifying its own files.

## Protocol

After the link opener, `params` is byte `1`, one byte of ID length, ID (empty for create), and one terminal record. Every record is a type byte, a big-endian u64 number, a big-endian u32 body length, and that many bytes. The opener is size (rows shifted left 16 plus columns), resume (same with a 16-byte lease), view or history. Type constants are in `wire.blood`. After acceptance, READY returns the next input byte offset, lease and session ID to a writer. INPUT numbers start at that offset; APPLIED and CONFIRMED carry exclusive offsets. PICTURE, OUTPUT and PAINTED carry exclusive PTY output offsets. GAP identifies the next retained offset. FINISHED carries the exit status. Records may cross stream reads. The local identity prefix and cleanup records are host-only IPC, never opener parameters.

## Repeatable local checks

Run as an ordinary user in a disposable Linux environment after building both binaries. The harnesses use Python 3, not part of the product. Put Bash, vim.tiny, less, htop and tmux on PATH. The optional flood needs space for a 100 MB transcript under `build/`.

```sh
python3 -B term/tests/terminal.py build/term-local --flood
python3 -B term/tests/retirement.py build/term-local --faults
python3 -B term/tests/compare.py
unshare --user --map-current-user --keep-caps --mount --propagation private \
  --pid --fork --mount-proc python3 -B term/tests/managed.py build/term-local
```

The first command runs local link pairs. It cuts the worker relay within input and acknowledgment records, holds a reconnect while typing, and checks the resulting file independently of the screen. It also checks applications, real PTY control, detached progress, distinct guest grants, revocation and terminal cleanup. The retirement suite checks descendants, exit/removal races and durable evidence. Its optional `--faults` uses `strace` syscall injection for interrupted writes and failed launches. The comparison runs a temporary loopback OpenSSH server with pinned throwaway keys, not a system service. It needs Debian-style OpenSSH paths and a checkout whose ancestors satisfy StrictModes.

The final command needs unprivileged user namespaces, `runsv` and `sv`. It overlays synthetic account files **only in the private mount namespace**, starts the installed worker via the local launcher and uses an isolated runit service. It checks shell identity and state across a managed stop/start of that launcher, not a stop of the whole cgroup or the real encrypted daemon. None of these commands measures network performance.

## Encrypted loopback fixture

The test package `term/encrypted` supplies a fresh ephemeral QUIC connection through [the shared trial adapter](../link/trial/README.md) for each attempt. Do not ship it. The fixed logical identities are for tests only. No enrollment, persistent host authentication, roaming, shaping or production sign-in is exercised.

```sh
make -j2 -f link/handshake/native.mk
blood test --engine native link/trial/
blood build term.encrypted.main -o build/term-encrypted
python3 -B term/tests/terminal.py build/term-local --encrypted build/term-encrypted --flood
```

Worker launch, listing and revocation are local controls. Input, screen updates, resize, receipts and history cross encrypted streams. The byte-cut tests interrupt the local worker relay at known offsets, then reconnect over a new encrypted stream. They do not inject IP packet loss. Clean exits require a FIN in both directions. The timing printout measures the local fixture only and is not a speed comparison.
