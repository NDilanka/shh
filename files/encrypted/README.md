# Encrypted file and Git controls (Linux)

**Test only. Never deploy this executable or grant it access to real data.**
Both endpoints run inside one process. Each attempt creates new test keys and
uses the real QUIC handshake and stream pump. The handler uses a fixed fixture
principal after authentication, not an enrollment database. These checks do
not exercise pairing, login, a network outage or a production revocation
registry. Git and rsync go through the ordinary command handler, not SSH.

## Reproduce

Use the [native prerequisites](../../link/handshake/README.md), Python 3,
util-linux, Git and rsync. Run from the repository root as an ordinary user.
Use private Blood stores outside the checkout. The `loopback.py` launcher
requires unprivileged user and network namespaces. It enables only the new
namespace's loopback interface and drops capabilities before running a test.

```sh
make -j2 -f link/handshake/native.mk
blood pkg fetch
blood check files/
blood lint files/
blood test --engine native files/
python3 files/encrypted/loopback.py blood test --engine native link/trial/
blood build files.encrypted.main -o ./build/file-trial
blood build files.git.main -o ./build/git-remote-shh
python3 files/encrypted/loopback.py python3 files/encrypted/parallel.py ./build/file-trial
python3 files/encrypted/loopback.py python3 files/encrypted/endings.py ./build/file-trial
python3 files/encrypted/loopback.py python3 files/encrypted/check.py ./build/file-trial
python3 files/encrypted/loopback.py python3 files/test_copy.py ./build/file-trial --disk --files 12000 --mib 128 --cuts 6
blood build forward.encrypted.main -o ./build/tool-trial
python3 files/encrypted/loopback.py python3 files/test_tools.py --exec-local ./build/tool-trial --helper ./build/git-remote-shh --mib 128
```

The larger copy run needs several GiB and takes minutes. Use the same
`test_copy.py` command with `--files 100000 --mib 1024 --cuts 12` instead.
For Git and rsync the tool-enabled fixture handles `--tool` and literal
`argv` separately. `--exec-local` describes the fixture convention, not the
transport: `tool-trial` uses QUIC, while `forward.local.main` is a socketpair.
A completed fixture requires both the authenticated pump and its worker
to complete. `endings.py` also checks the actual client status separately.
It contrasts clean half-closes with a missing final FIN after an upload
receipt, download commit or command status. For both file cases the test
waits until the old destination is replaced with the complete empty file.
The client must still report failure on reset. A short payload with a clean
FIN must fail without replacing the old file. There is no persisted copy
receipt query: check actual destination bytes and metadata before deciding
what to do after an ambiguous error. Never infer absence from a failed status.

`check.py` exercises `file-trial cp --check SOURCE DEST`, including empty
and nonempty post-placement resets, same-size and truncated destinations,
source and parent replacement, concurrent mutation, stale partial evidence,
loss of read rights, different grant roots and missing or malformed replies.
It measures the entire loopback exchange for an 8 MiB comparison, not just
the application digest, and checks that neither file's timestamps changed.
This fixture is not the paired command dispatcher.

## Why `files.Native` can be shared

`shareable` permits calls on independent workers; it does not make operations
on the same file atomic or give a worker ownership of another worker's handles.

- The hash imports are private. `digest` in `../wire.blood` supplies a
  fresh, writable 32-byte buffer every call, including for empty input. The
  [OpenSSL implementation](https://github.com/openssl/openssl/blob/openssl-3.5.10/crypto/sha/sha1_one.c)
  uses a shared static output only for a null output pointer. The pinned
  build has `OPENSSL_THREADS`. No mutable digest context, random state,
  application cache or output buffer is shared by file workers. Each
  comparison owns its own EVP digest context and frees it on scope exit.
  The process
  must not reconfigure or tear down OpenSSL while jobs are live.
- Linux `getrandom` fills a caller-owned challenge buffer without a shared
  generator in file code. A short fill cannot authorize a handover.
- `readlinkat`, `symlinkat`, `utimensat` and the descriptor extended-attribute
  operations borrow caller-owned paths, buffers and descriptors for the
  duration of a call. They retain no pointers. Linux errno is thread-local.
  `geteuid` reads the process identity; the service never changes credentials,
  the working directory, umask, signal disposition or environment. Keep the
  account and working directory stable. A transfer opens its own directory
  chain, source and stage. Only their owning scopes close them. No task closes
  an integer descriptor borrowed from a sibling.
- The namespace and file contents are still shared. Stage creation uses
  exclusive creation or verified resumption and a nonblocking advisory lock.
  Directory operations pin parents and never follow a child symlink.
  Do not assume isolation from another program running as the same user.

`parallel.py` runs two independent connections in one process. A barrier
requires both nonempty stages to coexist. The first job either completes,
is cancelled mid-file, or loses permission at the last pre-rename check
(after the partial marker is cleared). The second must always succeed with
its own bytes. The old first destination must survive both refusals. The
cancelled copy is resumed through a fresh connection. A post-marker refusal
can leave a complete but unmarked stage requiring manual inspection; it is
not automatically reused or removed. The test removes its own temporary tree.
