# Commands, forwarding and jumps

**Experiment, not reviewed for security. Test fixtures only.** Linux/glibc,
Blood 0.0.26. From the repository root:

```sh
make -j2 -f link/handshake/native.mk
blood pkg fetch
blood test --engine native forward/
blood test --engine native link/trial/
blood check forward/
blood lint forward/
blood build forward.local.main -o ./exec-local
blood build forward.local.ssh.main -o ./tool-local
blood build forward.encrypted.main -o ./exec-wire
blood build forward.encrypted.ssh.main -o ./tool-wire
blood build jump_lab.main -o ./jump-lab
./exec-local argv printf '<%s>\n' 'a b' '' '$(not expanded)'
./exec-local shell 'printf out; printf err >&2; exit 42'
```

`forward/local` is a separate executable package, not part of the `forward`
dependency. A normal consumer declares `Dep { name: "forward", caps:
[.Net, .Process, .Env, .Stdio], allow_ffi: true }` plus `Dep { name: "link", caps: [.Net] }`.
No extra workspace grants are needed.
When using the static encrypted adapter, declare `handshake` before `forward`
in `deps` so GNU ld sees the TLS archives before the digest's `libcrypto`.
The local build requires OpenSSL 3 development headers and `libcrypto`.

`exec-local` runs both sides over a local `link.pair()`. It does not authenticate,
contact another machine or implement an SSH fallback. The host uses `/bin/sh`
in this fixture. It runs with the caller's user, working directory and a small
environment (PATH, HOME, USER, LOGNAME, SHELL, LANG, LC_ALL).

## Reproduce the checks

Use a disposable Linux host with Python 3.13, OpenSSH 10, Git, rsync,
Ansible Core 2.19, `libnss-wrapper`, OpenSSL, util-linux and iproute2.
Run as an ordinary user. The `unshare` commands require user namespaces.
They bring up only the isolated namespace's own loopback.

```sh
python3 forward/check-exec.py ./exec-local --large
python3 forward/check-results.py ./exec-local
python3 forward/check-tools.py ./tool-local ./exec-local
python3 forward/check-ssh.py ./exec-local /usr/lib/x86_64-linux-gnu/libnss_wrapper.so
unshare --map-current-user --net --keep-caps sh -c 'ip link set lo up && python3 forward/check-ssh.py ./exec-local /usr/lib/x86_64-linux-gnu/libnss_wrapper.so --proxy-jump'
unshare -Urn sh -c 'ip link set lo up && python3 forward/check-ports.py ./exec-local'
unshare -Urn sh -c 'ip link set lo up && python3 forward/check-recovery.py ./exec-local'
unshare -Urn sh -c 'ip link set lo up && python3 forward/check-jump.py ./jump-lab ./exec-local'
```

Repeat the seven commands with `./exec-wire` and `./tool-wire` in place of
`./exec-local` and `./tool-local` to exercise the authenticated QUIC trial
adapter on loopback. The trial uses disposable keys and a fixed test principal.
It is not pairing, a production daemon, or an independent security review.
The private sshd test uses its own synthetic account, host key, known hosts,
config and port. All other tests need no SSH connection.

## Command API

- Client: `forward.client(mut stream, args, shell, 0, 1, 2)?` opens and finishes
  one stream. Pass `false` for `shh host -- cmd arg ...` including one literal
  word. For shell text, pass `true` and **one** string, as supplied by Git.
  SSH-style multiword tails (e.g. rsync) are joined with single spaces once
  before calling shell mode. A negative input descriptor means no stdin.
- Host: after `stream.request(current_principal)?`, dispatch kind `exec` to
  `forward.serve(mut stream, request, account_shell)?` with the host's absolute
  shell path. The caller owns stream closure and must reset it upon revocation.
  Provide `forward.Posix`, `std.sys.Net` and `std.sys.Process`. An exec grant
  authorizes full account access. No PTY, no automatic retry.
