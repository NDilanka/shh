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

## Private project trial (Linux only)

Experimental. Not reviewed for security. Do not use on real machines. The `--fixture` and judge contracts above have not changed. `--project` is a separate, one-question experiment using a local scripted model, not remote sign-in or a public server.

Start with an isolated, credential-free source tree and two empty private directories: a store and a job. Use a trustworthy local parent, a clean environment, `umask 077` and a private network namespace with only loopback. Keep the store and job outside the source and separate from one another. Do not write to the managed store. Requires unprivileged user namespaces with kernel OverlayFS, Bubblewrap 0.12, glibc `renameat2`, GNU utilities (including tar and sha256sum), rsync 3.5, OpenSSL and the same Droid trial settings. `SHH_RSYNC` defaults to `/usr/bin/rsync`; `SHH_POPT` optionally names an absolute libpopt.so.0 for a relocated rsync.

1. In the store, `shh-host --import /absolute/source` prepares a private copy and prints `1 SHA256`. Inspect this project on the trusted computer. `--current` prints the generation and read-only-by-contract path. Do not edit that path or share it with another process that might write.
2. Only after choosing that baseline, in the job directory run `shh-host --project /absolute/store SHA256` with the printed hash. The baseline must still be generation 1. There is no auto-selection or repinning. The host checks both trees and the projected view before the question. It checks the source, lower tree, current generation, selection and empty upper again before delivery. A mismatch refuses the answer. A later source edit cannot change the command's private input; a detected mismatch before publication holds the result.
3. For this mode an invitation includes `.SHA256` after the one-time token. Never log the invitation. It is not a request to trust an unseen project. The device saves the baseline from the trusted invitation, not from a subsequent snapshot. Pairing with just the token gets only read access, even if the same key pairs again with the complete invitation. A new approval requires a matching host enrollment and saved baseline.
4. Instead of E1 file rows, the signed question has exactly `B1`, a tab, the lower-case SHA-256 and LF after the E1 header. Only **zero** changes since the chosen baseline qualify. The screen shows the exact command, directory, scope, generation, full baseline fingerprint and absence of edits. No project bytes are sent in the question. Missing evidence disables answering or fails verification. The host signs the question in its challenged snapshot. The answer covers all fields.
5. The fingerprint covers sorted GNU tar names, regular bytes, modes, numeric ownership and symlink targets, normalizing mtime to zero and dereferencing hardlinks. It is not a filesystem image. Use only ordinary trees without ACLs, extended attributes or external metadata dependencies. Times, extended metadata, tool binaries and the environment are not pinned. Reject external mounts, special files, unsupported ownership, source hardlinks, unsafe links, setuid/setgid/sticky bits, invalid names and over-budget inputs. Only relative symlinks to a single sibling name are supported. The same 1 GiB, 100,000-entry and depth limits apply. Free-space checks are conservative preflight, not a reservation or quota.
6. After the agent stops, a separate local helper sees the merged overlay, not raw whiteouts. It builds a complete generation, sharing unchanged files only inside the private store. The host checks the merged and staged hashes and validates the tree. `V1` availability `changes` carries hex-encoded rows of change, previous mode, new mode and hex path (tab separated, LF terminated). Different private inodes can indicate a rewrite even if bytes are identical. These rows deliberately omit file contents. A comparison above 48 KiB is omitted in full and labeled unavailable, not reported as no changes. Droid's `isError` is not a test count. SHH does not infer a test pass from command completion or output text.
7. For an ordinary checkout use `shh-host --export sibling-name` from the store. A complete independent copy appears beside the source via `RENAME_NOREPLACE`, never a merge or replacement. For the managed store only, `--undo N` appends generation `N+1` pointing to the predecessor if `N` is still current. This does not undo external effects.
8. The job retires its own upper and scratch layers after a durable refusal, denial or confirmed publication, under worker and project locks with a reference check. It checks layer identity before removal. Completed retirement is not repeated. The baseline, history, and held or uncertain output are not garbage collected. Keep them together; `output/` in the job links to a materialized private result if available. If materialization failed, raw layers are not a usable checkout. Do not rerun an uncertain command. Crash-orphaned import and export stages may require manual inspection. This is not a malicious-writer or hostile-code boundary.

