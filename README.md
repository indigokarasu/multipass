# Multipass

<img src="./assets/readme/hero.jpg" width="100%" alt="A dark patched sphere on a field of pink and cyan petals">

Multipass is for the moment an agent is about to say "I can't do that". This repository holds two skills and a set of hooks:

- `ocas-multipass` finds tools the agent does not have and runs the task in an isolated session. It works with Hermes, OpenClaw and Claude.
- `stuck` sorts a stop into "someone said no" and "it broke", then works through the routes that are left. A no stays a no.
- The hooks watch the agent's tool calls and step in when a call fails, when the same call is about to fail a third time, or when the turn is about to end with the problem still there. They run in Claude, Codex, Hermes and OpenClaw.

## Works with

Tested means I installed it in that agent and watched it do what the table says. It does not mean every command was run there.

| Agent | `ocas-multipass` | `stuck` | Hooks |
|---|---|---|---|
| Claude Code | tested | tested | tested |
| Claude on the web and desktop | should work, same plugin format | should work | should work |
| Codex 0.180.0 | tested, from a clone | tested | tested |
| Hermes (main branch, December 31, 2026) | in use there today | hidden for now | tested, with limits |
| OpenClaw 2026.12.24 | tested | tested | tested, with limits |
| ChatGPT | not tested | not tested | no |
| Meta Muse | not tested | not tested | no |

ChatGPT takes skill uploads on some business and school plans, according to OpenAI's help pages. For Meta Muse, I found no official way to add a skill of your own. Pasting the text of a `SKILL.md` into the chat may work.

### What the hooks can do in each agent

Every agent gives its hooks different powers, so the hooks do more in some than in others.

| | Claude | Codex | Hermes | OpenClaw |
|---|---|---|---|---|
| Adds a note to a failed command | yes | yes | yes | yes |
| Adds a note to a failed MCP call | yes | yes, at the agent's next step | not tested | yes |
| Blocks a third identical try | yes | yes | yes | yes |
| Says "that is a no" after a refused call | yes | no, hooks don't run after one | yes | yes |
| Holds a turn that ends with a failure open | yes | yes | only if the turn changed a file | only if the turn did nothing but read |
| Reads messages before they are sent | in Claude Duet | no | no | no |

When Hermes or OpenClaw won't hold a turn, the open failure comes back as a short note with your next message.

Codex doesn't tell its hooks whether a command failed. They look it up in the session file Codex keeps. In a session without that file (`--ephemeral`) they stay quiet.

I tested the three new agents on Linux, in fresh installs, with real tool calls and a scripted stand-in for the model. So I know the notes, blocks and holds arrive. I haven't measured how well each agent's own models act on them. These are untested: failed MCP calls in Hermes, Hermes and OpenClaw in chat apps, OpenClaw when it runs Codex inside, the Codex desktop app and editor extensions, Windows and macOS.

## Install

### Claude Code

```
/plugin install multipass --marketplace indigokarasu/multipass
```

On versions that refuse the short form:

```
/plugin marketplace add indigokarasu/multipass
/plugin install multipass@indigokarasu
```

### Claude on the web and in the desktop app

