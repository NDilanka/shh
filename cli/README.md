# `shh` and `shhd` on Linux

**Experiment. Not reviewed for security. Do not use on real machines.** Use disposable accounts and data on closed test networks only. This trial uses [QUIC](../link/handshake/README.md), not SSH. Remote commands and terminals control the account. This is not a Windows login client.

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

## Bring one SSH name over (Linux)

Run `shh import` to list names from `~/.ssh/config`. This changes nothing. Run `shh import NAME` to save one hint in `~/.shh-imports`. It cannot replace a hint and does not pair the name. SHH does not read included files, keys, or the system SSH settings. It refuses symbolic links and unsafe or foreign-owned settings. It names ignored settings, such as `IdentityFile` and `ServerAliveInterval`, without opening their files. Host patterns and negations apply in file order. The first matching value wins for an address, user or port. `Match all` is supported; other `Match` rules can make the target uncertain. An active `Include`, `ProxyJump`, `ProxyCommand`, hostname expansion or an unknown setting can make a name unavailable. SHH does not try a different target instead.

Run `shh pair NAME` with an invitation from the intended host. The address must match the imported IP. If the hint is a name rather than an IP, SHH shows both the name and the invitation's IP without looking up the name. Check both on the host. Only if they refer to the same machine, use `shh pair NAME --confirm-address IP`. The invitation supplies the SHH port; the SSH port is only for reference. SHH signs in as the account running SHH on the host. The invitation does not say which account that is, so check the account on the host. After pairing, only the saved pairing decides where to connect. Editing SSH settings cannot change it.

## Pair for a specific job

Start `shhd --listen 127.0.0.1:0` as an ordinary account in a disposable environment. In another trusted console on the host run `shhd invite --allow exec`. Copy the whole invitation privately. On the client run `shh pair mybox` and paste at the hidden prompt. Never paste an invitation into a command line. It expires in five minutes, on first use or on daemon restart. There is no password or host-key question. An existing name cannot be replaced. If pairing was interrupted, check `shhd devices` before requesting another invitation.

The default client bind address is loopback. Inside a closed private network, specify the host's address in `--listen` and set `SHH_BIND` to the client's own private address. Neither end accepts a wildcard. Keep the same host port across restarts. The client stores aliases in `$HOME/.shh`, the server stores records in `$HOME/.shhd`. Both must be private (0700), below trusted directories. `shhd` takes a nonblocking exclusive OS lock on `shhd.lock` there before startup and holds it for its lifetime. Never delete or replace the lock file. A second start is refused before it can invalidate invitations.

For a terminal, keep `shh-term-worker` beside `shhd` and include `terminal,attach.read,attach.write` in the invitation. For the full test below, create a private directory `/home/test/share` first. Issue one invitation with the following options **instead** of the commands-only invitation. Use a private host console and do not log its output.

```sh
shhd invite --allow terminal,attach.read,attach.write,exec,file.read,file.write,forward.local \
  --root /home/test/share --target 8080:127.0.0.1:8000
```

| What you want | Command |
|---|---|
| Open a new login shell | `shh mybox` |
| See terminals or return to one | `shh list mybox` or `shh attach mybox ID` |
| Pass arguments literally | `shh mybox -- printf '%s\n' 'a b'` |
| Ask the account shell to interpret a pipeline | `shh mybox 'sort notes \| uniq'` |
| Copy up or down | `shh cp notes mybox:notes` or `shh cp mybox:notes ./received` |
| Compare current file contents without copying | `shh cp --check notes mybox:notes` |
| Keep a loopback listener without a shell | `shh -N -L 8080:127.0.0.1:8000 mybox` |
| See devices or remove one, on the host console only | `shhd devices` or `shhd remove DEVICE_ID` |

Grant only the rights you need. `exec` and `terminal` are not confined to `--root`. For a download-only device use `--allow file.read --root /home/test/share`. Remote paths are relative to the granted root. Prefix local names containing `:` with `./`. A lost copy confirmation does not mean the destination is missing. Compare both ends before taking another action.

