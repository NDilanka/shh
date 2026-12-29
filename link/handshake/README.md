# Connection test

**Experiment only. No security review. Do not use on real machines.** This test has no installation step and opens only temporary loopback ports. From a clean Linux checkout with Blood v0.0.26, Clang 19, GCC, Perl, make, pkg-config, curl and standard archive tools:

```sh
make -j2 -f link/handshake/native.mk
blood pkg fetch
blood test --engine native link/handshake/
blood check link/handshake/
blood lint link/handshake/
```

The build verifies source archives against `link/quic/SHA256SUMS`, builds static libraries in `build/pin`, and copies them into ignored package-local directories for Blood. Use a fresh build directory after changing versions. Runtime version checks fail closed. No system libraries are installed.

The test generates disposable keys. It checks a full hybrid TLS 1.3 handshake, the exact certificate, the negotiated group, ALPN and a device signature bound to a single connection. It also checks a mismatched pin, a different trust root and a proof presented on another connection. This is not yet a pairing or remote login program.
