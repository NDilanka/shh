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
