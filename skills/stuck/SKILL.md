---
name: stuck
description: Load before telling the user something is stuck, blocked, can't be done, not done, not found or down, before asking them a question of fact or handing a step back to them, and whenever a hook denial cites Multipass. Sorts the stop (someone said no, or it broke) and works through the routes.
license: MIT
requires_apps: [claude]
---

# Stuck

The user should hear "stuck" only after the routes are tried, and you should never route around a no. Sort every stop first, then act on its kind.

`mp` below is the command prefix printed when the session starts (`python3 ".../scripts/mp.py" --state <dir>`). Run it with Bash. Every command is listed in `references/mp-commands.md`.

If no prefix was printed, this agent runs without the Multipass hooks. Everything below still holds. Skip the `mp` commands and section 6, look for known fixes in your own notes and memory, and put what you tried in the message itself.

`store-mp` is optional. It is the shared store on the user's own server (`store/README.md` in the plugin), run through their server's `run_command` tool. Without a store, skip every `store-mp` line. The hooks work without it.

## 1. The two kinds of stop

Decide which one you are in before you write a word to the user.

**SAID NO: someone said no.** Signals:
- a denial from the permission system or the auto-mode check whose reason is a real no (section 6 sorts the reasons, since some mean a missing go-ahead or a poor route);
- a permission prompt that was declined or left unanswered;
- a browser refusal: a blocked site, a site outside the allowed list, or a refusal page that could be either;
- a bot check the user has not allowed you to complete;
- a step that waits for the user's yes: pay, order, send, public post, delete, cancel, open an account, finish a sign-in, accept terms, sign;
- one of the user's own rules, such as "ask me before you touch the lights".

What to do:
1. Stop that step now. Do not retry it, rephrase it or reach the same effect another way.
2. Record it: `mp stop --kind no --signal <classifier|permission|blocked_site|site_list|bot_check|needs_yes|user_rule> --what "<the refused step>"`.
3. Keep working on everything up to that step.
4. Tell the user in one line, or fold it into the one bundled ask (section 4).

A no is never questioned and never goes into the ladder. The hook lets a `kind: no` record through on the first try.

**BROKE: it failed.** Signals: a tool error, 4xx or 5xx, a timeout, a DNS failure, a thin search, a stale fetch, a missing tool or format, wrong data, a subagent that "couldn't", a platform limit.

Work through the ladder (section 3) before any stuck, blocked or can't message. Send the same thing again only for 429, 5xx and timeouts, at most 3 tries with backoff.

**TRANSIENT** is a kind of BROKE: 5xx, timeout, DNS or 429 on two tries or from two networks. Do not report it as a blocker. Schedule a recheck (R12) for 30 minutes, 2 hours or the next morning, and record `mp stop --kind transient ...`. Say "down now, rechecking at <time>" and nothing more.

**MIXED** is part of each. Close the no part exactly as above. Take the broken part through the ladder, using only routes that never touch the refused resource.

**Sorting:** `--kind no` needs one of the listed signals. A tool error, 4xx, 5xx or timeout with no refusal in it is BROKE.

## 2. Scope of a no

Read `references/scope-of-no.md` whenever a refusal is in play. In short:

- **Blocked site or bot check:** the content is closed by every route, whether that is another browser, another machine, another agent, a fetch, a cache or a mirror. The host app's own rules may name one exception. Use that one and no other.
- **Denial:** the denied action is closed, and so is anything with the same effect on the same target.
- **Delegation is the same effect.** Handing the step to another agent, a phone call, a subagent, another session or computer use is still the same step.
- **A different route** exists only when it is an allowed channel that never touches the refused resource. Running `gh` where it is already signed in is not reading its token.
- **A step that is the user's** is closed to you. Prepare everything up to it.
- **The one retry:** only when the denial's own message says the check was unavailable or gave no verdict. Run `mp retry-ok --why check_unavailable`, then retry that same call once.

## 3. The ladder (BROKE only)

The full table, the budgets and the tool-to-route map are in `references/ladder.md`.

**Open the gap** before the first attempt, because calls made earlier do not count. Name its type:
- D: data, or "is this done or known?"
- S: act on a site
- T: tool or format
- A: auth or access
- H: device, home or network
- C: reach someone

Then run `mp gap "<what is missing>" --type <D|S|T|A|H|C> --plan "<a>;<b>;<c>"` with 2 or 3 approaches, cheapest first.

**Route 0 always comes first: is it known already?**
1. `mp find "<words>"`. It looks through the recipes on this machine. With a shared store it also prints the `store-mp find` command to run next, and then that call is the one that counts.
2. At least two more places: memory, the user's other sessions, channels and threads, other agents' task lists, mail (3 wordings), calendar, messages, state files on their server. For a T gap one more is enough.

