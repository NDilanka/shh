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

## Check an uncertain regular-file copy

`shh cp --check SOURCE DEST` compares current **contents** once. It never
copies, resumes, deletes or automatically repeats anything. A late missing
FIN can return 255 after a complete file was installed. There is no durable
per-attempt receipt: neither a match nor a difference proves what that
attempt did.

| Result | Exit | Meaning |
|---|---:|---|
| `content matches now` | 0 | Both current SHA-256 digests agree. |
| `content differs now` | 1 | Stable, readable files have different bytes. |
| Source or destination changed | 255 | An input moved or changed during the scan, or the source conflicts with a marked partial. |
| No permission, unreachable, or inconclusive | 255 | No reliable comparison. Do not retry the copy automatically. |

This mode checks one regular file of up to 16 GiB on each side. As in a
copy, an existing destination directory selects the source basename. Trees,
symlinks, special files, missing inputs and unsupported partials cannot
produce a match. It does not compare permissions or timestamps between
endpoints. A normal completed copy retains no version record. When a
destination still has a marked partial, the verifier checks its recorded
source version or batch digest too. That marker can rule out a match but
cannot identify a writer or certify completion.

Both files must be readable. Linux `O_NOATIME` avoids changing access times,
and can refuse a file the caller can read but does not own. A download check
requires `file.read`. An upload check needs **both** existing `file.read`
and `file.write`, and the two owner-selected roots must be identical.
The host refuses mismatched roots before resolving the selected path.
Verification never requests or installs a grant.

- CLI boundary: call `files.parse` as for copying, then
  `files.check(plan, mut stream)` on an authenticated **unopened** blocking
  stream. It needs `files.Native`, `std.os.Libc` and `std.sys.Net`; the
  caller closes the stream. Display `result.message()` and return
  `result.status()`. A failure to connect before invocation is
  `files.Verification.Unreachable`. Dispatch through the existing
  `files.serve_guarded` and bind `Grant.check` to the live generation.
  Comparison dispatch returns before writer admission, with no stage lock.
- File version 2 operations 3 and 4 check a download or upload respectively.
  The client sends a one-byte basename length (zero for a download), then
  the name if present. Both sides stream SHA-256 using 256 KiB blocks,
  recheck descriptor and path identity, and require a complete reply and
  FIN. A successful response is status 0, the remote 32-byte digest, one
  token-length byte and an optional 32-byte source-version or partial token.
  Error replies contain just a status (1 denied, 2 changed, 3 inconclusive).
  No file content is sent. The comparison is not an atomic snapshot and
  uses the connection's ordinary timeouts.

See the [encrypted controls](encrypted/README.md) to exercise the API and
its `cp --check` test dispatcher independently of the paired CLI build.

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

## Windows client integration

The CLI still refuses Windows `cp` and `cp --check`. The file package offers
`parse_windows` and `run_windows` for a future paired regular-file copy on
local, case-insensitive NTFS. The Windows CLI must use `parse_windows` for
alias selection and pass that same plan to `params` and `run_windows`.
Drive-absolute `C:\work\file` and `C:/work/file` are local. Drive-relative
paths and one-letter drive-shaped aliases such as `C:`, as well as UNC,
device and verbatim paths, are refused. The local provider owns validation
of actual Windows names and filesystem objects.

After an authenticated stream has accepted the `file` opener, call
`run_windows(plan, login.der, mut stream)` with the pinned certificate DER
from the login used to authenticate this stream. `run_windows` never takes
the pin from the file stream. With a pin it binds the download stage to
that host and the exact remote operand from `params`; the alias and
network address are not part of the binding. The provider also checks the
source version and local destination, and the file layer verifies every
reused block. The binding is not specific to a grant generation: the host
must still authorize the current operation before any stage may be adopted.
Pass an empty pin only for clean-only copies; the provider then refuses any
existing stage. It reports `LocalPartial { path }` with the exact partial
path when it cannot adopt a leftover. Do not retry or remove the leftover
automatically.

The per-attempt `LocalFile` layer owns each pinned path, source and stage
through its local cookie. Construct the sealed values through `local_path`,
`local_source` and `local_stage`. The descriptor constructors consume the
open file and close it on error. The provider must release any separate
guards or cookie entries on failure. On a normal close, consume the wrapper
with `LocalPath.into_cookie`, `LocalSource.into_parts` or
`LocalStage.into_parts` and release the resources returned. The constructors
check the portable source header and regular-file lengths, but not Windows
name validity, guard ownership, locks, identity or resume evidence. The
provider validates those and validates metadata before acquiring a stage.
The files layer verifies the payload and requires source `COMMIT` and FIN
before calling `publish`. The provider must retain all guards through one
replace and distinguish a known pre-replace refusal from `.Unknown`. The
file layer never retries replacement. A successful file flush on Windows
does not prove persistence of the new directory entry after power loss.
There is no Windows tree copy, destination takeover or prior-target block
reuse through this interface. Native Windows-to-Linux and Linux-to-Windows
paired tests are required before enabling the CLI.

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
