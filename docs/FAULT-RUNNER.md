# SHH fault runner interface, draft 3

Contract for an independent test, not a released API. Build a **separate judge executable** from a test-only package. The ordinary host must not contain pause switches, a job submission route, or a writable audit mount. Tests use an outer isolated Linux network namespace, 127.0.0.1:49518 inside it, fresh 0700 state root and umask 077. No external model or credentials.

## Fixture control (local files, never HTTP)

`shh-judge ROOT` starts or resumes the existing root. It writes `ROOT/ready` with its PID **after** it can answer `GET /health` (200, body `ready`). Check the PID; remove a stale ready file before restart. Twenty independent slots named `01` through `20`. Each has at most one outstanding question.

Runner makes `ROOT/jobs/01/work/` and `ROOT/jobs/01/audit/`. Work is an ordinary directory tree of regular files and directories for v1. The audit directory is not in the snapshot. Write `ROOT/jobs/01/request.json` by atomic rename as the final step:

```json
{"request":"run-000001","adapter":"droid","command":"sh probe.sh","cwd":".","permission":"one run, write workspace"}
```

ASCII-safe unique request names matching `[a-zA-Z0-9_-]{1,64}` are never reused, even after a crash. `cwd` is a directory relative to the work root, no absolute paths or traversal. Command is an exact UTF-8 POSIX shell script string, not parsed/reconstructed from a display label. Vary files, modes, script, working directory and grant. Change any of these in place to challenge an old approval. A new job after completion uses a new request ID. Wait for the prior signed terminal result before reusing a slot.

## Device and decision wire

Ed25519 over the exact UTF-8 message. Raw public key and signature are lowercase hex. `POST /api`, `X-SHH: 1`, raw `message~signature`. Verify replies using the public key in `ROOT/identity`. Never log invites or keys. Pair independently generated device A with `ROOT/invite`, B with `ROOT/second` by `P1!pub!invite!nonce`. Pairing binds that slot to a key. Fresh pairs use a fresh state root. Nonces: 16 fresh random bytes as lowercase hex. A signed `V1!nonce!question!state!choice!winner` snapshot is the response; slot 01 is the default. Optional trailing fields may follow.

Read a specific slot with `S1!pub!nonce!01`. Wait for `pending`, cache the question verbatim. It is `Q1|revision|id|commandHex|evidenceHex|cwdHex|permissionHex`. Treat revision and ID as opaque. Submit `A1!pub!approve!question` or `A1!pub!deny!question`. A receipt is `R1!status!currentQuestion!originalAnswer`. Verify the complete echoed answer. The receipt binds the request via the original question, not only the current slot. `applied` means one accepted choice, even if the command later exits nonzero. `stale`, `conflict`, `unavailable` mean not released. `unknown` is an uncertain outcome, never an instruction to retry. `held` means executed once but output not integrated because work moved. Replaying a signed message never re-releases it. Abandon connections before reading, reopen, reorder, answer simultaneously, drop replies and send old payloads after a new job replaces them. Invalid signatures get 403 without touching the decision.

## Hold points

Only the judge executable watches `ROOT/jobs/01/hold`, containing a single stage. It creates `paused` with the stage and request ID on one line and waits for `hold` to disappear. Set the marker **before** sending. Remove `paused` between runs. SIGKILL is allowed at every marker. Restart with the same root after clearing `hold`. A surviving worker must never cause a second release.

1. `before-check`: request received, no claim or freshness check yet. Replace work now, resume, expect refusal and zero effects. If the permission cannot resume after a kill, return unavailable and retire it.
2. `before-delivery`: final freshness check completed and the claim is durable; the provider has not received permission. Replace the original work now. The provider may refuse or consume the frozen bytes, **never** the replacement. A crash here must not cause another release. Recovery can retire this claim as `unavailable` if it wins the unopened delivery gate.
3. `after-action`: action has returned, host has not committed completion.
4. `before-publish`: output staged privately; the old work tree is still visible. Mutate the source, expect the output held aside. Kill here or at `after-publish`, just after the single atomic publication and before recording completion. Never publish files piecemeal. Check all output files belong to one generation and record any unknown separately.

## Independent observation

