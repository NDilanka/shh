# Commands, forwarding and jumps

**Experiment, not reviewed for security. Test fixtures only.** Linux/glibc,
Blood 0.0.26. From the repository root:

```sh
make -j2 -f cli/native.mk
blood pkg fetch
blood test --engine native forward/
blood check forward/
blood lint forward/
blood build forward.fixture.main -o ./exec-local
blood build forward.ssh_fixture.main -o ./tool-local
blood build jump_lab.main -o ./jump-lab
./exec-local argv printf '<%s>\n' 'a b' '' '$(not expanded)'
./exec-local shell 'printf out; printf err >&2; exit 42'
```

`exec-local` runs both sides over a local `link.pair()`. It does not authenticate,
contact another machine or implement an SSH fallback. The host uses `/bin/sh`
in this fixture. It runs with the caller's user, working directory and a small
environment (PATH, HOME, USER, LOGNAME, SHELL, LANG, LC_ALL).

## Reproduce the checks

Use a disposable Linux host with Python 3.13, OpenSSH 10, Git, rsync,
Ansible Core 2.19, `libnss-wrapper`, OpenSSL, util-linux and iproute2.
Run as an ordinary user. The last two commands require user namespaces.
They bring up only the isolated namespace's own loopback.

```sh
python3 forward/check-exec.py ./exec-local --large
python3 forward/check-tools.py ./tool-local
python3 forward/check-ssh.py ./exec-local /usr/lib/x86_64-linux-gnu/libnss_wrapper.so
unshare -Urn sh -c 'ip link set lo up && python3 forward/check-ports.py ./exec-local'
unshare -Urn sh -c 'ip link set lo up && python3 forward/check-jump.py ./jump-lab ./exec-local'
```

The private sshd test uses its own synthetic account, host key, known hosts,
config and port. The other tests require no SSH connection. The jump test runs
a pinned inner QUIC client and server, but the **outer** stream is a local pair.
It is a transport fixture, not a paired device or an independent security test.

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

Params: direction byte (reverse = 1), then listener and destination, each a
big-endian u16 port, byte path length and path. A reverse listener replies
with its actual u16 port after acceptance. Payload records use the same header
as commands; byte one of the body identifies one of 256 sockets. Tags 10–15
are OPEN (u16 target port), READY, DATA, CREDIT, FIN and CLOSE. One credit per
direction bounds outstanding data; drain before crediting. CLOSE must cross
both ways before slot reuse. FIN closes only one writing half.

## Jump API

`forward.jump(mut stream, name, source_port, cancel_fd, on_ready)` accepts
packets from the inner client's prebound loopback port only. Give the reported
relay port to `quic.Client.connect_bound`, keep the trusted leaf for the
**destination**, and check `channel(destination_der)` before sending work.
The host `serve_jump` requires `jump`, an exact configured name and a host-side
numeric UDP endpoint. B relays opaque datagrams (tag 16, 1–32768 bytes), not
keys. The test uses a 1200-byte maximum QUIC payload. B can observe sizes
and timing and can disrupt the connection.

## Tool compatibility and import

`forward.compatibility(args)` parses a separate SSH-tool invocation. Validate
the requested user and port against the paired alias, honor the connection
timeout, and handle `-G` locally **before** calling `forward.tool`. No automatic
SSH fallback. Supports `-T`, `-n`, `-l`, `-p`, `-G`, Git's explicit protocol
request and a restricted set of noninteractive `-o` options. All other options
fail closed. The Ansible test sets `ssh_args = -T`, `pipelining = True`,
`usetty = False` and `transfer_method = piped` rather than asking for SSH
control sockets, compression or a PTY. The local test alias is `fixture`.

Call `forward.import_ssh()` **only** on an explicit request. It reads a
regular owner-only-source `~/.ssh/config` (no symlinks or hard links), never
opens a key or follows an include and never writes settings. It suggests
literal `Host`, `HostName`, `User`, `Port` (0 means unspecified) and a single
`ProxyJump` alias. Identity-file directives are not imported. Unsupported
matching, shell commands, duplicate names or conflicting fields reject the
whole import. A suggestion supplies no trust or authorization.
