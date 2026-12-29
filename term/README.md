# Linux terminal (experiment)

**Not reviewed for security. Use only in private test environments.** The standalone local fixture has no network listener, encryption or authentication. The connection layer owns all three.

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

Install `shh-term-worker` beside `shhd`. Wire `term.Sys` at both roots, `term.Tty` on the client and the standard host services. The terminal package uses `pty` and `vt`. Its Linux binding covers local IPC, tty control, readiness and operating system account/process queries.

- Client: `let c = term.Client.start(.Create, "")?` and `defer c.close()`. Existing sessions take `.Attach`, `.View` or `.History` and the machine-assigned ID. Send `c.opener()`'s kind and params, wait for accept, then call `term.run(mut c, mut stream)`. On `.Resume` keep **this same client**, reauthenticate, open exactly that continuation, wait for accept and call `run` again. `.Unknown` is not a request to retry. `c.session()` returns the ID once received. History is raw terminal output, including escape sequences; save to a private file.
- Host: persist a `link.Worker` of kind `terminal` before `term.start(worker, request)?`. Give it a unique absolute socket path under a same-UID 0700 directory and an ID of 1–255 ASCII letters, numbers, `_` or `-`. For `attach` look up `term.worker_id(request)` instead. Pass `.Some(access)` to `term.serve(mut stream, request, access)?` with current owner and share grants. Close live streams on removal. Use `term.describe(worker)` to show authorized sessions on connect, when listing, and before ending one or removing its owner. `term.revoke(worker, removal)` distinguishes stopping owned work, detaching a guest and unconfirmed cleanup. Retry unresolved removals before accepting connections.
- A new authorized writer replaces the previous one and sets the size. Its input, including Ctrl-C, goes to the PTY; no local predictive echo. A read-only viewer has no input or resize rights. One writer, viewer and history fetch may run together. Device/generation plus a fresh writer lease bind reconnects. A worker reports the exact PTY write offset, including short writes. Only the unaccepted suffix may resume. A receipt proves PTY acceptance, not program execution.
- On reconnect the worker draws the current screen before live output. Slow readers get replacement screens instead of a growing display queue. A separate 128 MiB memory ring holds PTY bytes; a history request emits explicit missing ranges if it has wrapped.
- No timer ends a known running, background or stopped job. The default detached idle limit is seven days. Set `SHH_IDLE_DAYS=never` or a positive day count up to 3650 on the daemon before creation. Expiry requires a shell prompt marker (OSC 133 B), no subsequent input/output, foreground shell and no other detected session processes. If uncertain, keep the terminal. Stop an unwanted terminal explicitly. A worker is independent of the connection and daemon process, not its service cgroup or the machine. A service manager that stops an entire cgroup needs a separate worker scope or service.

## Protocol

After the link opener, `params` is byte `1`, one byte of ID length, ID (empty for create), and one terminal record. Every record is a type byte, a big-endian u64 number, a big-endian u32 body length, and that many bytes. The opener is size (rows shifted left 16 plus columns), resume (same with a 16-byte lease), view or history. Type constants are in `wire.blood`. After acceptance, READY returns the next input byte offset, lease and session ID to a writer. INPUT numbers start at that offset; APPLIED and CONFIRMED carry exclusive offsets. PICTURE, OUTPUT and PAINTED carry exclusive PTY output offsets. GAP identifies the next retained offset. FINISHED carries the exit status. Records may cross stream reads. The local identity prefix and cleanup records are host-only IPC, never opener parameters.

## Repeatable local checks

Run as an ordinary user in a disposable Linux environment after building both binaries. The harnesses use Python 3, not part of the product. Put Bash, vim.tiny, less, htop and tmux on PATH. The optional flood needs space for a 100 MB transcript under `build/`.

```sh
python3 -B term/tests/terminal.py build/term-local --flood
python3 -B term/tests/compare.py
unshare --user --map-current-user --keep-caps --mount --propagation private \
  --pid --fork --mount-proc python3 -B term/tests/managed.py build/term-local
```

The first command runs local link pairs. It cuts the worker relay within input and acknowledgment records, holds a reconnect while typing, and checks the resulting file independently of the screen. It also checks applications, real PTY control, detached progress, distinct guest grants, revocation and terminal cleanup. The second runs a temporary loopback OpenSSH server with pinned throwaway keys, not a system service. It needs Debian-style OpenSSH paths and a checkout whose ancestors satisfy StrictModes.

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
