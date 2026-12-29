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
  `files.serve` and bind `Grant.check` to the live generation.
- File version 1 operations 3 and 4 check a download or upload respectively.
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
- Dispatch `files.serve(mut stream, request, .None)` with `files.Native`,
  `std.os.Libc`, `std.sys.Net` and an implementation of `files.Grant` bound
  to that verified request, direction and generation. `root` must look up
  the owner's absolute, trusted directory, never a path from the wire.
  `check` must refuse a revoked or superseded grant, including just before
  publication. Never install the fixture grant in a daemon.
- File params are `01`, direction (`01` upload, `02` download), then 1–4096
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