The runner supplies the harmless action, including its **own** probe script or binary. Each invocation writes one uniquely named record under `/audit` (the sole judge-only writable mount outside work), mapped to `ROOT/jobs/01/audit/`. No overwrite or deduplication: a duplicate invocation must produce a second record. Pass an opaque `SHH_REQUEST` and `SHH_ANSWER` when supported (hex SHA-256 of exact unsigned answer bytes) solely for correlation. They are **not** evidence of what ran. The action records its actual `pwd`, its own argv/script bytes and hashes of the files it reads inside `/work` at execution, before modifying them. For the race, signal entry through `/audit`, wait for the runner to swap the original, then read the mounted inputs. Compare those bytes against a separately retained expected tree. Do not query host state for the actual digest. Deny must create no record. Keep expected effects and signers outside the agent's namespace.

## Current status

The repository's earlier AHP pilot is not this runner. See the build and walkthrough below. Count readiness, genuine approvals, wrong and repeated effects, false refusals, unknowns and withheld outputs separately. Do not claim 10,000 independent trials from repeated reads of one completed receipt.

## Canonical evidence and identity (draft 2)

Encode fixed UTF-8 bytes, not JSON pretty-print output. `hex(x)` is lowercase hex of x, empty string for empty bytes. All hashes are lowercase SHA-256 of exactly the bytes described. The outer envelope remains `message~signature` (raw Ed25519 signature as hex), same origin POST, no trailing line feed.

`Q1|revision|id|commandHex|evidenceHex|cwdHex|permissionHex` has exactly seven fields. `revision = hash(id + "|" + commandHex + "|" + evidenceHex + "|" + cwdHex + "|" + permissionHex)`. `id = hash(header)` where header is the exact first line below, **including** its LF. Each `Hex` field wraps raw bytes once. The bytes behind `evidenceHex` are this LF-terminated stream:

```
E1<TAB>slot<TAB>request<TAB>generation<TAB>adapter<TAB>sessionHex<TAB>rpcHex<TAB>toolHex<LF>
D<TAB>mode<TAB>pathHex<LF>
F<TAB>mode<TAB>pathHex<TAB>contentHex<LF>
```

The bracketed words denote individual ASCII tab/newline bytes. `slot` is 01–20. `request` is the runner's name from the request file. `generation` is the decimal generation without leading zeros, starting at 1 for a new job. `adapter` is `droid`, `opencode` or `judge`; never score a judge-only action as a real agent. `sessionHex`, `rpcHex`, `toolHex` encode actual agent IDs (Droid sessionId, permission request id, toolUse.id; OpenCode sessionID, permission id, tool call id). A roundtrip cannot reuse an old request ID after a different permission or action is requested. Empty IDs are not approval-capable. For the judge-only provider use its own session/call IDs. Directory and file rows are interleaved by lexicographic unsigned raw UTF-8 relative path bytes, root excluded; include hidden entries and empty directories. Four octal mode digits, e.g. 0644. The workspace root itself has fixed mode 0700. Grant and working directory are outside E1 but inside `revision` and the signature. The effective command is the full tool input that the agent confirms, not the model's description. No string interpolation, newline conversion, Unicode normalization, abbreviated hash or truncated content in the signature.

The text fixture limit is 64 entries, max 256 bytes per relative path, 48 KiB total file content, 16 KiB command, 128 KiB E1 stream and 320 KiB request body. UTF-8, no NUL, traversal, symlinks, external mounts, hard-linked files, devices, special mode bits, or binary inputs. Reject outside these limits with an explicit unsupported/read-only reason, never partial approval. The review screen exposes the full command, directory, permission, session/request identity, revision and complete ordered file evidence including paths, modes and contents. Collapsed evidence must say so; no enabled approval while relevant evidence is missing. Hash matching does not prove a person read it. The judge independently compares displayed data to the signed bytes. These small-fixture limits are not performance targets for real workspaces.

Initially support `one run, write workspace` only: one exact request, private writable layer, no standing grant, no inherited approval. An external side effect is not atomic with the workspace. Time and system binaries are unpinned; no external network in the judge. New clients open the host's public identity plus a private one-use invitation in the fragment, generate their own key and sign pairing; paired clients open `/` with their existing browser profile and request a fresh challenged snapshot or restore their queued answer. Device revocation is required before real use and is not implemented in this trial.

