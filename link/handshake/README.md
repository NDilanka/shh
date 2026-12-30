# Connection and device registration

**Experiment only. No security review. Do not use on real machines.** This test has no installation step and opens only temporary loopback ports. From a clean Linux checkout with Blood v0.0.26, Clang 19, GCC, Perl, make, pkg-config, curl and standard archive tools:

```sh
make -j2 -f link/handshake/native.mk
blood pkg fetch
blood test --engine native link/handshake/
blood check link/handshake/
blood lint link/handshake/
```

The build verifies source archives against `link/quic/SHA256SUMS`, builds static libraries in `build/pin`, and copies them into ignored package-local directories for Blood. Use a fresh build directory after changing versions. Runtime version checks fail closed. No system libraries are installed.

Run as an ordinary Linux user. Tests generate disposable keys, including private test directories under the sticky system temporary directory. They check a full hybrid TLS 1.3 handshake, the exact certificate, the negotiated group, ALPN and a device signature bound to a single connection. The live test pairs two devices, keeps 100 connections open, requests a response on each and checks selective removal. This is a library, not the command-line program or a security audit.

## Host

The daemon must hold one exclusive non-inheritable lifetime lock before calling `start`, changing startup state or listening. Keep this lock separate from `identity.lock`, the short transaction lock used here. Pass an absolute private 0700 directory under trusted parents, an IP and a port. Use `set_port` after binding a system-selected port. `start` keeps the machine key and certificate but discards every unspent invitation. Reconcile pending removals before accepting work.

Use `invite(root, grant)` only on the trusted console. Protect the entire returned string as a bearer credential: whoever uses it first can register. The registry retains only its SHA-256 digest. The five-minute lifetime assumes a reliable host clock. A device with no explicit rights can sign in but cannot start work. An unrestricted command or terminal authorizes control of the account.

For each QUIC connection allocate a fresh `Peer.new(conn_id)`. On `StreamReadable`, pass the ID of that stream to `peer.readable(mut server, stream_id, root, machine)`. Close the connection and release its workers on error. Only a returned principal allows dispatch. Recheck `current` before effects. Keep enrollment connections separate from sessions. Never substitute a request-supplied key or owner.

On the drive loop, call `try_devices` for periodic cleanup. `None` means the transaction lock is busy, not an empty device list. Retry the scan on its next scheduled tick. Read, validation and permission errors are not contention. `current` reads a fresh atomic registry snapshot without taking the lock; it refuses unreadable, invalid, removed or stale state. Administrative startup, listing and invitation writes try the lock for up to about one second, then return `Busy`. Removal and cleanup completion return `Busy` immediately if they cannot obtain the transaction lock. Keep cleanup pending when completion was not committed.

An authenticated stream-0 `busy` response means the host did not acquire the transaction lock. No invitation or registration changes and no work stream authorized. `Peer.readable` queues this response and returns `None`; drive the connection normally to send it. This is separate from refusal.

`remove` durably invalidates the device, outstanding invitations and the previous generation. It leaves cleanup pending. Call `peer.revoke` for mapped peers, close their local streams, and stop affected listeners, attached clients and workers. Call `completed` only after every cleanup acknowledgment. If interrupted, the next daemon sees pending cleanup through `devices`. This package cannot stop an independently launched process.

## Client

Provide `handshake.ClientStore` at the program root (`handshake.LinuxStore` over `std.os.Libc` on Linux). `prepare` first validates the invitation and reserves the alias with a new per-machine device key. The record is deterministic CBOR `[1, alias, host, port, leafDER, deviceSeed]`; it contains no invitation. Do not copy or print it. Linux creates it exclusively with mode 0600 and flushes the file and directory. A failed or partial write can leave a reserved name. Missing, unsafe or incomplete records fail closed. No automatic overwrite, re-pairing, key rotation or trust of a replacement certificate.

Call `dial` on the returned login and close the pairing connection. Then use `lookup` and `dial` for sign-in, including after a lost pairing reply. Never resend an uncertain action when reconnecting. `dial` takes an explicit local bind address. QUIC timers must be kept alive on both sides while a feature is active.

`dial` automatically retries only on the exact authenticated `busy` reply and only before any feature stream exists. It keeps the same prepared record, waits 25 ms and 75 ms plus 0–15 ms jitter, and makes at most three attempts in a single 15-second budget. Report `Busy` separately if the lock is still unavailable. Nothing was submitted; do not remove or overwrite a reserved pairing alias. A timeout, refusal, lost reply or other error never triggers an automatic resend.

Use `dial_until(login, local, deadline_ns)` for a prepared login, or `dial_named(root, alias, local, deadline_ns)` to include the saved-alias lookup in the same budget. Pass a nonzero absolute `std.sys.Clock.now()` deadline in nanoseconds, computed before lookup. `None` and `Some(0)` preserve the default budget. An expired explicit deadline raises `TimedOut` before handing back an authenticated connection; this does not prove a pairing transaction was not committed. The deadline is checked before and after synchronous alias access, but cannot interrupt a hung filesystem call. No feature opener or payload is sent by these functions.

To wait on the pump's nonblocking bridge alongside QUIC, apply `Pump.interests(p, io)` to `io.borrow()`. Read only when the pump can consume another chunk; watch writes only for queued data or FIN. Keep watching errors and hangup, and recheck interests after a pump or transport step. See [QUIC wait ownership](../quic/README.md#waiting-with-other-io).