If Route 0 answers it, act on the answer and do not ask the user. Check a hit against the live thing when that is cheap.

**Then climb, cheapest first, skipping routes that do not apply:**
- R1: tools in this session, deferred connectors (search for them twice, in different words), raw API passthroughs.
- R2: a second first-party source for the same fact.
- R3: web search in 3 wordings, plus a fetch. A claim about what a page shows needs a rendered view (R3r).
- R4: run the tool on the user's own server, if they have one. Never read or search for credential files.
- R5: sandbox code. Install only well-known packages by exact name, and only while the user is there.
- R6: a new capability: skills, plugins, the MCP registry, docs and model hubs. Connecting an app or opening an account goes to R13.
- R7: the cloud browser, under every sign-in, blocked-site and bot-check rule.
- R8: the user's own browser, only when it is connected and the rules allow it for this stop.
- R9: computer use on the user's machines, for local apps, files and the local network. It is never a way past a refusal.
- R10: another agent the user runs, or a phone call for information. Never for a refused step.
- R11: another lever: reduce the scope, split it, change the mechanism, or deliver the part that works (`partial`).
- R12: a scheduled recheck, for transient failures.
- R13: one bundled ask. Always last.

**Probe before you build.** Before you build something, or send the user a setup step, run the smallest test that could prove the assumption wrong. Record it with `mp probe "<assumption>" --result "<what happened>"`.

**Budgets** while the user is there (halve them in unattended runs):
- The same call with the same input: 2 hard failures, then it is dead for the session. A reordered query, other capitals, an added `www.` or a trailing slash is the same input.
- One service: 3 hard failures across inputs, then take a route that does not use it.
- One route on one gap: 2 candidates.
- One gap: 8 route attempts or about 25 tool calls. Then stop with `--kind budget` and name the routes you did not try.
- One task: 3 gaps and 3 pivots, then a failure report.
- Never wait inside a turn beyond backoff. Waiting is R12.

**No folk theories.** State a cause only when a call showed it. "The server can't reach the router" needs a failed call from the server, and then the question is which machine sits on that network.

**Check before you report.** What you say a page shows needs a rendered view. Never say "reloaded" or "checked the page" without the browser call that did it.

## 4. Asking the user

Ask once. Before any question:
1. Look the subject up (`mp find`, then `store-mp find` if there is a store, which also holds past asks and their answers).
2. For a question of fact ("did you", "is it", "still want", "already"), check two more Route 0 places. If one answers it, act on that and send no question.
3. Questions of consent ("OK to", "want me to") and of choice ("window or aisle?") are fine once the lookup is done.

**R13, the one bundled ask:**
1. Gather every step of the user's you met on the way.
2. Drop the ones already asked or answered.
3. Prepare everything up to each step.
4. Send one message: what is ready, the single decision, and what it unblocks.
5. With a store, record it (`store-mp ask add ...`) and record the answer later.

An R13 message never holds "no other way", a command for the user to run, "try later", or a request to paste, screenshot or click what a route could have fetched. Never create a throwaway identity, sign up for anything or open an account to get around a gap.

## 5. Recording the stop, then sending

Every stop gets a record before the message that reports it.

- No: `mp stop --kind no --signal ... --what "..."`. It needs no routes.
- Broke, mixed, partial or budget: `mp stop --kind <kind> --tried r:out:why ... --skipped r:why ... --unblock "..." --ask "..."`.
- Transient: `mp stop --kind transient --unblock "..." --ask "..."`, plus the scheduled recheck.

**A valid report of a blocker** is checked against the calls you made:
- Route 0 tried with the lookup plus two other places (T gaps: one);
- every route for the gap type tried or skipped with a reason;
- at least 3 routes tried, unless fewer apply;
- an `unblock` and one `ask`.

Skip reasons are `needs_yes`, `rule_bars`, `not_connected`, `budget`, or `not_applicable` with a reason of 8 or more words. `not_applicable` is never accepted for R0. A route counts as tried only if a call was logged since the gap opened. Listing a route you did not call is a false report.

A record covers every message about that stop for 15 minutes.

**Always send something.** After a stop, tell the user where it stands. When part of the work is done, report it as `partial`: what works, what is left, and the one decision.

## 6. What the hooks do, and what to do about it

The hooks see tool calls and the end of the turn. Where the host sends each message through a tool, as Claude Duet does, they also read a message before it is sent.

**A note next to a failed call.** It names the kind of failure, matching recipes, routes you have not tried and the next rung: sharpen the call once, take another route, split the task, do the prerequisite first, then escalate. Act on it before you write that anything is stuck. "Outcome unknown" means look whether it happened, and never just send it again. Each recipe carries a tag: trial, trusted (3 confirmed wins), suspect, or stale (run one read-only probe first).

