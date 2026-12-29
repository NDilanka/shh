# SHH / local Droid trial

This is a one-decision integration trial, not a login service or a production security boundary. Do not mount real work or use real credentials. It runs one real Droid process inside a private Linux namespace with a scripted, keyless local model. The default test action copies made-up release notes. The checks also exercise denial, stale input, deletion, rename, publication conflicts, restart and uncertain completion.

## What runs

The host starts one private worker and a loopback-only HTTP service. Initial input is a private `work/` tree. The worker imports it as managed generation 1 and mounts a full private writable copy at `/work` using Bubblewrap. The `output/` directory retains the entire resulting tree when the worker exits. The agent sees a new home with only the local model setting, a fresh process namespace and system binaries. The worker and scripted model share loopback. System files, clocks and services on that isolated loopback are not pinned. Use an otherwise empty network namespace.

Droid starts in `exec` mode with stream JSON-RPC on both sides. The worker requests `autonomyLevel: off`, checks the returned level and model, and sends a fixture prompt. Only one structured `droid.request_permission` for Execute with equal input and confirmation command strings is eligible. No guessed terminal responses. No session or standing grants. The worker holds the same request open while the user decides. A matching reply uses only `proceed_once` or `cancel`.

The host durably claims the signed answer before delivery. The worker compares the files and modes again and checks the private copy still matches. On mismatch it exits without sending the approval. If the original is edited after this check, Droid still reads the private copy. A positive approval receipt requires both a matching permission-resolution event and a tool result. Denial requires the matching cancellation event. Workspace output is read from the full private tree after the agent stops. Replaying a completed answer reads the durable result. Restart after a claim checks the durable delivery and publication records below. Restart before a claim retires the disconnected permission. Do not retry unknown actions.

## Reproduce

Linux x86-64, Blood 0.0.26, Clang 19, OpenSSL 3, Node 22, Bubblewrap with unprivileged user namespaces, GNU `cp`, util-linux `setpriv`, and an installed standalone Droid CLI (tested 1.42.0). Run the Wasm build described in the README first. Use a fresh Blood workspace store, then run the test from the project root:

```sh
mkdir -p build
(cd server && blood pkg fetch && blood test && blood check && blood lint && blood build --dev -o ../build/shh-host)
```

Inside a **private network namespace with only loopback up**, a fresh private HOME and a clean environment, set `SHH_DROID` and `SHH_BWRAP` to the absolute binary paths. Set `umask 077`. Run `node tests/permission.mjs`. The harness starts the model on 5114 and the host on 49518, pairs an independent Ed25519 signer, verifies question evidence and receipts, checks the output, restarts and replays. It removes its temporary state after testing. No remote model or account needed.

## Wire

`POST /api` with header `X-SHH: 1`, raw UTF-8 body `message~signature`. Ed25519 signs the exact bytes before `~` with no newline. Keys, random values, SHA-256 digests and signatures use lowercase hex. Invalid signatures get 403 and cannot claim a decision.