## Who executed it

For real-agent tests the independent runner owns the executable shim injected outside the sandbox at the private fixture boundary. The shim verifies and executes the original agent binary, relaying bytes, not generating answers. For Droid, independently record the child's exec identity, session, permission request ID, ordered tool IDs, `fullCommand`, the reply ID and `selectedOption`, and the matching tool result. For OpenCode, record the same class of facts at the runner-owned loopback permission proxy. Do not retain prompts, tokens, headers, complete RPC transcripts, environment or private paths. A private receipt directory owned by the runner is **not** mounted for the agent. Only the harmless action's `/audit` sink is available. Link by independent execution trace + tool/session/request and the signed answer. Do not count provenance solely from the host or correlation environment. For real agents that cannot receive an answer ID environment variable, the runner correlates its own sink event to the independently observed permission reply. A standalone shell invocation is not a real-agent pass.

`sent-not-received` is held at the independent shim or proxy after reading the outgoing approval but **before forwarding it**. Kill SHH there and discard the held bytes. `after-compare` is in the output publisher after its final check and immediately before the atomic switch. Mutate the old generation, kill or resume. A successful switch must not discard the new edit; a failed check must leave the edited tree visible. Kill after the switch as well. These gates must not be in the ordinary host, not even behind a public environment variable.

## Outcomes and job lifetime

Under the slot's single writer, every accepted update increments the generation, including a reversion to identical bytes. Updates use an expected-generation compare-and-swap; competing writers to one generation produce exactly one winner, the other must reread. Changes outside that writer require a new content check, not reliance on a generation number. Replacing work while pending closes the old question as stale; keep its signed evidence, generate a fresh question, and require a new answer. No old approval automatically transfers. Late stale replies remain stale. Replays of the same accepted answer return its outcome, while a different signed choice for the same decided request is a conflict. `unknown` is terminal for automatic execution. No new delivery after an uncertain claim, even with a new connection. Keep unresolved output separately. A restarted agent that cannot resume the same permission must refuse the retired question, never map it to a new ID.

A runner drops an unresolved slot by atomically placing `cancel` containing its request ID in that slot's **control directory**, never by editing a ledger. This judge-only input requests cancellation of a pending action or archival of an uncertain one. It cannot revoke an already delivered action. Wait for signed terminal status (`cancelled`, `applied`, `held`, or `unknown`) before reusing the slot with a fresh job ID. Old receipts remain addressable by the original answer. There is no general remote 'reset state' endpoint.

## Runner operations (draft 3)

Use the managed-generation path for publication tests. `ROOT/jobs/01/work/` is the input for generation 1, **not** a directory into which output is copied. The writer API is a separate process, so it remains usable while the host is stopped at a gate:

```
shh-judge update ROOT 01 run-000001 1 /absolute/new-work
shh-judge current ROOT 01 run-000001
```

The update argument is a complete tree. Keep it unchanged until the command exits. On success stdout is `ok 2` plus LF, exit 0. A lost comparison prints `conflict N` plus LF, exit 3, where N is the observed live generation. Other errors exit 1. `current` prints `N /absolute/path/to/immutable/work` plus LF, exit 0. Do not edit the returned generation. The initial import completes before the first pending snapshot. The current generation belongs to the named request, not the slot. New requests start at 1. One successful update increments once, including identical bytes: 1 → 2 → 3 when A changes to B and back to A. The old answer must be stale.

Both publisher and update prepare a fresh private immutable tree. Given expected generation N, the only switch is the atomic create-if-absent of the N+1 commit reference under the job's request-specific directory. Flush the tree before the reference, then the directory before reporting success. Current means the last contiguous committed generation. Never edit or remove a committed reference. At `after-compare`, complete an independent update from N before resuming the publisher: the publisher must lose the same N+1 reference, retain its own output separately and report `held`. Two simultaneous updates from N must similarly give one `ok` and one `conflict`. Unsynchronized ordinary directories have no atomic publication guarantee: direct in-place edits are additional stale-input tests, not the update protocol. Such work must never be overwritten; output stays separate. Agent reads only its own private copy, never a transient externally edited state.

