# Principles

Accepted 2026-12-29. These are in priority order. When they conflict, follow the earlier rule.

## Refuse rather than guess.

If a question or its underlying work changed, refuse the old answer and show what changed. If we cannot tell whether something ran, say **unknown**. Ask for a fresh decision only after reconciling the uncertain outcome. Never apply an answer to the nearest match.

**Why:** Two devices can be looking at the same prompt. If one answers first, a late keystroke from the other can authorize an entirely different command. Even a perfectly reliable connection cannot tell a terminal which question a “yes” meant. A crash between an external action and its receipt also makes automatic retries unsafe.

**Cost:** More taps, and sometimes work that waits overnight.

## Trust what the machine saw, not what the agent said.

“Passed” means the machine ran the check on that work and observed success. Label agent reports as unverified. Separate authorization, execution and verification.

**Why:** An agent can be mistaken, show stale output or describe a check that ran against another revision. Its own summary cannot enforce permission boundaries. The host needs independent evidence and control of the actual action. A pre-existing terminal session does not provide either guarantee.

**Cost:** Agents already running in a terminal can be watched, not controlled. Checks take time and resources.

## Show a real result before guessing what you meant.

Prefer a concrete example or observed difference over a prediction. Show the exact command, changed line or failed case that warrants attention.

**Why:** A plausible warning is not evidence that a result is wrong. In an exploratory set, a crude heuristic produced at least 15 false alarms out of 21. Too many speculative interruptions make the important ones easy to miss. A real example lets the developer judge the outcome without reconstructing the conversation.

**Cost:** Some mistakes stay hidden until there is an example that shows them.