- `Exit.Code(n)` preserves all 256 values; `Exit.Signal(n)` gives `128+n`
  and the CLI should report the signal on stderr. A failed operation is 255
  with a diagnostic on stderr, not a remote status. A lost reply is unknown.
  On reset the host hangs up, kills and reaps the command's process group leader
  and kills group members. Independently detached children can survive.
  A normal exit waits for both output pipes to drain, even after the leader exits.

`exec` params are at most 65000 bytes: mode `0` and one or more NUL-terminated
arguments (nonempty program), or mode `1` and one NUL-terminated shell string.
Mode `2` is the same shell call with just `GIT_PROTOCOL=version=2` added.
Each payload record has a one-byte tag, unsigned big-endian two-byte length
(0–32768) and that many bytes. Client sends tag 0 stdin, zero length denotes
logical EOF. Host streams nonempty stdout (1) and stderr (2), then exactly one
exit (3, one byte), signal (4, one byte), or spawn failure (5, empty). Keep
the request stream open after logical EOF for cancellation. Host sends FIN
after the result and drains in-flight stdin through client FIN.

`forward.run(mut state, mut stream)` refuses to repeat an already attempted
command. `forward.serve_live(mut stream, request, worker, policy)` adds a
private cancellation socket for an active job. Supply a fresh host-assigned
worker ID and socket path in a private directory for each job, and an exact
per-device, per-generation host policy. `forward.revoke(worker, removal)`
requires an owner/generation match and a same-UID cleanup acknowledgment.
Unconfirmed cleanup is `.Incomplete`, not success. No durable jobs in this API.

## Tracked commands and result descriptors

`forward.submit(mut stream, id, args, shell, 0, 1, 2)` and
`forward.status(mut stream, id)` each open a fresh `exec` stream. Submit
once, then query. `forward.valid_id` requires exactly 32 lowercase hex
digits. The CLI supplies the ID or generates 128 random bits before dialing.
Pass the checked host request to `forward.serve_request(mut stream, request,
account_shell, store)`, or use the `Tracked` policy with `serve_live`.
`store` must be a dedicated absolute 0700 directory on a local filesystem.
Each private 0600 record contains a format byte, an OpenSSL SHA-256 digest
and optionally two result bytes. Digest input: u16 length and scoped name
(device, generation, ID and NUL), then u16 length and the exact encoded
command, both big-endian. Stdin is streamed after admission, not part of
the identity. The ledger contains no command text, arguments, stdin or
output. Metadata still reveals the device, ID, timing and outcome. Someone
with read access can test guesses about a predictable command. An `exec`
grant controls the account, so this is not tamper-proof storage.

The default cap counts **4096 entries per dedicated store directory** across
all devices and generations, including old, partial and unrecognized records.
Every fresh `submit` (shell or literal argv) consumes one slot, even if the
child cannot start. A generated ID counts just like a caller-supplied one.
`status`, duplicate IDs, `forward.client` and `forward.tool` (Git, rsync,
Ansible) do not allocate claims. Neither does a terminal session.

Before admission, `forward.is_status(request)` recognizes only the exact
read-only `exec` query. If the job pool is full, call
`forward.refuse_busy(mut stream)` instead of dispatching a new job. It sends
503 and drains the client FIN without touching the ledger. Only a complete
pre-acceptance 503 gives `submit` the `Busy` outcome (`"state":"busy"`).
Report exit 255 with “host busy. This attempt did not start. Retry with the
same request ID.” No automatic retry. This says nothing about an earlier
ambiguous attempt. A cached receipt cannot report busy.

At ledger capacity the host refuses new claims with code 507. `submit` writes
`shh: command ledger full; the host must raise the limit without deleting
claims` to the error descriptor and returns `Refused`. Existing ID queries
and repeats still work. The host can explicitly call
`serve_request_limited(mut stream, request, shell, store, 8192)` with the
**same directory** (hard maximum 65536). This is a host API, not a remote
flag. Do not delete, rotate or truncate claims to make room. If the hard
maximum is reached, stop accepting new submissions until a larger durable
store can preserve every prior claim. Version 1 experiment records, which
included arguments, remain byte-for-byte unchanged and return `unknown`
for both status and resubmission. Use only disposable data and private
directories. Do not promote old test stores to real use.

