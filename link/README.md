# Local streams, v1

**Test adapter only. No encryption or sign-in.** Run at the repository root with Blood 0.0.26:

```sh
blood pkg fetch
blood test --engine native link/
blood check link/
blood lint link/
```

Add your folder to `members` in `workspace.blood` and `Dep { name: "link", caps: [.Net] }` to your package. Run `blood pkg lock` from the root after dependency changes. Copy the first test in `open_tests.blood` and qualify `link.pair()` and `link.Principal` outside this namespace.

`pair()` is only available to tests. Linux tests can keep `provide { std.sys.Unix.Live, std.sys.Net.Live }`. For cross-platform tests add `allow_ffi: true` to the `link` dependency and provide `link.PeerName, link.TestPairs` alongside those two layers. On Windows this briefly listens on `127.0.0.1:0`, checks both peer addresses and ports with Winsock, and closes the listener before returning. On Linux it delegates to the original Unix socket pair.

`pair()` creates two blocking, linear `link.Stream` handles. Each owner must `defer stream.close()`. Client: `open(kind, params)` with feature-defined bytes, then `reply()`. Host: `request(principal)` with the **current host-side** device ID, generation (starts at 1) and rights. Only dispatch on success. A handler takes `mut stream: link.Stream, request: link.Request`, validates parameters and resource scope against `request.principal`, then calls `accept()` or `refuse(code, message)` before payload or side effects. Never take identity from `params`. Recheck current grants before effects. Refusal messages should be short, fixed text, not peer input.

On the wire, a big-endian u32 counts a 1..65536 byte deterministic CBOR item: `{"v":1,"kind":text,"params":bstr}`, then `"accept"` or `{"refuse":{"code":uint,"message":text}}`. Max kind length is 64 bytes; max message length is 1024. Open and reply are blocking. `pair` and `control` are reserved for connection authentication and never reach feature handlers.

- `send(data)` writes all bytes in blocking mode. `read(mut bytes, limit)` appends up to a nonzero limit, returning the count or 0 on clean end only. Read in a loop.
- `finish()` ends only the writing side. `reset()` consumes a stream instead of `close()`; closing without `finish()` is also a reset. Treat a failed read/write as loss, never as permission to repeat work.
- For duplex pumps call `set_nonblocking(true)` **after** opening. Poll `borrow()` for readiness only. `write(data)` accepts up to 65536 bytes, returning the count. While `pending()` call `flush()` on writability. On `std.sys.IoError` of kind `WouldBlock` retry the same operation later (including `finish()`); no input was consumed by a failed `write`. Do not call `send()` in this mode.
- Each stream has its own socket buffer and at most one pending chunk per direction. The private socket adapter uses a u32 chunk length and zero for FIN so an abrupt close cannot become a successful file transfer. These chunks are **not** feature records or part of QUIC framing.
