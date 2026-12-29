# SHH · Secure Human Handshake

**Experimental. Not reviewed for security. Do not use on real machines.**

**SSH, rearranged. Your agents stay quiet until they need you.**

You approve a staging deployment. Before the answer arrives, the target changes to production. SHH should refuse the answer, show the difference, and ask again.

**This is an early interface preview. All screen data is made up.** The screens run locally. No agent is connected, no deployment happens, and no approval is signed, sent or stored. The guarantee that the approved command runs against the exact files you saw is **still being built and tested**. Do not rely on this preview for authorization.

## Try it locally

Use [Blood 0.0.26](https://github.com/anomalyco/blood/releases/tag/v0.0.26), Clang 19 and `wasm-ld` on Linux. For the Linux x86-64 release archive, verify SHA-256 `48d8559540831112ae35d5699db990eec5176566eee8e3ac29505fd34e62c1e6` before unpacking it. Put the compiler and linker on `PATH`. From the repository root:

```sh
(cd app && blood test && blood check && blood lint)
(cd app && blood build decisions --cdylib --target wasm32-unknown-unknown -o ../public/decisions.wasm)
python3 -m http.server 8080 --bind 127.0.0.1 --directory public
```

Open `http://localhost:8080` in a current browser. No account or model key is needed. Python only serves static files. If using another local server, serve `.wasm` as `application/wasm`.

1. Choose **Review request**. Read the command, revision and limits.
2. Select **Approve once**. The example changes the deployment target.
3. Compare the two requests. You can review the new one, but your old answer no longer applies. Reload to reset the example.

Blood compiles the screens and transitions to WebAssembly. A small browser adapter connects events, history and color preferences to the rendered HTML.

## What comes next

A Linux supervisor, individually paired devices, offline decisions, signed receipts and an open protocol are planned, not shipped. The planned `shh mybox` command will use an explicitly paired alias. It must not pass through SSH options, ask for passwords or replace an existing `shh` command.

Read the [plan](PLAN.md), [principles](docs/PRINCIPLES.md) and [measurable goals](docs/GOALS.md).

[MIT license](LICENSE). The included Inter subset is distributed under the [SIL Open Font License](public/fonts/OFL.txt).