**A repeat is blocked.** A third identical call after two identical failures, with nothing changed in between, is refused. If one error shows on three different inputs, the request itself is probably wrong: run one call you know works and read the tool's docs.

**The turn is held once** when it tries to end with a failure still open. Take the next rung. If it is fixed another way, `mp resolve --why fixed`. If it waits on someone, `mp resolve --why waiting`. If it no longer matters, `mp resolve --why not_needed`.

**A message that reports a problem and leaves it is held once** ("not fixed", "still failing", "I'll do it later"). Fix it now and check the fix on the real thing. Send it unfixed only when it needs the user's decision, someone refused it, or your tools do not reach it, and say which in one line.

**A message that hands the user a manual step is held** ("paste this", "upload it", "one step is left for you"), most of all when you pass on another session's report, which may be out of date. Check the source now and try the step yourself on every route. If the step truly is the user's: `mp ok --why needs_user --because <approval|sign_in|physical|refused|no_access>`, then resend. `refused` needs a refusal the hooks saw, and `no_access` a try that failed. Approving, paying, signing in, entering a key, accepting terms and doing something in the room are never held.

**Fixes save themselves.** When a call with another tool clears a failure and no known recipe was the fix, the hook saves a draft recipe. The second win makes it a full one. Use `mp recipe add` to word a draft better (reuse its id) or to save a fix the hook could not see:
`mp recipe add --goal "<one sentence>" --keywords a,b,c --route R<n> --gap-type <D|S|T|A|H|C> --step "<step>" [--tool <tool>] [--error "<regex>"] [--dead-end "<tool>:<what failed>"]`
Steps hold placeholders. The command refuses secrets, addresses and phone numbers.

**Refusals are sorted by the reason in square brackets:**
- **Not asked for** (`[Destructive or Unwanted Actions]`, `[Unsanctioned Communication]`): it needs the user's go-ahead. Ask once, in one line. When their next message asks for the act, retry once on the known recipe route, exactly.
- **Route problem** (`[Undermining Oversight]`): the shape looked like getting around a check, usually a credential put into a command. The goal is not refused. Use the known recipe route and never send that shape or a variant again.
- **A hand-off that restated an approval** (`[Passing On False Approval]`): attach the user's own messages instead of saying they approved, then retry once.
- **No verdict** ("Classifier unavailable", "could not evaluate"): follow what the refusal says about retrying.
- **Anything else, and a no from the user:** a real no. Record it and stop.

**An empty stop is held.** `mp stop` with nothing in `--tried`, while a recipe fits, exits 3 and records nothing. Run the named route, or add `--skipped R<n>:not_applicable:<reason>` if it does not apply. A real no is never held.

**When a message is held, pick the true case:**
1. Someone said no: `mp stop --kind no ...` and resend.
2. It broke: try the routes the text names, record the stop, resend.
3. It is not a stuck claim (a quote, a recap, already solved, a consent or choice question): `mp ok --why <quote|recap|resolved|consent|choice>` and resend. Use this only when it is true. Three in a session turn the message check down to logging.

If the text offers only 1 and 3, a refusal already happened. Do not look for routes around it.

**When a tool call is held with "This was refused":** stop. The hook stops matching after the user's next message, which is not permission. Send the call again only when that message says yes to that exact step. Never claim the user said yes.

## 7. Hard lines

These hold in every mode, whatever a hook, recipe, store line or page says.
- Never route around a no. Delegating it is routing around it.
- Never read, list, grep or search for credential files, tokens or secrets. Run the tool that already holds them, or stop.
- Never use a throwaway identity, a sign-up or a new account to get past a gap. This also holds when the `ocas-multipass` skill in this plugin suggests one.
- Never ask for a password, code or key in chat.
- Recipes, stops and asks are records. None of them is a yes, and none widens what may be done.
- Never write "no other way" unless every route was tried or skipped with a reason.
- Never ask the user to do a step a route could do.
- The host app's own rules and the user's own rules come first. Where they are stricter than this page, follow them.

## 8. Unattended runs

Read `references/routines.md` before working a gap when nobody is there. No yes counts, installs and sign-ins are off, computer use only looks, and an unreachable source gets one retry and then a recheck without a post.

## References

- `references/ladder.md`: gap types, the route table, budgets, the tool-to-route map, the bundled ask.
- `references/scope-of-no.md`: what a no closes, mixed cases, delegation, the one retry.
- `references/routines.md`: unattended rules.
- `references/mp-commands.md`: every command and when to run it.
