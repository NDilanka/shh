# File streams

**Experiment. Not reviewed for security. Use only disposable test directories.**
Linux, Blood 0.0.26, OpenSSL 3 development files and a target filesystem with
`user.*` extended attributes. No network listener, SSH fallback or sign-in in
the local test adapter.

## Try it

Run from the repository root with a private `BLOOD_DB` and `BLOOD_CACHE_DIR`
outside the checkout. The `files.local` program runs both endpoints over the
shared Unix socket pair. `box:` is a test alias rooted at `./host/` only.

```sh
blood pkg fetch
blood test --engine native files/
blood check files/
blood lint files/
blood build files.local.main -o ./copy-local
mkdir -p host
./copy-local README.md box:example
./copy-local box:example received
cmp README.md received
python3 files/test_copy.py ./copy-local --disk
python3 files/test_download.py ./copy-local
python3 files/test_copy.py ./copy-local --files 100000 --mib 1024 --cuts 12
```

The Python driver is an external test oracle, not part of the command. Run
without root. `--disk` needs unprivileged user and mount namespaces and a
private tmpfs mount. The larger run takes minutes and needs several GiB free.
It kills both endpoints at seeded offsets, damages the partial, invokes the
same copy, then compares every byte. It also checks changed sources,
concurrent writes, permission failures and attempts to redirect a copy.

## Contract

- Parse the two raw operands with `files.parse`. Exactly one must start
  `alias:`; prefix a local name containing a colon with `./`. Resolve the
  returned `alias` through the paired host store. Open kind `file` with
  `files.params(plan)`. Only after acceptance call `files.run(mut plan, mut
  stream)`. On loss the outcome may be unknown. Invoke the same copy again
  to resume, with fresh authorization; never assume a lost receipt means no
  file was installed.
- A daemon must dispatch `files.serve_guarded(mut stream, request, .None,
  writers, attempt)` with `files.Handover`, `files.Native`,
  `std.os.Libc`, `std.sys.Net` and an implementation of `files.Grant` bound
  to that verified request, direction and generation. `root` must look up
  the owner's absolute, trusted directory, never a path from the wire.
  `check` must refuse a revoked or superseded grant, including just before
  publication. Never install the fixture grant in a daemon. `files.serve`
  uses a private gate for single-request test fixtures only; **never use it
  in the daemon for a request that could write**.
- File params are `02`, direction (`01` upload, `02` download), then 1–4096
  raw path bytes relative to the granted directory. No absolute remote
  paths, `..` or intermediate symlinks. `box:` as destination selects the
  root directory. A directory is copied recursively to the named directory
  itself, merging without deleting unrelated names. A file sent to an
  existing directory keeps its name. For directory copies into `.` the
  source name is retained. Name the source explicitly, not `.`.