The host persists an exclusive claim and syncs the directory before launch.
The key is the verified device, grant generation and ID. Duplicate submissions
return metadata only. Different command bytes are refused. A query never
starts work. Missing, incomplete or abandoned claims return `unknown`.
The process group still ends on a reset. If cleanup observes its actual exit
or signal that result can be queried; the ledger does not store stdout/stderr.
`running` means the claim is active, not that any particular side effect has
occurred. A new caller-generated ID is a **new operation**, not a retry.

`forward.write_result(fd, id, outcome)` writes one JSON line on a descriptor
>= 3, independent of the remote command's stdout/stderr. `result_json`
returns the object without a newline. A real exit 255 remains 255 and yields
`{"id":"…","state":"exit","code":255}`. Other states are `signal` with a
`signal` number, `refused`, `not_started`, `running` and `unknown`. A client
that never dispatched must distinguish its own `connection` error before
`submit`; after a possible dispatch, a lost reply means `unknown`, never
`not_started`. To exercise the API without credentials:

```sh
d=$(mktemp -d)
id=0123456789abcdef0123456789abcdef
./exec-local submit "$d" "$id" 3 'exit 255' 3>"$d/result"
./exec-local status "$d" "$id"
```

Tracked params start with byte 32 (submit) or 33 (query), 32 ASCII ID bytes,
then the original command bytes on submit only. After acceptance, byte 1
enters the normal command stream. Byte 2 returns just state and value bytes
(1 exit, 2 signal, 3 not started, 4 running, 5 unknown, 6 refused).

### One command in a PTY

The terminal submit variant remains an `exec` stream. Its params are byte
34, the 32-byte request ID, a big-endian u64 terminal size (`rows << 16 |
columns`), then the original command bytes. The claim binds that tag, size,
and exact command; it uses the same device, generation, ID and store as
ordinary exec. Status stays an `exec`-only, read-only query. A duplicate
returns a cached result without opening or attaching to a terminal.

Tool PTY params are byte 35, the same big-endian size, then the original
command bytes. They carry no request ID and never read or write the command
ledger. A tool cannot query or reattach to this command. A lost result means
exit 255, without re-running the command.

On the host, use `is_terminal_submit(request)` to choose
`serve_terminal_submit(mut stream, request, shell, store, cancel, limit)`
with a `forward.TerminalRunner` layer. Reserve the exact launch under the
host registry lock and call `term.serve_reserved_command`. The runner receives
the current principal and an optional request ID. For tool PTY it gets
`.None`; it still reserves a private launch and proves teardown.
Both the `exec` and `terminal` rights must be current before claiming; the
runner's cancellation fd lets revocation stop a released job. Hosts without
the layer use the ordinary dispatcher, which refuses 501 with “this attempt
did not start” before claiming the ID. The layer's `available()` check does
the same when its local worker is missing. For tracked requests, the runner's
record callback stores the typed outcome before a final reply. For tools the
callback does not write a ledger entry. An unconfirmed run stays `Unknown`,
never a request to retry. `TerminalCompletion.stopped` is separate, live
cleanup evidence from the runner. `None` means no runner was called by this
request, not that any previous job stopped.

On the client prepare `term.CommandClient` before submitting. Pass its size
to `begin_terminal_submit` or `begin_tool_terminal`. Only `.Run` calls
`term.run_command`; `.Result(outcome)` is already the complete result.
Close the local console on every return path, including refusal. `-t`
without a local input TTY warns and chooses ordinary exec before submission;
`-tt` forces a remote PTY. PTY output merges remote stdout and stderr, with
terminal line endings. Local input EOF is not remote command EOF. Use
ordinary exec to preserve binary pipes.

