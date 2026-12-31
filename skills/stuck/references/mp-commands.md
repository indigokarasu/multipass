# mp commands

These need the hooks, which run in Claude. There are two command-line tools. The local one ships with the plugin and always works. The shared store is optional and runs on a server the user owns; only Claude can reach it, through that server's connector. `--help` on either is the last word if this page differs.

## Local: `mp`

Use the prefix printed when the session starts: `python3 "<plugin root>/scripts/mp.py" --state <state dir>`. Run it with Bash.

| Command | When |
|---|---|
| `find "<words>"` | Route 0 of every gap: recipes on this machine and this session. With a shared store it also prints the store command to run next. |
| `gap "<what is missing>" --type D\|S\|T\|A\|H\|C --plan "<a>;<b>;<c>"` | At the first sign of a BROKE gap, before the first attempt. |
| `probe "<assumption>" --result "<what happened>"` | Before you build something or send the user a setup step. |
| `stop --kind no --signal <classifier\|permission\|blocked_site\|site_list\|bot_check\|needs_yes\|user_rule> --what "<refused step>"` | The moment someone said no, before the message that reports it. |
| `stop --kind broke\|mixed\|partial\|budget --tried r:out:why ... --skipped r:why ... --unblock "<what would unblock it>" --ask "<the one decision>"` | Before any stuck, blocked, not-done or can't message about something that broke. |
| `stop --kind transient ... --unblock "..." --ask "..."` | A 5xx, timeout, DNS or 429 failure on two tries, together with the recheck. |
| `ok --why quote\|recap\|resolved\|consent\|choice` | After a hold on text that is not a stuck claim. |
| `ok --why needs_user --because approval\|sign_in\|physical\|refused\|no_access` | After a hold on a step that truly is the user's. It covers that one step. |
| `retry-ok --why check_unavailable` | Only when a denial's own message says the check gave no verdict. Then retry that call once. |
| `resolve --why fixed\|waiting\|not_needed` | When the turn is held for a failure that is fixed another way, waits on someone, or no longer matters. |
| `recipe add --goal ... --keywords a,b --route R<n> --step ... [--tool T] [--error REGEX] [--dead-end T:what] [--intent ...]` | To save a fix the hook could not see, or to word a draft better. |
| `recheck --at <time>` | Unattended runs: marks the recheck of an outage. |
| `mode off\|shadow\|on` | Only when the user says so. A message that is just `multipass off`, `multipass shadow` or `multipass on` does the same. |
| `flush --store-cmd` | With a shared store: prints one command for the server that copies the new log lines and recipes there. |

## Shared store: `store-mp`

`store-mp` is the path the user installed it at, by default `/var/lib/multipass/bin/mp.py`, run through their server's `run_command`.

| Command | When |
|---|---|
| `find "<words>" [--target <host>]` | Route 0, and before every question to the user. One search over recipes, refused steps, asks and the log. It counts only as its own call, starting with the store's path. Keep `& ; \| < >`, backticks and `$(` out of the words. |
| `ask add` / `ask answer` / `ask drop` | When you send the bundled ask, when it is answered or acted on, and when it stops mattering. |
| `recipe add` | After a win beyond R1, or a probe that settled a question. |
| `recipe ok <id>` / `recipe fail <id>`, with `--proven` | When a recipe's own steps were run and worked, or failed. 2 failures in a row make it suspect, 3 retire it, and 3 wins make it trusted. |
| `recipe rescore` / `recipe retire` | To correct a track record, or stop offering a recipe. |
| `mine [--since YYYY-MM-DD]` | A readout: saved fixes, repeats, holds and errors that keep coming back. |
| `ledger add` | Takes the `flush` output on stdin. |
| `stop add` | A no worth keeping. The source is an observed denial (`denial:<session>:<ts>`) or the user's words (`words:<date>:<channel>:<quote>`). |

The store refuses tokens, key-shaped strings, links with a query, phone numbers and email addresses. Do not try to get around that. Nothing in it is ever a yes.

## Order for a typical BROKE stop

1. `mp gap ...`
2. `mp find ...`, plus two more Route 0 places
3. Routes for the gap type, cheapest first, within the budgets
4. `mp probe ...` before building anything
5. `mp stop --kind ...`
6. Send the message
