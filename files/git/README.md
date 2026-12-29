# Git and rsync over SHH

**Experimental. Use only a paired loopback test host with throwaway files.**
These jobs need the **exec** right, not just file access. The remote account
must have Git or rsync in its PATH. No SSH keys, SSH daemon or global Git
configuration changes are needed. An interrupted push has an unknown outcome:
check the remote ref before deciding whether to push again.

## Use the command directly

With the paired `shh` command on PATH, Git's scp-style syntax uses one shell
command. The variant `simple` avoids probing SSH-specific options.

```sh
GIT_SSH_VARIANT=simple GIT_SSH_COMMAND=shh git clone box:project.git
GIT_SSH_VARIANT=simple git -C project -c core.sshCommand=shh fetch origin
GIT_SSH_VARIANT=simple git -C project -c core.sshCommand=shh push origin HEAD
rsync -ais -e shh ./data/ box:backup/
```

Do not quote Git's shell command a second time. For rsync use the SSH-style
shell path, not `shh box -- ...`: rsync passes multiple remote words. The
command dispatcher joins them with one space. `-s` protects the remote paths
by sending them over the rsync protocol.

## Use `shh://`

Build `blood build files.git.main -o git-remote-shh` and put it next to the
trusted `shh` executable in an **absolute** directory on PATH. The helper
advertises Git's `connect` capability and replaces itself with `shh alias --
git-upload-pack /path` or `shh alias -- git-receive-pack /path`. It never
builds a command string from the URL.

```sh
git clone shh://box/absolute/path/to/repo.git
git -C repo fetch
git -C repo push origin HEAD
```

The URL supplies a paired alias, not a username, password, host address or
port. Repositories use absolute UTF-8 paths, with percent encoding for reserved
characters. Alias characters are ASCII letters, digits, dot, underscore and
hyphen, starting with a letter or digit. Unsupported Git service requests,
options in the host position and malformed URLs fail closed. This does not
make an SSH-only hosting service understand SHH.

## Check an interrupted push without pushing twice

The same binary offers two optional commands by invocation name. In a fresh
tools directory on PATH alongside the test `shh`, link the names without
replacing any installed command:

```sh
ln -s git-remote-shh git-shh-push
ln -s git-remote-shh shh-sync
git shh-push shh://box/absolute/path/to/repo.git review
```

`git shh-push` resolves HEAD to a commit and prints the exact object ID and
destination branch before making **one** ordinary, non-forced push. A failed
push stays nonzero. After failure it runs one read-only `ls-remote` and says
whether that branch currently points to the pinned commit, points elsewhere,
was not advertised, or could not be checked. If disconnected, repeat only
the read with `git shh-push --check shh://box/absolute/path/to/repo.git review
<object-id>` using the printed ID. A match proves the current tip, **not**
which push set it or whether a hook ran. Only `--check` returns zero for an
observed match without a push acknowledgment.

## Resume a sync and check equal-size changes

```sh
shh-sync ./tree/ box:backup/
shh-sync box:backup/ ./restored/
```

This runs rsync over SHH with checksums, protected arguments, itemized changes,
statistics and a private partial directory. Repeat the command to reuse data
after a drop. The previous complete file stays visible during transfer. Use
only private trees and **reserve `.shh-rsync` for temporary data** in each
directory; rsync excludes this name from the source. It copies regular files,
permissions, modification times, directories and symlinks, without deleting
unrelated entries. Checking contents costs extra reads. These are rsync
features, not a new delta algorithm: an expert using the same options on
another transport can get the same behavior. Use `rsync -e shh` directly for
other layouts and options.

## Reproduce the local checks

From the checkout root with Blood 0.0.26, Python 3, Git and rsync installed.
The `forward` fixture supplies the ordinary command stream. The driver creates
its own temporary home and a test-only dispatcher for the `box` alias. It
copies a public commit from the checkout into a private bare repository,
pushes a large random blob under a tag, then checks the remote blob, the
checkout, all mirror refs and the resulting files after three rsync runs.
It then withholds the final receive-pack reply after updating a real ref,
counts receive-pack starts and independently checks the remote ref. It
interrupts an upload in progress, reports sender bytes after restart and
checks for repair of a same-size, same-time corruption, comparing default
rsync, `shh-sync` and manually matched rsync options. These fault injections
are local controls only.

```sh
blood pkg fetch
blood test --engine native files/git/
blood check files/git/
blood lint files/git/
blood build files.git.main -o ./git-remote-shh
blood build forward.fixture.main -o ./exec-local
python3 files/test_tools.py --exec-local ./exec-local --helper ./git-remote-shh --mib 128
```

For the encrypted test, the paired alias must refer to the **same local
machine and user**, with access to the throwaway test directory by absolute
path. Run the same driver with `--shh /absolute/path/to/shh --alias box`
instead of `--exec-local ./exec-local`. Use only test credentials configured
independently of the driver's temporary HOME.
