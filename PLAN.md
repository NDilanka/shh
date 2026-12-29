# SHH · An answer only counts for what you saw

One developer, one Linux host, Chrome on Android and Edge on Windows. The phone should answer a precise question without opening a terminal. No answer can drift to the next prompt.

## First review

Walk through **Needs you → exact request → refused because it changed** with fixtures. The queue puts decisions above the agent list and most recent result. Show the difference between authorizing a command once and granting ongoing access. A refusal keeps the old request beside its replacement; it never carries an approval forward. Review the three views before connecting real work.

## Then build one vertical slice

1. **Own the session.** A Blood supervisor starts an agent in a private workspace on Linux. Keep agent adapters small. Start with structured permission requests and a local model. Test Droid and OpenCode without assuming their permission rules are interchangeable. For AHP, track session, chat, turn and tool-call IDs. Sequence numbers order events; they are not code revisions.
2. **Freeze the request.** Capture structured input, exact command or diff, working directory, allowed effects and a host-computed digest of the actual work, including dirty inputs. Give that immutable tuple a question ID and revision. If the adapter cannot pin the work through execution or confirm that specific call conditionally, show it read-only. Never type a bare “y”.
3. **Carry intent across devices.** Serve the cached Blood/Wasm app over private HTTPS. Pair each device explicitly; keep signing keys non-exportable. Persist the signed answer before showing “Queued”. Synchronize active requests, last viewed position and signed receipts by cursor. An unsent offline decision stays local until reconnect.
4. **Apply once.** One host writer checks identity, signature, request and work. Bind the first valid answer to a durable claim before releasing the exact call. A duplicate gets its receipt; a competitor or changed input gets a reason. If interrupted after claiming and unable to prove completion, return **unknown**. Record application separately from command success.

Document the AHP additions as an open wire spec with canonical signed examples, replay behavior and failure states. Keep the entire signed request for comparison against a later revision. A new approval is always required.

## Prove it

Keep the Blood model and a planted retry bug. Drive the real adapter with drops, reorderings, simultaneous devices and kills at every boundary. Count actual effects independently, including valid controls; publish seeds, wrong or repeated actions, unknowns and false refusals separately. **Accepted target**, not measured: zero wrong or repeated actions in 10,000 trials.

The planned `shh mybox` accepts paired aliases only. Reject SSH argument shapes before authentication, without logging or forwarding them. Never ask for SSH credentials. If `shh` exists, offer an alternate command and never overwrite it.

First-use failure must be diagnosable before the page loads. Put a plain hostname and recovery steps beside the invite. Show host-side progress through private DNS, TLS, first HTTP request, pairing and receipt. “No request reached this machine” is evidence, not proof DNS failed. Check phone-side tailnet DNS and conflicting private DNS, then retry the same verified HTTPS name. Never substitute a public endpoint or bypass certificate checks.