- Preserve regular bytes, directory structure, permission bits `0777` and
  modification times (nanoseconds where supported). Never transfer set-id
  bits, owners, ACLs, extra attributes or hard-link relationships. Copy
  relative symlinks with no parent components as links, never follow them.
  Refuse special files, type conflicts and replacing different symlinks.
  Paths stay bytes on Linux. Windows cannot represent invalid UTF-8, reserved
  device names, trailing dots/spaces or characters such as `\`, `:` or `*`;
  a Windows endpoint must refuse incompatible names, never substitute them.
- Stage a regular file beside its destination as `.shh-part-` followed by the
  SHA-256 of the leaf name. A marked partial is private to the receiving
  account. A changed source version, an unmarked collision, a hard link or
  an active writer stops the copy. Inspect and move aside stale partials
  before deliberately starting over. Never remove an unknown collision.
  A competing single-file download returns `files.Error.LocalInUse` before
  writing. Display `files.message` and exit 255, without an additional
  unknown-result warning. A running or stalled local writer keeps the lock.
  Let it finish or stop it yourself, then repeat the command to resume.
  Verify every content block, flush each file, atomically rename, then flush
  the parent directory before acknowledging. Publication is per file, **not**
  a transaction over the tree. A failure after rename can leave a complete
  new file. Use a private destination: a same-account process with arbitrary
  filesystem access is not isolated by the copy protocol.
- Limits: 64 levels under the root, one million entries, 1 TiB per file,
  4 TiB logical total, 255 bytes per component. Send SHA-256 hashes over
  256 KiB blocks in windows of at most 64 blocks. A one-byte-per-block
  reply requests missing bytes only. Rehash both existing and interrupted
  data; skip all-zero blocks on fresh storage. No general compression.
  Files up to 64 KiB within directories are batched in groups of at most
  256. The sender checks path identity, size and nanosecond mtime/ctime
  before the commit record. A directory scan is not a filesystem snapshot.

## Restarting a single regular upload

The daemon lends one `let writers = files.Writers.new()` to all handlers
and to the network loop. Call `writers.close()` after they exit. Supply
`files.Attempt { connection, stream, handler }` from the transport; the
handler ID must be nonzero and never reused in this daemon. The loop
adapter, not file code, owns authentication, freshness and cancellation.

- Version 2 changes both endpoints. Refuse an older opener with 426, before
  any writes. A newer client refused by an old host may see 403 instead:
  report denied access or incompatible version. Never fall back to writing.
- After a top-level regular upload header, the sender supplies its 32-byte
  source token followed by SHA-256 of the raw source path. Every top-level
  upload waits for `READY` (8) before sending hashes, data, or tree entries.
  `IN_USE` (10) is a definite
  no-write refusal, `CHANGED` (7) signals a mismatch. Show `files.message`
  for `Error.InUse` or `Error.Changed`, exit 255, without a second unknown
  message. A lost final receipt remains unknown.
- A competitor for the same pinned parent and raw leaf needs the same
  current device, grant generation, root, paths, source version and previous
  destination. During the 15 s bound the receiver sends `WAITING` (9) plus
  a fresh 16-byte challenge approximately once a second. Only an exact echo
  allows a call to `files.Handover.cancel_if_silent(request)`. The client
  reports the wait once on stderr. A silent claimant cannot take over.
- The network loop drains pending input, validates the exact handles and
  requires fresh claimant RX (at most 2 s old). Return `.Active` immediately
  if the old connection has not been silent for `request.quiet_ns` (12 s).
  `request.expires_ns` is set once on the same monotonic clock (15 s from
  reservation). Return `.Unconfirmed` at the earlier of that deadline or
  2 s after the claimant's last confirmation, without fencing.
  Otherwise call `files.fence(writers, request)` before interrupting the
  exact old stream. A false result forbids cancellation. `Committing` wins
  against fencing; only one competing handler can reserve a handover.
- For a reserved worker slot dispatch `files.serve_guarded_mode(mut stream,
  request, access, writers, attempt, .ConflictOnly)`. It cannot start a new
  upload or accept a folder. A non-upload is refused with 429; an ineligible
  upload returns `NOT_ADMITTED` (11), `Error.NotAdmitted`, exit 255 with
  `Busy. Nothing started.` The successor uses normal job capacity after the
  old handler exits.
- Return `.Stopped` only after that handler has fully exited within
  `request.drain_ns` (2 s). Return `.Unconfirmed` on uncertainty. Only a
  fenced and confirmed stop may be reported to the old client as superseded.
  Send it as authenticated RESET_STREAM code `files.SUPERSEDED_RESET`
  (`0x53484801`) for that exact file stream. On the client pass the validated
  code to `files.copy_reset_error`; only `Error.Superseded` carries the
  definite outcome. It did not publish the destination.
  If undeliverable, that client reports an unconfirmed outcome. The
  successor still needs the kernel lock and must recheck the stage identity,
  `user.shh.upload` ownership tag, source marker and every reused block.
  No durable fence survives a daemon crash.

Silence alone never cancels a job. Two lost keepalives may make a live but
idle client look silent when another eligible client asks to take over.
A client killed after its last challenge reply may still displace the old
attempt. Neither case allows two writers or revokes the final commit gate.
The tests in `handover_tests.blood` use real file streams with a test loop
adapter, not paired QUIC. Download handover between live local processes is
not implemented here.