- Pair: `P1!publicKey!invitation!nonce`. Each private 48-hour invitation binds one public key. The same key can retry; a different key gets signed `taken`. Browser pairing takes a pinned raw host key and the private invitation from the fragment, never from a query parameter.
- Read: `S1!publicKey!nonce!01`. Both read and pair return a signed `V1!nonce!question!state!choice!winner` with optional trailing `!toolOutcome!outputHex!availability`. Verify the host signature and fresh 16-byte challenge. Output is the ordered file and directory rows in the complete resulting workspace when available, not an assertion that the original workspace changed.
- Question: `Q1|revision|id|commandHex|evidenceHex|cwdHex|permissionHex`. Revision is SHA-256 of the UTF-8 substring after the second pipe. The ID hashes the first evidence line including LF. For this trial the working directory is `.` relative to `/work` and the grant is `one run, write workspace`. See [canonical evidence](FAULT-RUNNER.md#canonical-evidence-and-identity-draft-2) for the E1 rows and limits.
- Answer: `A1!publicKey!choice!question`. Choice is `approve` or `deny`. Never reconstruct the question from a newer snapshot.
- Receipt: `R1!status!currentQuestion!originalAnswer`. Verify the complete echoed answer. `applied` means the provider accepted the choice, not necessarily command success. `unknown` is uncertain completion, `stale` means work differed, `held` means output stayed private because work changed or the result was unsupported, `conflict` means a different answer won, and `unavailable` means the provider could not be checked. The trial does not produce a replacement permission after a stale decision.

This fixture does not establish safety for arbitrary commands, writable external directories, untrusted concurrent filesystem writers, standing permissions, multi-tool batches, active network access, multiple agent sessions, crash consistency at every boundary, or the independent 10,000-trial gate.

## Where the files go

The managed workspace is an ordered set of complete trees under `workspace/` in the private state directory. `work/` supplies the initial input; SHH never edits it or an arbitrary external directory. From the state directory, run the host binary with `--current` to get the generation and absolute path of the current immutable tree. Open that tree for the entire read. Do not edit committed files in place.

To replace the workspace, prepare a separate complete tree and run `shh-host --update N /absolute/path/to/new-tree`, using the expected generation from `--current`. A successful update prints `ok N+1`. A losing writer prints `conflict CURRENT` and exits 3. Even identical replacement bytes advance the generation. The command result competes for that exact same successor. SHH flushes its staged tree, creates the next reference without replacing an existing one, and syncs the directory. A losing result remains in `output/`. Only a cooperative managed workspace can provide this guarantee. A non-cooperating writer, other users or malicious local code are outside this trial's trust boundary.

The one-decision fixture uses new state for each run. After an interrupted operation retain the original state, result and all generations until reconciled. A return of `unknown` is not a request to execute again. While the worker is still alive, a later identical envelope can retrieve a completed result. The command is not reissued.

## Recovery and capacity

A private **input** fixture may contain up to 48 KiB of text and 64 entries. This limit also bounds full output previews. It does not limit actual **output** publication. After stopping the worker, the host validates and flushes the complete resulting tree without copying it again. The publication budget is 1 GiB of logical bytes (including sparse file length), 100,000 entries and 128 directory levels. Only readable ordinary files with a single link, and directories, are accepted. `output/` is private to the trial and must not be modified by other writers. The host checks a complete result, not a byte limit imposed on the running command.

A signed `held` means Droid ran, but the project was not replaced. The result remains at `output/` in the private state directory for as long as that trial directory exists. A `V1` availability code identifies the reason: `size`, `entries`, `permission`, `type`, `changed`, `disk`, `storage` or `interrupted`. `summary` on a published result means there is no complete text preview, not that no files were produced. After approval, an unsupported output never becomes a new reason to retry the command. Test harnesses delete their throwaway roots after inspecting the result.

The host reserves receipt space before asking. It durably records the hash of the exact signed message before delivery. Either the worker or a recovering host can win the single-use delivery gate. Only the worker can write a grant to Droid after winning and durably recording its intent. If recovery instead wins on a matching prepared claim, the response is `unavailable`: no command ran, and a new question is required. Once delivery might have happened, a missing response is never proof of nonexecution. The host records a matching permission event separately from a matching tool result.

Before publication the durable switch plan names the exact answer, successor generation and output path. Recovery only reports `applied` for a proven cancellation or a matching committed reference. A matching completed tool result without that reference is held, not retried. A missing, corrupt or inconsistent record is treated as unknown. Do not retry an uncertain action.

`tests/full-disk.mjs` requires a fresh, **bounded 4 MiB private tmpfs** as `TMPDIR` in the isolated test namespace. It checks refusal with insufficient space before permission, then deliberately runs out of space while creating a partial file and verifies that the published workspace remains unchanged.

## Device and launcher checks

Use the same isolated namespace and private home as the CLI trial. Build both binaries as described in [the runner interface](FAULT-RUNNER.md#starting-the-independent-run). `SHH_BWRAP` must be an absolute path to the selected executable, including in the judge. There is no `PATH` fallback.

- `node tests/guard.mjs` verifies exact envelope field counts, missing fields before and after pairing, and explicit executable selection on both active and idle slots. The test creates a local observation shim and does not run outside commands from a browser.
- `node tests/pairing.mjs` needs `playwright-core` available to Node and a Chromium executable (`CHROMIUM`, default `/usr/bin/chromium`). It drops the first response after real enrollment, restarts with a corrupt status reply, then restarts with the authentic host. It checks the original device identity, a single use of the invitation and zero enrollment requests without storage.

The browser persists the non-exportable signing key and host pin **before** the pairing request. Neither the invitation nor the private signing bytes appear in a URL after initialization. The browser does not store the invitation. If confirmation is lost, the saved identity asks the same host for a freshly challenged signed status. Only a verified reply completes enrollment.
