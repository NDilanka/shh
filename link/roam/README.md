# Enrolled network recovery check

Linux-only experimental fixture. Do not install the test endpoint or use real credentials. Requires an ordinary user, unprivileged user, PID, mount and network namespaces, veth support, Python 3.12+, `ip`, `setpriv`, `mount` and `unshare`.

From the repository root, after building the [native inputs](../handshake/README.md):

```sh
blood pkg fetch
blood build --dev roam.main -o build/roam
python3 link/roam/check.py build/roam --seconds 3
python3 link/roam/check.py build/roam
```

The Python driver checks isolation before creating a private two-node virtual cable. Both Blood endpoints run without administrative capabilities and use fresh identities in a private tmpfs. The invitation moves through a private pipe, never an argument. The client enrolls, closes that connection and signs in once. The server requires exactly two handshakes including pairing, one signed-in connection, and the same open stream for four distinct one-byte requests. The client checks the original TLS exporter after each response.

The driver deletes the old client IP and adds another. After the first successful exchange on the new address, it makes both neighbors undeliverable, checks loss with independent UDP probes in both directions, sends another request over the existing stream and restores the path after the configured interval. It checks the pending and fresh responses, not just socket liveness. This is not a scored performance result, an interactive terminal test or evidence of recovery after the process is killed. Keep both peers driving QUIC, with the idle timeout above the outage duration.
