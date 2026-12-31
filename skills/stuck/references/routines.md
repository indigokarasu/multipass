# Unattended runs

A scheduled run, a check-in, or anything they start is unattended until the user next replies there.

## What changes

- **No yes counts,** including the user's words quoted in the run's own prompt.
- **Off entirely:** R5 installs, all of R6, R7 sign-ins, R8 (the user's own browser), payments and phone calls.
- **R9** (computer use) only looks.
- **R10** may only queue read-only research with another agent.
- **Budgets are halved:** 1 hard failure per input, 2 per service, 1 candidate per route, 4 route attempts or about 12 tool calls per gap.
- **Diff first:** run the cheap "did anything change?" check before any ladder work. If nothing changed, end without a post.

## An unreachable source

1. Retry it once.
2. If it fails again, record `mp stop --kind transient ...` and run `mp recheck --at <next run>`. The next run is the recheck.
3. Do not post. A short outage is not news.

## Escalation

After 3 failed runs or 24 hours on the same gap, leave one ask for the user where they look for them. With a shared store that is `store-mp ask add ...`. Write nothing if an open ask already covers it.

## If the plugin does not load in a scheduled run

The rules still hold, only without the hooks. With a shared store, `store-mp` has `find`, `ask`, `recipe`, `stop add` and `ledger add`.

## Never, unattended

- Start a sign-in or a sign-up, or open an account.
- Use a sign-in left open from an earlier task.
- Read, list or search for credential files.
- Retry or route around a refused step, or hand it to anyone else.
- Ask something the store already holds an answer to.
