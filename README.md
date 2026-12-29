# SHH · Secure Human Handshake

**Experimental. Not reviewed for security. Do not use on real machines.**

The [Linux trial](cli/README.md) pairs two disposable devices. Open a terminal, run a command and check its result, copy a file both ways or forward one loopback port. The [private test](cli/README.md#private-integration-test) changes the client's IP address and cuts both network paths for a minute. No SSH fallback or changes to your installed commands.

**SSH, rearranged. Your agents stay quiet until they need you.**

You approve a staging deployment. Before your answer arrives, the target changes to production. SHH should refuse the answer, show the difference, and ask again.

<img width="300" src="https://github.com/user-attachments/assets/5ed49d3b-d9c3-4fe4-a2cc-6666742314bd" alt="SHH refuses a signed approval and highlights a change in notes.txt from fixing cart totals to removing them.">

_Made-up release notes in the local trial. The approved command did not run._

There are two ways to try the decision flow:

- **Static preview:** a made-up staging-to-production example. No command, signature or agent. Start here.
- **[Single-machine trial](docs/PROTOCOL.md):** a real Droid CLI with a scripted local model in a disposable Linux workspace. Pair a browser, review one request, answer offline and check the signed receipt. A changed input refuses the approval. The managed workspace publishes complete generations, not edits to arbitrary directories.

The trial accepts small text fixtures only (64 entries, 48 KiB of content). It has not passed independent acceptance or security review. Do not supply credentials, expose the service or use it for real projects. SHH does not replace SSH yet.

## Try the static preview

Use [Blood 0.0.26](https://github.com/anomalyco/blood/releases/tag/v0.0.26), Clang 19 and `wasm-ld` on Linux. For the Linux x86-64 release archive, verify SHA-256 `48d8559540831112ae35d5699db990eec5176566eee8e3ac29505fd34e62c1e6` before unpacking it. Put the compiler and linker on `PATH`. From the repository root:

```sh
blood pkg fetch
blood test app/
blood check app/
blood lint app/
(cd app && blood build decisions --cdylib --target wasm32-unknown-unknown -o ../public/decisions.wasm)
python3 -m http.server 8080 --bind 127.0.0.1 --directory public
```

Open `http://localhost:8080` in a current browser. No account or model key is needed. Python only serves static files. If using another local server, serve `.wasm` as `application/wasm`.

1. Choose **Review request**. Read the command, revision and limits.
2. Select **Approve once**. The example changes the deployment target.
3. Compare the two requests. You can review the new one, but your old answer no longer applies. Reload to reset the example.

Blood compiles the screens and transitions to WebAssembly. A small browser adapter connects events, history and color preferences to the rendered HTML.

## What comes next

The [local stream interface](link/README.md) is a test adapter, not an encrypted remote connection. The [fault runner contract](docs/FAULT-RUNNER.md) describes the separate judge build. Our acceptance targets are not measured results.

Read the [plan](PLAN.md), [principles](docs/PRINCIPLES.md) and [measurable goals](docs/GOALS.md).

[MIT license](LICENSE). The included Inter subset is distributed under the [SIL Open Font License](public/fonts/OFL.txt).