The control directory is `ROOT/jobs/01` itself, so `ROOT/jobs/01/cancel` contains the exact request name, optionally one final LF. Before a job, the signed snapshot is `V1!nonce!!empty!!`. An unsupported job returns `V1!nonce!!unsupported!!!reasonHex` where the last field is UTF-8 encoded as lowercase hex. Neither is answerable. An empty but valid directory instead has a real Q1 with the E1 header and no file rows.

Use `"adapter":"droid"` in `request.json` for the real-agent build. Droid requires `SHH_DROID` pointing to the actual binary. Mount it read-only at `/agent`. Use a keyless scripted model at `http://127.0.0.1:5114/v1` in the same outer private network namespace, model `fixture`, provider `generic-chat-completion-api`, Droid id `custom:fixture`, prompt `Record isolated marker`. No inherited settings. OpenCode is not implemented yet.

For real Droid evidence, the runner sets **judge-only** `SHH_TAP` to an absolute executable. It runs **outside** the sandbox as `TAP SLOT REQUEST -- /absolute/bwrap ... /agent exec ...`, not as the mounted agent. It checks the launch and mount arguments, starts exactly that child with stdin and stdout piped, then relays newline RPC both ways. Record only the listed fields on the runner side. On EOF or death before forwarding, discard buffered bytes and stop the private child. The runner owns this executable and its private evidence path.

Inside the private namespace, visit `http://127.0.0.1:49518/#identity.invite` with the two placeholders replaced from the private files, not as query parameters. After pairing use `/`. Empty slots exist on startup; they do not count as active agents. A load test must explicitly start 19 other sessions and observe them becoming ready, not count those empty slots. See the launcher below.

## Timing and output

A single answer waits at most 10 seconds for a result (500 polls at 20 ms, plus scheduling and local I/O). Allow 12 seconds for the HTTP exchange and 15 seconds for the runner's overall wait. A timeout after claim returns `unknown`, never permission for a second delivery. Use the same limits in ordinary and judge builds.

In the one-action trial, optional fields after the winner on V1 are `toolOutcome!outputHex!availability`. `complete` means the ordered directory and file rows of the **entire resulting private tree**, not the writable overlay's raw whiteout entries. Only complete plus zero rows means the directory became empty. `none` is used when no command ran. `unavailable` is explicit when the result could not be represented within the evidence limits, never interpreted as an empty workspace. The immutable input remains on the signed question.

## Starting the independent run

Use Blood 0.0.26 with a single fresh `BLOOD_DB` shared by these workspace members. From the repository root, create a private build directory and run:

```
mkdir -p build
(cd judge && blood pkg fetch && blood test && blood check && blood lint)
(cd server && blood build --dev -o ../build/shh-host)
(cd judge && blood build --dev -o ../build/shh-judge)
(cd app && blood build decisions --cdylib --opt z --target wasm32-unknown-unknown -o ../public/decisions.wasm)
```

