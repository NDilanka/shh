# Command streams

**Experiment, not reviewed for security. Test fixtures only.** Linux/glibc,
Blood 0.0.26. From the repository root:

```sh
blood pkg fetch
blood test --engine native forward/
blood check forward/
blood lint forward/
blood build forward.local.main -o ./exec-local
./exec-local argv printf '<%s>\n' 'a b' '' '$(not expanded)'
./exec-local shell 'printf out; printf err >&2; exit 42'
```

`forward/local` is a separate executable package, not part of the `forward`
dependency. A normal consumer declares `Dep { name: "forward", caps:
[.Net, .Process], allow_ffi: true }` plus `Dep { name: "link", caps: [.Net] }`.
No extra workspace grants are needed.

`exec-local` runs both sides over a local `link.pair()`. It does not authenticate,
contact another machine or implement an SSH fallback. The host uses `/bin/sh`
in this fixture. It runs with the caller's user, working directory and a small
environment (PATH, HOME, USER, LOGNAME, SHELL, LANG, LC_ALL).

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
Each payload record has a one-byte tag, unsigned big-endian two-byte length
(0–32768) and that many bytes. Client sends tag 0 stdin, zero length denotes
logical EOF. Host streams nonempty stdout (1) and stderr (2), then exactly one
exit (3, one byte), signal (4, one byte), or spawn failure (5, empty). Keep
the request stream open after logical EOF for cancellation. Host sends FIN
after the result and drains in-flight stdin through client FIN.
