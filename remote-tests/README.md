# Independent remote controls

**Experiment only. Not reviewed for security. Do not use on real machines.**

Check whether the judge catches a faulty result. These are unscored functional
controls, **not** replacement scores, a security review or a latency benchmark.
No SSH or SHH installation is needed for this first command. Run from
`remote-tests/` on Linux with Python 3.11+:

```sh
python3 probe.py --log /tmp/controls.jsonl
python3 -B -m unittest -v test_probe
```

The runner launches real local child processes. A correct command and copy
must pass. The judge must flag a missing stdout byte, two actual executions,
the wrong exit status, a zero-exit “copied” with no destination, and a short
destination. The control passes only if the observed fault exactly matches the
planted one. The command ledger, not the last response, counts invocations.

## Private OpenSSH controls

Requires **a disposable Linux VM** with Debian-style paths, Python 3.12+,
`pyte` 0.8.2, `wcwidth`, util-linux, iproute2, OpenSSH client/server, tmux,
Mosh, rsync and permission to create private mount, network and PID namespaces.
Review `sandbox.py` before running it: namespace setup and private sshd launch
require root; all probes and remote work run as an unprivileged synthetic user.

```sh
sudo unshare --mount --propagation private --pid --fork --mount-proc --net \
  /usr/bin/python3 -I "$PWD/sandbox.py" --sweep-status >> /tmp/rivals.jsonl
```

The isolated child requires only a down loopback interface before setup. It
creates disposable account files and homes, keys, pinned known hosts, a
loopback sshd on a system-selected port, and private log directories. PID
namespace exit tears down the fixture. The script does not use a system
daemon or real user keys. `--tools ssh tmux` selects a subset. Without
`--sweep-status` it skips the exhaustive 0–255 exit check. When dependencies
are locally extracted rather than system packages, pass absolute paths:

- `--packages PREFIX` for Debian amd64 `tmux`, `rsync`,
  `libevent-core-2.1-7t64`, `libjemalloc2`, `libpopt0` unpacked under PREFIX.
- `--python-libs DIR` for `pyte` and `wcwidth` packages installed under DIR.

## What this checks

- SSH: a remote program reads binary stdin to EOF, writes distinct binary
  stdout and stderr including its argument vector, returns an assigned status,
  and appends exactly one marker. Both explicit argument and shell-string
  forms run. OpenSSH's string transport gets a correctly quoted command.
- SSH, SSH with tmux, Mosh: run a real PTY, verify a fresh answer on a rendered
  screen, independently check the remote PTY size, and check local terminal
  modes on exit. The tmux status row is disabled to match the usable area.
- SCP, SFTP and rsync: a zero-length and a binary file in each direction,
  matching bytes at the destination and an exit status of zero. No progress
  message can stand in for the resulting file.

Each trial appends a `started` record and a `passed`, `failed` or `stopped`
record. An unmatched start is also incomplete. Keep all records, including
failed setups. Do not publish private fixture files, keys or invitations.

`probe.py --fixture FILE --log LOG` is for the independent lab runner only.
The trusted JSON file supplies command argument arrays, `jobs`, `host`,
local and remote program paths with expected SHA-256s, a private fixture seed,
and a shared synthetic `scratch` directory for independent inspection. Both
ends use the same test filesystem, so this is not a two-machine result.
The SHH adapter is only a command mapping until a pinned build and isolated
SSH-free environment are supplied. Its executable check is a guard, not proof
of that isolation. Do not run SHH in the OpenSSH sandbox. No pairing, rights,
roaming, forwarding, Windows, large-load or scored timing result follows from
these controls.