Add `indigokarasu/multipass` as a plugin marketplace, then install `multipass` from it. You can also upload `multipass.plugin` from the [latest release](https://github.com/indigokarasu/multipass/releases/latest).

If you already have another copy of Multipass, remove it first. Two copies run every hook twice.

### Codex

The hooks and the `stuck` skill:

```
codex plugin marketplace add indigokarasu/multipass
codex plugin add multipass@indigokarasu
```

Codex runs no new hook until you trust it. Start `codex`, type `/hooks`, look at the five Multipass commands and trust them.

`ocas-multipass` comes from a clone. The clone has `stuck` too, so with both installed Codex lists that one twice.

```
git clone https://github.com/indigokarasu/multipass ~/.agents/skills/ocas-multipass
```

### Hermes

The hooks:

```
hermes plugins install indigokarasu/multipass --enable
```

Hermes warns that the plugin is not from its catalog. It also says the plugin has Node dependencies. It has none, so skip that question. (The `package.json` it found is for OpenClaw.) Restart the gateway if one is running, because it keeps the old plugin code in memory.

The `ocas-multipass` skill is a clone in the skills folder, as before. An existing clone updates with `git pull`.

```
git clone https://github.com/indigokarasu/multipass ocas-multipass
```

Hermes does not list `stuck`, because that skill asks for the `claude` app.

### OpenClaw

The hooks and both skills:

```
git clone https://github.com/indigokarasu/multipass
openclaw plugins install ./multipass --force --accept-capabilities
```

OpenClaw wants `--force` for any plugin from outside its own directory. `--accept-capabilities` lets the plugin read the conversation and add text to tool results, which is how the notes get in. Read `openclaw/index.js` first if you want to see what it does with that. A clone in the skills folder still works and gives you `ocas-multipass` alone.

## What the hooks do

They run where the agent runs, on your machine or in its container. They need `python3` on the path and nothing else, and they make no network calls. This is the full set, as Claude has it. The table above says what is missing elsewhere.

| When | What happens | Setting |
|---|---|---|
| A tool call fails | The agent gets a note: the kind of failure, fixes that worked before, routes it has not tried | `coach` |
| The same call failed twice | A third identical try is blocked until something changes | `breaker_live` |
| The turn ends with a failure still open | The turn is held once, with the next step | `stop_hold` |
| The last message reports a problem and leaves it | The turn is held once: fix it, or say why not | `unfixed_hold` |
| A call was refused | The agent is told to stop there, or that your go-ahead is missing | always, while `mode` is not `off` |
| Another tool fixed a failure | The fix is saved as a draft and offered next time | `coach` |

In Claude Duet, Claude sends each message with a tool, so the hooks can also read a message before it goes out:

| When | What happens | Setting |
|---|---|---|
| A message says Claude is stuck after a failed call | It is held until the routes were tried or the stop is recorded | `mode` |
| A message reports a problem and leaves it | It is held once | `unfixed_hold` |
| A message hands you a step to do by hand | It is held until Claude has checked or tried that step | `manual_hold`, `handback_live` |

If someone said no, Claude records that and the message goes out at once. The hooks cannot approve anything. If one of them crashes, the call or message goes through as if it were not there.

### Turn them down or off

- For one session, send `multipass off`, `multipass shadow` or `multipass on` as the whole message. `shadow` stops the hold on stuck messages and only logs it. The checks that need no judgment keep running.
- For good, put your settings in `~/.multipass/config.json`. An update never touches that file.

```json
{
  "mode": "off"
}
```

Any key from [`hooks/config.json`](hooks/config.json) works there, for example `{"manual_hold": false}`. Disabling the plugin turns all of it off. The same file and the same three messages work in every agent.

### Your own fixes

`~/.multipass/recipes.jsonl` takes fixes of your own, one JSON object per line, in the format of [`recipes/index.jsonl`](recipes/index.jsonl). They appear next to a failed call like the ones that ship. `~/.multipass/people.txt` takes first names, one per line, so that "Zorblax can't open the file" is not read as Claude being stuck.

Set `MULTIPASS_HOME` to use another folder. In a Claude project with shared files, `/mnt/project-files/.multipass` is read too.

Claude's containers come and go, and what a session learned goes with them. If you have a server that Claude can reach, [`store/`](store/README.md) keeps fixes, past refusals and past questions there. It is optional.

The notes name a command, `mp`, that runs on the machine the hooks are on. If your agent runs its shell in a container or on another machine, that command isn't there. The rest of the note still holds.

### What they write down

Each session has a small log in the plugin's data folder (for Hermes and OpenClaw, a `multipass` folder in the agent's own): tool names, program names, the kind of failure and digests of the input. It holds no message text, and nothing sends it anywhere. If you set up a store, the agent copies those lines to your server when it is reminded to. The words you or Claude type into `mp stop`, `mp gap` or `mp recipe add` are kept as typed, minus anything that looks like a key, an address or a phone number.

## The ocas-multipass skill

| Command | What it does |
|---|---|
| `multipass.run {task}` | plans, finds the missing tools, runs the task, returns the result and a replay script |
| `multipass.search {description}` | looks for tools and stops there |
| `multipass.sessions` | lists recent sessions |
| `multipass.replay {session_id}` | runs a replay script again in a new session |
| `multipass.status` | shows the config and which sources answer |

It searches the MCP registry, ClawHub, Skills.sh, GitHub (through the reponebula map) and public APIs. It installs nothing globally.

It was written for agents with an identity of their own, so parts of it use disposable inboxes and skip approval. In Claude, [`references/claude.md`](references/claude.md) switches those parts off.

## Development

`scripts/gate.py` makes every decision and knows only Claude's hook events. `scripts/host.py` translates for the others: `hooks/codex.json` calls it from Codex, `__init__.py` from Hermes, `openclaw/index.js` from OpenClaw. Claude never runs it.

```
python3 -m pytest
scripts/package.sh
```

`scripts/private_check.py` fails the tests and the build when an email address, a phone number, a home folder, a key or a private host shows up in the repository. Keep a list of names and places that must stay out in `~/.multipass/private-terms.txt`, and it checks those too.

The evals are in [`evals/`](evals/). The changes are in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
