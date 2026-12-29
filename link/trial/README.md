# Encrypted feature test adapter

**Test only.** Never add `trial` to the shipped client or daemon. The test creates a fresh machine and device for one isolated loopback exchange. A fixed `fixture` principal appears only in the test. This is not enrollment or remote login.

Build the [native inputs](../handshake/README.md), then run `blood test --engine native link/trial/`. The command test passes a multi-word argument to a real child and checks its exit status of 42.

To connect another feature, copy the wiring in `exec_tests.blood` into a test package. Add a dependency on `trial`, and provide `handshake.OpenSSL`, `quic.Native`, the host network, clock and poll providers and `std.tasks.PoolTasks`. Create three one-element `std.sync.Channel<link.Stream>` queues. `trial.start(left, right, handler)?` returns the client stream. Run `trial.run(left, right)` in a background task and take the host stream from `handler.recv()?` in another. Dispatch on the checked request as usual. Close the client stream before joining workers. The server pump does not forward data until it has checked the exact ephemeral key and a proof for this connection. The test coordinator waits for both FINs before closing the endpoints.

Use `handshake.Pump` directly for independently running peers, not this fixture. Create one per stream and use nonblocking mode on the pump's local socket only. Give a blocking endpoint to the feature. After `pump.done()` release that worker socket; keep driving QUIC until outstanding writes reach the peer. On reset or connection loss close the worker socket without `finish()`. Never synthesize successful EOF.
