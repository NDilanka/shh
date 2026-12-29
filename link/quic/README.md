# Blood QUIC for SHH

One shared package for every platform. Source: [Blood v0.0.26, pkg/quic](https://github.com/anomalyco/blood/tree/5e39bf1df33b6f948a10ad29dc8060682bf0233d/pkg/quic), MIT (see LICENSE). Only the runtime files are included, not upstream tests, fixtures or build outputs.

Changes from upstream:
- `package.blood`: resolve `tls` from Blood v0.0.26 rather than a sibling source tree. Only the reference-name parser is used. TLS and packet protection are provided by OpenSSL and ngtcp2.

Native dependencies tested for compilation on Linux: OpenSSL 3.5.7 and ngtcp2 1.24.0 with its OpenSSL backend. ngtcp2 1.22 lacks required APIs. The binding is trusted native code, not audited. This is not a security clearance for SHH.
