# Blood QUIC for SHH

One shared package for every platform. Source: [Blood v0.0.26, pkg/quic](https://github.com/anomalyco/blood/tree/5e39bf1df33b6f948a10ad29dc8060682bf0233d/pkg/quic), MIT (see LICENSE). Only the runtime files are included, not upstream tests, fixtures or build outputs.

Changes from upstream:
- `Server.drain_rx_now(max)` consumes up to `max` UDP datagrams on the owning network loop. It reports `empty` only after a nonblocking receive finds no datagram. Process any resulting events before making a handoff decision; limit exhaustion or a socket error does not establish silence.
- `Client.migrate` switches a live UDP socket using ngtcp2 immediate migration and path validation. `drive_once` checks for replacement of a non-loopback IPv4 address every 250 ms, only following a single unambiguous private replacement. No automatic multi-interface or IPv6 selection. Linux temporary missing routes count as lost packets, not clean stream completion.
- `types.blood`, `endpoint.blood`: explicit client bind address, loopback by default. `Client.connect_bound` consumes a pre-bound UDP socket, keeping the source port reserved during relay setup.
- `quic_shim.c`, `ffi.blood`, `channel.blood`: allow QUIC path validation, require X25519MLKEM768, disable early data, check the exact leaf and expose only a checked RFC 9266 channel binding.
- `package.blood`: resolve `tls` from Blood v0.0.26 rather than a sibling source tree. Only the reference-name parser is used. TLS and packet protection are provided by OpenSSL and ngtcp2.
- [Windows](../../win/README.md): `package.blood` links the same libraries, `quic_shim.c` uses OpenSSL's portable once-only initialization, and `endpoint.blood` routes UDP through `std.sys.Net` instead of POSIX batching. `win_udp.h` rejects the unused batch entry points because Blood's Windows descriptor numbers are not Winsock handles.

The [Linux build](../handshake/README.md) pins [OpenSSL 3.5.10 LTS](https://github.com/openssl/openssl/releases/download/openssl-3.5.10/openssl-3.5.10.tar.gz.sha256) and [ngtcp2 1.27.1](https://github.com/ngtcp2/ngtcp2/releases/download/v1.27.1/checksums.txt) with its OpenSSL backend. See `SHA256SUMS`. The ngtcp2 releases since 1.24 include [validation and memory fixes](https://github.com/ngtcp2/ngtcp2/releases/tag/v1.26.0), [migration fixes](https://github.com/ngtcp2/ngtcp2/releases/tag/v1.27.0) and [a path validation correction](https://github.com/ngtcp2/ngtcp2/releases/tag/v1.27.1). The binding is trusted native code, not audited. This is not a security clearance for SHH.