## Forwarding API

`forward.route(flag, value)` accepts `-L` or `-R` with
`[127.0.0.1:]listenPort:127.0.0.1:destinationPort`, or `-D` with a listen
port. `localhost` means IPv4 loopback. A port of zero asks the OS to choose
a listener. An absolute Unix socket path can replace either endpoint of a
static route; use private owner-only directories. There is no wildcard bind.

Call `forward.forward_ports(mut stream, route, cancel_fd, on_ready)` on the
client. The callback receives the actual listening port. A readable cancel
descriptor stops the worker; `-1` disables it. Always close the stream on
return. The host calls `forward.serve_forward(mut stream, request, route,
allowed_ports, cancel_fd)` using an independently configured **exact route**,
not decoded peer input. Require `forward.local`, `forward.reverse` or
`forward.dynamic`; a Unix endpoint additionally requires `forward.unix`.
SOCKS5 supports no-auth CONNECT to 127.0.0.1 or literal `localhost` on a
listed port only. Bind to a trusted local machine: loopback is not a user ACL.

### Recover a listener, not a byte stream

For reconnecting clients hold `let state = forward.Ports.start(route)?`
and `defer state.close()`. Open `state.opener()` on an authenticated stream,
require `Accept`, and call `forward.run_ports(mut state, mut stream,
cancel_fd, on_ready)`. Only `.Resume { kind, params }` requests a new
connection. Authenticate again, open exactly that route, require a fresh
acceptance and call `run_ports` again. A refusal is terminal. A clean close
finishes both stream directions. There is no replay of accepted sockets,
in-flight data, or partial application requests. Existing clients see their
old sockets close; fresh connections use the same local listener.

For reverse endpoints keep one `forward.Bindings.new()` per owner and
route with `defer bindings.close()`. After every authentication check the
current policy, then `bindings.serve(mut stream, request, route,
allowed_ports, cancel_fd)?`. A reset can retain the host listener, including
an OS-assigned port, while the host waits for a new approved stream. A clean
shutdown retires it. Do not retain it after revocation, lease expiry, policy
failure or a generation change. Binding another endpoint on resume is not a
valid alternative. The fixture injects one hard reset at the stream edge,
establishes a fresh authenticated trial connection and counts the requests.
It also tests a changed generation. It does not simulate a daemon restart.

### Nonblocking server loop

Use `forward.HostPorts.start(request, route, allowed_ports)` for one
registration. Check `forward.forward_version(request)` before starting;
refuse 400 `unsupported forward version; use v2 on both ends` for a mismatch.
Use trusted current grants, never a peer-provided route. Keep SIGPIPE ignored.
`h.attach(mut stream, request, route, allowed_ports)` performs a short
blocking accept and reverse notice, then switches the stream to nonblocking.
An attached, retired, differently owned, changed-generation or changed-route
registration refuses without rebinding. Allowed ports must also match exactly.

On the event loop call `h.step(mut stream, now_ns)` with monotonic nanoseconds:

- `Idle`: `h.interests(stream, mut out)` appends borrowed `fd`, `read`, `write`
  interests and returns the earliest absolute ns deadline, zero for local
  work or `None` for no timer. Wait on them; do not spin or retain old fds.
- `Want { id, port }`: check current permissions again, then
  `h.admit(id, current_principal, route, allowed_ports, now_ns)` or `h.reject(id)`.
  Admission initiates a nonblocking connection or a reverse OPEN. The loop
  advances it. The decision and subsequent connect each get five seconds.
  An unanswered request is not repeated; expiry or rejection fails just that
  caller (reset or negative SOCKS reply). Only loopback and private Unix
  paths; no DNS or third-machine destination.
- `Progress`: keep driving. `h.live(id)`, `h.connected(id)`, `h.active()` and
  `h.disconnect(id)` track individual clients. Use `(registration, id)` as
  the handle, never the reusable wire slot. `Finished` retires the listener.

