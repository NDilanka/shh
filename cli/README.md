# `shh` and `shhd` on Linux

**Experiment. Not reviewed for security. Do not use on real machines.** This is a command preview. Help, argument checks, local refusal messages and the result descriptor work. No device store, invitation reader or network handler is connected yet. All remote work fails closed. The separate [QUIC test](../link/handshake/README.md) is not a login.

## Try the preview

Use [Blood 0.0.26](../README.md#try-the-static-preview) on Debian 13 x86-64, Clang 19, LLD 19 (including `wasm-ld`), GCC, Perl, make, pkg-config, curl, tar, Python 3 and OpenSSL development headers. Give Blood empty private `BLOOD_DB` and `BLOOD_CACHE_DIR` directories outside the checkout. Run from a fresh checkout:

```sh
export PATH="/usr/lib/llvm-19/bin:$PATH" BLOOD_CC=/usr/bin/clang-19
make -j2 -f link/handshake/native.mk
bash cli/check.sh
./build/shh --help
./build/shh mybox
```

The last line returns 255: **mybox is not paired. Nothing ran.** Check the name or use `shh pair mybox` with a pairing build. `shh` never treats a typo as a network address, falls back to SSH, or changes any SSH files. Build outputs stay in `build/`. Do not replace an installed `shh`; if the name is taken, use the explicit path.

## Command design, not available for login yet

Start `shhd --listen IP:PORT` as the ordinary account you want to use, in a disposable private network. On its trusted console, run `shhd invite --allow terminal,attach.read,attach.write`. Copy the whole invitation privately. On the other machine run `shh pair mybox` and paste at the hidden prompt. Never paste an invitation into a command line. It expires in five minutes, on first use or on daemon restart. There is no password or host-key question. An existing name must not be silently replaced.

| What you want | Command |
|---|---|
| Open a new login shell | `shh mybox` |
| See terminals or return to one | `shh list mybox` or `shh attach mybox ID` |
| Pass arguments literally | `shh mybox -- printf '%s\n' 'a b'` |
| Ask the account shell to interpret a pipeline | `shh mybox 'sort notes \| uniq'` |
| Copy up or down | `shh cp notes mybox:notes` or `shh cp mybox:notes ./received` |
| Keep a loopback listener without a shell | `shh -N -L 8080:127.0.0.1:8000 mybox` |
| See devices or remove one, on the host console only | `shhd devices` or `shhd remove DEVICE_ID` |

Rights are explicit and independent. For the isolated test use `--allow terminal,attach.read,attach.write,exec,file.read,file.write,forward.local` with `--root /home/test/share` and `--target 127.0.0.1:PORT`. An unrestricted command or terminal means control of the account. Copy paths are relative to the granted root; prefix local names containing `:` with `./`. On terminal connect, display detached work with its ID, or `state unknown` when the registered worker does not answer. Never create a replacement automatically. Reconnect a listener for **new** requests only; a broken transfer is not a success.

Manual setup budget, not measured: one install per machine, start the host, issue one invitation, copy it, switch devices once, run pair, paste at one hidden prompt, open the terminal, enter a verification command. That is ten actions including the switch and prompt response, seven from running unpaired endpoints. No extra confirmation or configuration edit. A script can feed the invitation on private stdin instead of typing it.

## Results for scripts

```sh
shh --result-fd 3 --request "$id" mybox -- program arg 3>result.json
shh status mybox "$id"
```

Use a fresh 32-character lowercase hexadecimal request ID. If omitted, SHH generates it. Supply it yourself to query even after losing the client. `--result-fd` takes a separate, open, writable local descriptor numbered 3 or higher. Reserve it before connecting and close it on exec. Do not combine this descriptor with command output. The result is one JSON line; `status` prints the same format to stdout and never launches work. Only `connection` can be observed in this preview.

| JSON fields after `id` | Meaning |
|---|---|
| `"state":"exit","code":255` | Remote exit, including 255. Propagate every code exactly. |
| `"state":"signal","signal":15` | Killed by signal 15. Process status 143. |
| `"state":"connection"` | No submission on this attempt. A failed query says nothing about an earlier submission. |
| `"state":"refused"` or `"state":"not_started"` | Access refused or launch failed. Check rights or the program. |
| `"state":"running"` or `"state":"unknown"` | No final answer. Check status again, never replay the command. |

SHH errors return 255 with a diagnostic on stderr, never fake program output. After submission, a lost reply, partial JSON or failed result write is **unknown**. Query the original ID; do not retry based on a missing result. Removal is not complete until owned workers and listeners stop and the removed device loses its attachments.

## Private integration test

`python3 cli/end_to_end.py --check-isolation` checks the harness only. `python3 cli/end_to_end.py` requires the completed binaries and currently stops at the unavailable host. Requires Linux, Python 3.12+, `ip`, `unshare`, `setpriv`, `bwrap`, `ldd` and unprivileged user namespaces. Run as a non-root user. The harness confines both programs to private filesystems and PID namespaces with no SSH tools, and joins two private network namespaces with a single virtual cable. It uses no existing accounts, keys or configuration. This is a builder check, not an independent score.
