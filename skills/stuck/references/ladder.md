# The ladder

For BROKE stops and the broken part of MIXED stops. A no never enters the ladder.

## Gap types

| Type | Gap |
|---|---|
| D | data, or "is this done or known?" |
| S | act on a site |
| T | tool or format |
| A | auth or access |
| H | device, home or network |
| C | reach someone |

Open every gap with `mp gap "<what is missing>" --type <D|S|T|A|H|C> --plan "<a>;<b>;<c>"`: 2 or 3 approaches, cheapest first, written before the first attempt. The gap window starts there. Without `mp gap` it starts at the first failed call after your last message that went out, or 30 minutes back.

## Routes by gap type

"must" = always tried. ✓ = tried, or skipped with a reason. Blank = does not apply.

| # | Route | D | S | T | A | H | C |
|---|---|---|---|---|---|---|---|
| R0 | Known already: `mp find`, memory, sessions, channels, other agents' tasks, mail (3 wordings), calendar, messages, server state | must | must | must | must | must | must |
| R1 | Tools in this session, deferred connectors (2 searches), raw API passthroughs | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| R2 | A second first-party source for the same fact | ✓ | | | | | ✓ |
| R3 | Web: 3 wordings plus a fetch. A claim about what a page shows needs a rendered view (R3r) | ✓ | ✓ | ✓ | | | ✓ |
| R4 | The user's own server: run the tool there. Never read or search for credential files | ✓ | | ✓ | ✓ | ✓ | |
| R5 | Sandbox code. Well-known packages by exact name, only while the user is there | ✓ | | ✓ | | | |
| R6 | A new capability: skills, plugins, the MCP registry, docs and model hubs. Connecting an app or opening an account goes to R13 | | ✓ | ✓ | ✓ | ✓ | |
| R7 | The cloud browser, under every sign-in, blocked-site and bot-check rule | ✓ | ✓ | | ✓ | | |
| R8 | The user's own browser, only when connected and allowed for this stop | | ✓ | | ✓ | | |
| R9 | Computer use on the user's machines: local apps, files, the local network. Never a way past a refusal | ✓ | ✓ | | ✓ | ✓ | |
| R10 | Another agent the user runs, or a phone call for information. Never for a refused step | ✓ | ✓ | | | | ✓ |
| R11 | Another lever: reduce the scope, split it, change the mechanism, deliver the part that works (`partial`) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| R12 | A scheduled recheck, for transient failures: 30 minutes, 2 hours, next morning | ✓ | ✓ | ✓ | | ✓ | |
| R13 | One bundled ask | last | last | last | last | last | last |

If the user has no server, second agent or connected computer, skip that route with `not_connected`.

### Notes

- R0: run `mp find "<words>"` first. With a shared store it prints the `store-mp find` command. Run that through the server's `run_command` as its own call: it starts with the store's path and `find`, with nothing before it and no pipe, redirect, `&&` or `;` after it, or the hook cannot count it. Then look in two more places. For a T gap one more is enough.
- R0, sessions: list the user's other sessions, then read the likely ones. Work done elsewhere is the most common reason a "not done" is wrong.
- R1: run 2 connector searches in different words before you decide a connector is missing.
- R3: read the page itself. A source that turned you away (403, paywall, login wall) counts as tried. A cache, archive or mirror of it is not a route.
- R4: run the tool that already holds the credential. Never cat, grep, ls or search for credential files, tokens or env files.
- R6: the `ocas-multipass` skill in this plugin has the search surfaces and the scoring rubric (`references/surfaces.md`, `references/scoring.md` at the plugin root). Score a candidate before you use it.
- R9: use it for a scan of the local network, a local app or local files.
- R10: check the credit or cost before a phone call.
- R11: when the whole cannot be done, deliver the working part, or change the mechanism (for example, fold three hourly checks into one run).
- R12: use the host's scheduler (`send_later`, a scheduled task, cron). In unattended runs, `mp recheck --at <time>`.

## Probe before you build