On a stream interruption call `h.detach()` and close the old stream.
Reauthenticate before attaching another. Removal, expiry or permanent stop:
close the stream and call `h.stop()` until cleanup is confirmed. `h.close()`
consumes only a stopped registration; otherwise `Some(h)` returns ownership.
Retry failed path cleanup separately; do not report removal prematurely.

One step performs one immediate poll, at most one incoming frame, outgoing
frame and accept, and a bounded round-robin pass over 256 slots. The Linux
process pool for HostPorts limits registrations to 64 and connections to
1,024. Each connected flow has independent credit. Reserve one receive
block per flow plus seven extra for up to 128 flows; allocation is on demand.
No more than 1,920 × 32,767 payload bytes (under 60 MiB) queued for targets,
excluding per-listener frames, allocator overhead, kernel and transport buffers.
At capacity additional OPENs wait for a reservation before `Want`; existing
flows retain their minimum credit. The blocking helper is for standalone
fixtures, not this server pool.

Params: version byte 2, direction byte (reverse = 1), then listener and destination, each a
big-endian u16 port, byte path length and path. A reverse listener replies
with its actual u16 port after acceptance. Payload records use the same header
as commands; byte one of the body identifies one of 256 sockets. Tags 10–15
are OPEN (u16 target port, u8 receive window), READY (u8 receive window),
DATA, CREDIT, FIN and CLOSE. OPEN and READY grant 1–8 blocks. An empty CREDIT
returns one drained block. A nonzero byte grants that many *additional*
blocks, up to 255 total. CLOSE must cross both ways before slot reuse.
FIN closes only one writing half after all queued data reaches the socket.

## Jump API

`forward.jump(mut stream, name, source_port, cancel_fd, on_ready)` accepts
packets from the inner client's prebound loopback port only. Give the reported
relay port to `quic.Client.connect_bound`, keep the trusted leaf for the
**destination**, and check `channel(destination_der)` before sending work.
The host `serve_jump` requires `jump`, an exact configured name and a host-side
numeric UDP endpoint. B relays opaque datagrams (tag 16, 1–32768 bytes), not
keys. The test uses a 1200-byte maximum QUIC payload. B can observe sizes
and timing and can disrupt the connection.

To keep an inner QUIC connection through replacement of the outer stream,
hold `forward.Jump.start(name, source_port)` for the client and
`forward.JumpHost.bind(request, name, target)` on the middle host. Defer
`close()` on each. Keep the same inner socket and C's original pin. Only
after a fresh authenticated outer connection and a successful `opener()`
exchange, call `forward.run_jump(state, mut stream, cancel_fd, on_ready)`.
The host calls `relay.serve(mut stream, request, name, target, cancel_fd)`
with a fresh grant and host-chosen mapping each time. It checks the device,
generation, grant, label and exact numeric endpoint. Discard both handles on
revocation, expiry, cancellation, refusal or inner connection loss.

The jump test asks C for two different markers on different streams of the
same pinned connection, once before and once after an abrupt outer reset.
It checks the original TLS exporter again and refuses a changed C. A separate
test rejects a changed outer grant generation. This does not bypass C's
idle timeout, recover a dead middle host, or prove an advantage in speed.
The optional private OpenSSH control terminates only its own `ssh -J`
relay subprocess. The original C connection exited 255 and a new connection
was needed to deliver the second response. This is a functional contrast
between a replaced UDP carrier and a broken TCP relay, not an identical
outage or a comparison with an expert session manager.

## Tool compatibility and import