For local tests inside the same isolation as above run `node tests/project.mjs` and `node tests/results.mjs` (the latter needs Chromium and Playwright Core). `SHH_TEST_TREE=/absolute/disposable/source node tests/project.mjs` runs the single large checkout case for the VS Code 1.151.1 source archive. The test uses an independent Node file reader to verify the exact result, private baseline and untouched original. It removes its temporary state after checking.

## Cold phone installation

For a live trial serve the entire matching `public` directory with this host. `/` and `/index.html` first send a small, unpersonalized installer. The host generates `/worker.js` with SHA-256 integrity values for the five fixed application resources, including the live page at `/shell.html`. It derives a cache name from the list and the worker code. Do not mix the static preview, other versions of the host or alternate resource templates on this origin.

The installer waits until a service worker takes control and reloads the same location. Only then can the application pair. Each application resource comes from the already installed cache. A failed transfer or mismatched body prevents the batch from installing. Existing tabs stay on the previous complete version until they close. Only these static GET requests are eligible, never API traffic or arbitrary URLs. The invitation is a fragment, not part of a static request. The separate device vault still stores keys and signed decisions for offline use.

`node tests/static-install.mjs` uses the isolated browser test setup above and a local counting proxy. Use the `--opt z --lto full` Wasm build below. The target is under 70,000 initial static body bytes including an extra worker recheck. The test allows at most 75,000 bytes for the Unicode review. It checks cold response counts, all review evidence, offline restart, stale refusal, failed install without pairing, and failed and successful updates across two versions. It reports static paths and body sizes only. This is not a weak-link timing test.

### Preparing a compact live app

Build the device module for size and precompress the four fixed static files in a **fresh output directory**, never in the source checkout. Requires the `brotli` CLI and `sha256sum` at build time only. From the repository root, with the compiler and encoder on `PATH`:

```sh
out=$(mktemp -d)
cp -R public/. "$out/"
(cd app && blood build decisions --cdylib --opt z --lto full --target wasm32-unknown-unknown -o "$out/decisions.wasm")
for asset in decisions.wasm browser.js device.js style.css; do
  digest=$(sha256sum "$out/$asset")
  brotli -q 11 -o "$out/$asset.${digest%% *}.br" "$out/$asset"
done
export SHH_PUBLIC="$out"
```

Set `SHH_PUBLIC` in the host or judge environment, not the agent's. Serve the original files together with the compressed siblings. A client accepting `br` receives the prebuilt version only when its filename matches the current original digest. Clients without that encoding, and changed files not yet packed, receive the original bytes. The browser still verifies the decoded content against the complete integrity manifest. A corrupt or interrupted download cannot activate a partial cache or enable answers.

The initial installer and the application page both show a connecting message until the app has real evidence. The live app uses system fonts; it never requests the demonstration-only `preview.js` or Inter. The separate static preview retains its demo code and typeface. Nothing needed for an answer or for offline review is loaded after the first question. API messages and receipts are unchanged and not compressed.

## Two decisions in one local session

`shh-host --session /absolute/store SHA256` opts into a second scripted turn of the same isolated Droid session. Use the private project prerequisites above. `--project` remains one turn. Neither the general remote client nor any real agent settings or credentials are involved.

The trial continues only after a completed approved turn is published. Droid and its private process namespace exit before publication. A second worker starts on generation 2 in a new private overlay, with a fresh home. The only persisted agent input copied across is the bounded session transcript (up to 4 MiB), not the separate settings, permission or lock files. The host checks the same session ID, fixture model and autonomy off again. The local model must produce a new permission request; the old answer can only look up the first decision.