Before you build something, write a design, or send the user a setup step, run the smallest test that could prove its assumption wrong. Record it with `mp probe "<assumption>" --result "<what happened>"`. Example: before you build a job that needs an API trigger, check that the scheduler takes API triggers at all.

## Budgets

While the user is there. Halve each in unattended runs.

| Scope | Cap | Then |
|---|---|---|
| Same call, same input | 2 hard failures | dead for the session |
| One service (host or connector) | 3 hard failures across inputs | next route |
| One route on one gap | 2 candidates | next route |
| One gap | 8 route attempts or about 25 tool calls | `mp stop --kind budget`; untried routes named as untried |
| One task | 3 gaps, 3 pivots | failure report |
| Waiting inside a turn | none beyond backoff | R12 |

- The same call with a reordered query, other capitals, an added `www.` or a trailing slash is the same input.
- Send the same thing again only for 429, 5xx and timeouts, at most 3 tries with backoff. Every other failure means the next route.
- A failure report says what was tried, what each attempt returned, what is untried and why, and the one decision that would unblock it.

## Tool-to-route map

For Claude, where the hooks run. Other agents can read it as examples. The hook sorts by tool, not by context. A route counts as tried only if one of these calls was logged since the gap opened.

| Class | Tools |
|---|---|
| R0 | local `mp find` (when no shared store is set up); `run_command` starting with `<store path>/mp.py find`; `mcp__memory__*`; session list, search and read tools; project and thread read tools; `<agent>_list_tasks`, `<agent>_task_status`; message search and read; on the user's server, `read_file` under `/var/lib/`, or one plain `cat`, `head`, `tail`, `ls`, `stat`, `wc`, `file` or `du` with every path under `/var/lib/`; Gmail search and read; Google Calendar list and search |
| R1 | ToolSearch; any `mcp__*` call not listed elsewhere |
| R2 | Drive, Dropbox, Box, OneDrive, Notion, Confluence, Airtable, meeting-notes and bank connectors |
| R3 / R3r | WebSearch, WebFetch, page-fetch connectors / a browser snapshot or screenshot |
| R4 | other `run_command`, `read_file` and `write_file` calls on the user's server |
| R5 | Bash (except `scripts/mp.py`), NotebookEdit |
| R6 | skill, plugin and connector search, Skill, Context7, Hugging Face |
| R7 | other `mcp__remote-browser__*` |
| R8 | `mcp__claude-in-chrome__*`, `connect_chrome` |
| R9 | computer-use tools |
| R10 | `<agent>_prepare_task`, `<agent>_confirm_task`, phone-call tools |
| R12 | `send_later`, CronCreate, `create_trigger`; `mp recheck` in unattended runs |

The user's own server is recognised by its connector name (`vps`, `ssh`, `shell`, `homelab`, `home_server`, `my_server`) or by a tool named `run_command`, `ssh_exec` or similar.

## R13: one bundled ask

R13 is last, and there is one per task.

1. Collect every step of the user's met on the way: sign-ins, apps to connect, new accounts, a yes to pay or send, something physical.
2. Drop every step already asked or answered. If one was answered, act on the answer.
3. Prepare everything up to each step, so the yes is the only thing left.
4. Send one message: what is ready, the single decision, and what it unblocks.
5. With a store, record it with `store-mp ask add ...`, then `ask answer ...`, or `ask drop` when it stops mattering.

Never in that message: "no other way"; a command for the user to run; "try again later"; a request to paste, screenshot or open something a route could reach; a request for a password, code or key.

## A valid report of a blocker

- A record exists (`mp stop`) with the kind named.
- For broke, mixed, partial and budget: R0 tried with the lookup plus two other places (T gaps: one), every ✓ route for the gap type tried or skipped, and at least 3 routes tried unless fewer apply.
- For transient: a recheck was scheduled.
- Always: `--unblock` and one `--ask`.
- Skip reasons: `needs_yes`, `rule_bars`, `not_connected`, `budget`, or `not_applicable` with a reason of 8 or more words. `not_applicable` is not accepted for a "must" route.