`cp --check` returns 0 when current regular-file contents match, 1 when they differ, and 255 when the comparison cannot determine either. It does not resume a copy or create a missing destination. An upload comparison needs both file rights at the same root; a download comparison needs read access. This is not a receipt for a past copy, a check of file metadata or a directory comparison. See [the file comparison limits](../files/README.md#check-an-uncertain-regular-file-copy).

A plain `shh mybox` **starts a new shell**. Check `shh list mybox` first if you lost your terminal. Attach using the same paired device and ID. Disconnecting does not end a job. Do not count on workers surviving service restart, logout or reboot. An automatic address change requires one suitable replacement address. Set `SHH_BIND` again for new clients after moving. Test a recovered listener with a **new** request, not by resending interrupted bytes.

## Terminal cleanup

`shh list mybox` reports `exited` when a matching durable stop record lets it retire the registration. `state unknown` means the worker did not answer and cleanup is not proved. A missing socket, a process exit, a reboot or an old worker without a receipt cannot establish that the worker and its jobs are gone. A worker ID is never reused. Keep the whole host state together, including the empty files in `terminal-ids`.

On the host, `shhd remove DEVICE_ID` revokes access first. It returns 255 if cleanup cannot be confirmed. Check `shhd devices` for `cleanup pending` and affected terminal IDs. **A process may still be running.** The daemon retries cleanup, including before binding on restart. A valid but unconfirmed registration stays blocked for the removed device and unrelated devices cannot attach to it. Other authorized devices can still do their own work. Corrupt or unreadable registration data prevents startup.

Never delete registrations, locks or receipts to clear a warning. Isolate the disposable environment and verify the remaining work locally. These records track cleanup under a trusted account. They cannot protect against code that already controls that account.

Manual setup budget, not measured: one install per machine, start the host, issue one invitation, copy it, switch devices once, run pair, paste at one hidden prompt, open the terminal, enter a verification command. That is ten actions including the switch and prompt response, seven from running unpaired endpoints. No extra confirmation or configuration edit. A script can feed the invitation on private stdin instead of typing it.

## Results for scripts

```sh
shh --result-fd 3 --request "$id" mybox -- program arg 3>result.json
shh status mybox "$id"
```

Use a fresh 32-character lowercase hexadecimal request ID. If omitted, SHH generates it. Supply it yourself to query even after losing the client. `--result-fd` takes a separate, open, writable local descriptor numbered 3 or higher. SHH checks it before connecting and sets close-on-exec. Do not combine it with command output. The result is one JSON line; `status` prints the same format to stdout and never launches work. The descriptor example is for Linux, not Windows `cmd.exe`.

| JSON fields after `id` | Meaning |
|---|---|
| `"state":"exit","code":255` | Remote exit, including 255. Propagate every code exactly. |
| `"state":"signal","signal":15` | Killed by signal 15. Process status 143. |
| `"state":"connection"` | No submission on this attempt. A failed query says nothing about an earlier submission. |
| `"state":"busy"` | Host refused this attempt before acceptance. Retry only with the same request ID. It says nothing about a previous attempt. |
| `"state":"refused"` or `"state":"not_started"` | Access refused or launch failed. Check rights or the program. |
| `"state":"running"` or `"state":"unknown"` | No final answer. Check status again, never replay the command. |

SHH errors return 255 with a diagnostic on stderr, never fake program output. After submission, a lost reply, partial JSON or failed result write is **unknown**. Query the original ID; do not retry based on a missing result. Removal is not complete until owned workers and listeners stop and the removed device loses its attachments.

`shhd --listen IP:PORT --claim-limit N` sets the host-wide command record limit (default 4096, maximum 65536), including abandoned requests and other devices. At capacity, new commands are refused. Status queries still work. Check the records in `$HOME/.shhd/commands` on the host. Once safe to interrupt active work, restart with the same home and port and a higher limit. **Do not delete, rotate or truncate records.** Repeating a command with a fresh ID may repeat its effects.

## Concurrent work

One paired device can run up to 32 regular jobs, and a host can admit up to 96. This includes active command, terminal attachment and copy handlers. A detached terminal worker does not occupy a handler. The oldest 16 devices have two protected places each, including devices whose removal is still pending. The other places are shared. `shhd devices` identifies devices using only the shared pool. Status, terminal list, forward setup, and matching upload handover use separately bounded paths.

A confirmed busy result means this attempt did not start. No queue will run it later. If a refusal did not arrive, that is not proof of no effect. Use the same command request ID and look up its status. A copy does not retry automatically. A replacement upload must be an explicit, matching restart. It cannot inherit a partial until the receiver confirms that the older writer has stopped.

An authenticated identity-store busy reply occurs before a work stream starts. SHH retries only that sign-in reply, at most twice. If it is still busy, try the operation again later. A pairing that stops on this reply does not spend the invitation, although the original alias remains reserved. Use the same still-valid invitation with a different name. Do not remove the reserved record to make an uncertain pairing look new.

An active download holds a local lock. A second download to that file exits 255 without writing to it. Let the original finish or stop it deliberately before retrying. The guarded upload and download protocol requires compatible versions at both ends.

A device may keep up to 32 loopback listeners and the daemon up to 64. An idle listener does not hold a handler. The host allows at most 256 forwarded connections, and no single device can occupy more than 128. This preview still grants **one forwarding target per device**; it does not grant a range of remote ports.

## Private integration test

Run as an ordinary user after building. Requires Linux, Python 3.12+, `ip`, `unshare`, `setpriv`, `flock`, `bwrap`, `ldd` and unprivileged user namespaces. The harness creates private filesystems and PID namespaces with no SSH tools and joins two private network namespaces with a single virtual cable. It uses disposable homes and keys.

```sh
python3 cli/end_to_end.py --check-isolation
python3 cli/end_to_end.py --commands-only
python3 cli/end_to_end.py
python3 -B cli/check_registry.py
python3 -B cli/check_capacity.py --jobs 96 --rounds 5
blood build remote.slow.main -o build/slow
python3 -B cli/check_net_load.py
python3 -B cli/check_killed_upload.py
python3 -B cli/check_busy_recovery.py --seconds 60
```

The command test checks one-use pairing, a refused second daemon start, remote exit 255, status at capacity and after restart, removal and access by a second device. The default test checks a real PTY, command and status, binary upload and download, and a loopback listener. It replaces the client address, then blocks both directions for 60 seconds with one line of pending input. It checks the original shell PID, shell state, held lock, session ID, listener socket and fresh responses before removing the device. `--seconds 3` is a short pilot, not equivalent. These are builder checks, not independent scores.

The registry test checks ordinary exits, removal races, worker reaping, corrupted registrations and missing stop records. It also interrupts just the private daemon twice while a live worker is unreachable, checks that a second device can still connect, then restores the worker socket and waits for confirmed removal.