For the successor, `B2` replaces the `B1` evidence line. It carries the original selected fingerprint, generation 2 fingerprint, prior question revision, and display hint `text` or `lookalikes`, tab separated. The hint is advisory and does not normalize or replace any evidence. Each `M` line contains old and new mode, hex path and the complete old and new bytes in hex. An absent mode means absent file, not empty file. The browser requires the matching earlier approval on the same device, before allowing an answer. The person approves only once. This never updates the original baseline. The host checks both generations and the original source again and requires the original device to sign the second question.

The review lists each changed file with line counts and shows permission changes and deletions directly. Each file links to its diff in one continuous view. For an answerable request, Deny is available without scrolling. Approve unlocks once the end of the last diff has been on screen. Leaving the view clears this state. This is a local screen safeguard, not proof that anyone read the changes. Permission changes are described by who gained or lost access. Two context lines on each side surround each edit. Dots mark leading, trailing or repeated spaces, and a return symbol marks blank lines. Request details keeps the complete quoted texts, modes, fingerprints, request identifiers and limits one tap away. If exact alignment needs over 262,144 cells after common ends are trimmed in a file, or over 4,096 aligned lines in total, the browser offers no answer. It never signs a partial diff.

The successor review allows up to 64 changed regular files, 98,304 encoded change bytes, 256 bytes per path and 160 Unicode scalars per content or command line. Valid UTF-8 is preserved byte for byte, including LF, CRLF and Unicode normalization differences. Control characters (including bidi overrides), default ignorables, unusual spaces, private use and obscuring marks use explicit Unicode markers. Filenames also mark line breaks. Diff notes identify whitespace-only and line-ending-only changes. Full source text and exact modes remain one tap away. No visual formatting is used in a signature or stale check.

The host compares advisory look-alike keys for distinct changed paths using Unicode 16.0.0 [confusables](https://www.unicode.org/Public/security/16.0.0/confusables.txt), compatibility decomposition, and dropping combining marks and default ignorables. This overflags some accents and cannot guarantee all font-specific similarities. The matching rows carry optional start and end byte offsets in a seventh field. The browser marks the differing characters in the file list and headings, and keeps exact path bytes in Request details. The first five file links and an explicit count are shown immediately; the remainder can be expanded. The table and renderer properties derive from the [Unicode Character Database](https://www.unicode.org/Public/16.0.0/ucd/) and are covered by `UNICODE-LICENSE.txt`. The request details also give exact UTF-8 bytes for non-ASCII commands and file text when a system font cannot show a glyph. Emoji carry a visible code point beside the glyph. All of these affect presentation only.

Invalid UTF-8, NUL-containing files, oversized changes and unsupported structural edits produce `X2` and an explicit read-only reason. A command over the line budget is also read-only in a pinned project. No omitted file can silently become an approval. A too-large or malformed frame can be refused entirely.

The independent second decision ledger lives in `next/`. The same prepared, issued, completed and generation-switch records apply to both. Recovery after a lost result can confirm an earlier publication even when a later writer has moved on. A missing decision file alone does not establish that nothing ran. The host must win the exclusive unused delivery gate before it can retire an unclaimed request as unavailable. Otherwise it reports unknown. **Check status** asks only for a freshly signed snapshot and never resends an action. A later update can resolve an unknown receipt only if question, device and choice match.

`large` on an applied text fixture means the workspace exceeds the 48 KiB preview, not that it failed to publish. `large-changes` means the project change list exceeded its own display budget. `held` with reason `size` means the actual workspace exceeded the 1 GiB publication limit. Keep the private result and inspect on the host. A tool completion is not a verified test count.

`node tests/continuation.mjs` checks a real local session with independent action and child lifetime observations, identical commands, changed and declined answers, stale receipt replays, recovery after losing both results, read-only inputs and oversized output. `node tests/continuation-phone.mjs` exercises the version recognition and read-only views. `node tests/results.mjs` also checks an oversized text preview and a delayed completion resolved by status alone.