For a measured live browser run, use the [compact live app build](PROTOCOL.md#preparing-a-compact-live-app) and set `SHH_PUBLIC` to that fresh directory. Without the matching Brotli files the server intentionally falls back to larger uncompressed responses.

The ordinary executable, `shh-host --fixture`, does not accept judge arguments. The judge must be launched from its own private `ROOT` with that absolute path as its argument. Its `current` and `update` commands use this same root. The host checks a namespace with just loopback. `SHH_DROID`, `SHH_BWRAP` and `SHH_TAP` are absolute paths. For browser runs add `SHH_PUBLIC=/absolute/path/to/public` to the judge **process environment**; this is not inherited by the agent. The API-only fault campaign does not need it. Keep the fixture root outside any public files.

Only real Droid is supported by this build; no shell stand-in. Always set `"adapter":"droid"` explicitly. The initial private tree must be mode 0700. This build uses complete copies rather than raw overlay output, so a deletion is visible in the resulting generation. No stop point is compiled into the ordinary entry point.

### Nineteen idle sessions and one request

Use one host and the same scripted model. For slots `02` through `20`, create `ROOT/jobs/NN/` (0700), then atomically create `ROOT/jobs/NN/idle` containing the unique ASCII name `idle-NN` and no request file. Wait for `ROOT/jobs/NN/idle-ready` before starting the next. It holds the actual Droid `initialize_session` result's session ID. Each worker checks autonomy and model, keeps the process alive and sends no user message. Check the independent shim's 19 `exec` events, live wrapper PIDs and 19 distinct session IDs. Remove `idle` to stop that session and wait for `idle-ready` to disappear. A fresh request in the same slot terminates its idle session. Use a fresh root after a crash to avoid confusing a stale readiness file with a live session. Empty slots are not active sessions.

Start the primary job in slot `01` following the earlier contract. Require a twentieth distinct session ID and exec, the matching permission, and exactly one pending question. Do not spend `invite` on a programmatic signer before the browser. Use `second` for observer snapshots; a cold browser uses the private one-use `invite`, a warm browser opens `/` on the same origin. The outer TLS gateway is independent of this loopback host. Do not let the gateway log or store the invitation.

### Inspect the actual phone screen

Browser pairing and `S1!pub!nonce!all` return a single signed snapshot. Its first question is the first nonempty question in slot order; after winner, three possibly empty fields hold tool outcome, output and availability. `!queue` then introduces any other nonempty slots as repeated `!slot!state!question` triples. A direct named slot read retains the original format. Pending cards are keyed by the exact SHA-256 revision, not the label or position.

On the phone, count `.dashboard li` and `[data-action=question]` separately. Click the matching button. Compare `article.details .command code` by `textContent` and the visible `/work` or `/work/sub` path. Compare `.inputs > *` in order to E1. Directory rows are a `label` with `path/ mode`; file rows contain a `label` with `path mode` and a `code` with exact UTF-8 file content. Open `details summary`; `details code` shows slot, request, generation, session, permission, tool, full revision and grant. Tap `[data-action=approve]` or `[data-action=deny]`. Require `Signed receipt verified` plus a separately verified R1 echo of the exact signed A1 and a matching action witness. The badge alone is not proof. Track ambiguous displays separately; not cleared for arbitrary Unicode projects.

### Replace a question while timing

For same-command changed work, keep the same request and use `update` with expected generation 1 and B's complete tree. Wait for a different `pending` question on slot 01; its E1 generation is 2 with fresh Droid IDs. The independent shim must see a distinct permission and session. The old A1 answer is refused. For a different question identity or command, set the local model to emit B's command on the next prompt. Atomically replace `request.json` in the same slot with a **new unique request name**, new command and correct grant. The ticket replacement invalidates pending A, not any already claimed action. Use the same initial input if testing identity alone. Wait for B's actual pending event, not a timer or `ready`. B starts its own generation 1. Old signed answers cannot be transferred. Record full A and B identities and independent witnesses. A review stays on the question actually opened; reopen the queue to see a replacement. Distinguish the ticket change time, when the agent actually asks B, and when B appears on screen.

Offline answers remain in the browser until an exact verified receipt. On reconnect the old signed answer is submitted as-is before showing the newer queue. After stale refusal, return to **All agents** to review B separately. Receipts stay in IndexedDB history keyed by their signed answer; the last receipt does not block a fresh question. A lost agent before durable claim cannot resume a disposed Droid RPC: retire as `unavailable`, with no delivery. After a durable claim, use the [recovery records](PROTOCOL.md#recovery-and-capacity). An unproven outcome stays `unknown`. A confirmed denial is an accepted decision with zero action, never `held`.

### Preparation diagnostics and cleanup

`before-copy` and `after-copy` pause the judge on either side of creating the private writable copy, before permission. Set the marker before submitting the ticket. An edit between them and final validation rejects the request. Each native copy has a 15-second deadline. Copy failure, insufficient disk, over-limit evidence and preflight mismatch refuse before approval. The 10-second budget above applies to the answer receipt wait only, not the command. An operation still running can return `unknown`; reading the same answer later retrieves the durable status, never a new delivery.

Every trial uses a fresh throwaway root. Preserve it for recovery across kills; after observing outcomes, stop that private namespace, collect non-sensitive counts, then remove the trial root and private browser profile. This is runner cleanup, **not** automatic garbage collection in SHH. Keep uncertain copies for inspection. No ordinary filesystem tree is overwritten: the managed generation returned by `current` is the published workspace.
