# Enrolled network recovery check

Linux-only experimental fixture. Do not install the test endpoint or use real credentials. Requires an ordinary user, unprivileged user, PID, mount and network namespaces, veth support, Python 3.12+, `ip`, `setpriv`, `mount` and `unshare`.

From the repository root, after building the [native inputs](../handshake/README.md):

```sh
blood pkg fetch
blood build --dev roam.main -o build/roam
python3 link/roam/check.py build/roam --seconds 3
python3 link/roam/check.py build/roam
python3 link/roam/check.py build/roam --ambiguous
python3 -B link/roam/enrollment.py build/roam
blood test --engine native link/handshake/
```

The Python driver checks isolation before creating a private two-node virtual cable. Both Blood endpoints run without administrative capabilities and use fresh identities in a private tmpfs. The invitation moves through a private pipe, never an argument. The client enrolls, closes that connection and signs in once. The server requires exactly two handshakes including pairing, one signed-in connection, and the same open stream for four distinct one-byte requests. The client checks the original TLS exporter after each response.

The driver deletes the old client IP and adds another. After the first successful exchange on the new address, it makes both neighbors undeliverable, checks loss with independent UDP probes in both directions, sends another request over the existing stream and restores the path after the configured interval. It checks the pending and fresh responses, not just socket liveness. This is not a scored performance result, an interactive terminal test or evidence of recovery after the process is killed. Keep both peers driving QUIC, with the idle timeout above the outage duration.

`--ambiguous` instead provides two replacement addresses. The expected client failure must leave the local address unchanged, close QUIC and report unknown delivery. The driver exits successfully only if it observes this refusal.

`enrollment.py` runs on loopback with fresh private directories. It holds two real pairing requests from distinct clients until both are pending on the host. Exactly one must pair and sign in after restart. Separate runs kill the test processes after host initialization, invitation creation, client reservation, receipt of a request, host commit before the queued acknowledgment is sent, and client receipt of the acknowledgment. After restart the server must have exactly the expected membership, reject the earlier invitation, and accept a saved device only after the commit boundary. This checks process death at API boundaries, not interrupted filesystem calls or power loss. All barriers live in this standalone test package.

The handshake suite keeps a 4 MiB receive window full while 32 one-byte exchanges complete on another stream of the same authenticated connection. It then drains and checks the first stream including its deferred tail.