`forward.parse_tool(args)` takes arguments after explicit `shh --tool`.
The tail after the alias is shell text, joined once with spaces, not literal
argv. Capture the monotonic start time on entry. `call.dial_deadline(start_ns)`
converts `ConnectTimeout` to an absolute deadline before alias lookup. Zero
or an omitted timeout requests the transport default. Resolve `call.host`
locally. Before dialing, call
`forward.prepare_tool(call, alias, user, port, timeout_seconds, protocol)` with
independently verified pairing details, the timeout in seconds the dial
will enforce through sign-in (0 if none), and `GIT_PROTOCOL` (or `""`).
An unknown account (`""`) cannot match an explicit user. A mismatched port,
timeout, user or unsupported protocol request fails.
Print `.Probe(text)` locally and return. For `.Run(job)`, `job.tty()`
selects ordinary `run_tool` or the tracked terminal entry point. For an
unforced terminal request on non-TTY input, `job.without_tty()` changes
the plan to ordinary exec before dialing. No automatic SSH fallback.
Supports `-t`, `-tt`, `-T`, `-n`, `-l`, `-p`, `-G`, Git's explicit protocol
request and a restricted set of noninteractive `-o` options. All other options
fail closed. The exact passwordless preference list emitted by Ansible
allows `publickey`; SHH authenticates only with its paired device key.

`-C`, `ControlMaster=auto`, its `ControlPath`, and `ControlPersist=60s`
are optional speedups. SHH opens a fresh uncompressed connection and never
uses the control path. With `-v`, `-vv` or `-vvv`, print the nonempty
`call.tool_notice()` to stderr. SHH does not accept master-only modes,
explicit control commands (`-O`, `-S`), alternate routes or another
authentication method in tool mode.

Both `parse_tool` and `prepare_tool` return `ToolError.Unsupported(name)` on
refusal. Print the name on stderr, not the command or option value. The real
tools test uses the Blood tool executable for Ansible, and optionally the
corresponding native fixture with `GIT_SSH_COMMAND="shh --tool"` and
`rsync -s -e "shh --tool"`. Git probes `-G`; no `GIT_SSH_VARIANT` override
is required. The native Git helpers keep their literal-argv entry point.

Call `forward.import_ssh()` **only** on an explicit request. It reads a
regular `~/.ssh/config` owned by the user (no symlinks or hard links), never
opens a key or follows an include and never writes settings. It suggests
literal `Host`, `HostName`, `User`, `Port` (0 means unspecified) and a single
`ProxyJump` alias. Identity-file directives are not imported. Unsupported
matching, shell commands, duplicate names or conflicting fields reject the
whole import. A suggestion supplies no trust or authorization.

### Ansible 2.19.15

Ansible's default `-tt` can use tracked terminal exec where the host provides
the terminal runner and both grants. Set `ssh_executable` to the Blood
tool-mode executable, not an SSH program or an option-stripping wrapper.
Keep this in `ansible.cfg`:

```ini
[ssh_connection]
transfer_method = piped
```

Keep `piped`. The default `smart` profile tries SFTP and SCP first, using
their own executables; those can silently fall back to real SSH. Leave
Ansible's default timeout when the authenticated dial can enforce it. The
development fixture cannot enforce a positive deadline and needs
`ANSIBLE_TIMEOUT=0` for tests; it refuses a positive value before sending
a command. Terminal support alone does not establish support for all
privilege-escalation policies.

The two-pass `lineinfile` play changes the file once. `shell` reports exit
255 as a task failure and writes once with either zero or one SSH retry. In
contrast, stock `raw` treats a genuine exit 255 as unreachable; it wrote once
with zero retries and **twice** with one retry. Leave retries off for raw,
non-idempotent work. The built-in SSH plugin does not consume a typed result
descriptor or assign a stable request ID. Each extra tool invocation is a
new operation and cannot be deduplicated as a retransmission. `check-tools.py`
exercises this limitation; it is not an Ansible plugin.

`shell` only helps when its structured response arrives. After a lost reply,
both `raw` and `shell` can write twice if an outer retry starts a new call.
For a nonrepeatable operation, use the Blood API directly: persist a random
ID and its intended device before submitting once, disable outer retries and
call `status` with that ID after interruption. Never deduplicate by command
text. A termination signal does not undo a write that already happened.
