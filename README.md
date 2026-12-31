# Multipass

<img src="./assets/readme/hero.jpg" width="100%" alt="A dark patched sphere on a field of pink and cyan petals">

Multipass is for the moment an agent is about to say "I can't do that". This repository holds two skills and a set of hooks:

- `ocas-multipass` finds tools the agent does not have and runs the task in an isolated session. It works with Hermes, OpenClaw and Claude.
- `stuck` sorts a stop into "someone said no" and "it broke", then works through the routes that are left. A no stays a no.
- The hooks watch Claude's tool calls and step in when a call fails, when the same call is about to fail a third time, or when the turn is about to end with the problem still there.

The skills are plain instructions, so other agents can use them. The hooks run in Claude only.

## Works with

Tested means the plugin or skill was installed in that agent and it found what the table says. It does not mean every command was run there.

| Agent | `ocas-multipass` | `stuck` | Hooks |
|---|---|---|---|
| Claude Code | tested | tested | tested |
| Claude on the web and desktop | should work, same plugin format | should work | should work |
| Hermes | in use there today | hidden for now | no |
| OpenClaw | tested | tested, when installed as a plugin | no, it lists them and does not run them |
| Codex | tested | tested | not supported yet |
| ChatGPT | not tested | not tested | no |
| Meta Muse | not tested | not tested | no |

Codex finds the hooks when you add this repository as a plugin and asks whether you trust them. Say no for now. They were written for Claude and have not been run in Codex. The clone under Install leaves them out.

ChatGPT takes skill uploads on some business and school plans, according to OpenAI's help pages. For Meta Muse, I found no official way to add a skill of your own. Pasting the text of a `SKILL.md` into the chat may work.

Hooks for Hermes, Codex and OpenClaw are planned for 5.1.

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

### Hermes

Clone the repository into the skills folder, as before. An existing clone updates with `git pull`.

```
git clone https://github.com/indigokarasu/multipass ocas-multipass
```

Hermes loads `SKILL.md` at the top. It does not list `stuck`, because that skill asks for the `claude` app.

### OpenClaw

As a plugin, for both skills:

```
git clone https://github.com/indigokarasu/multipass
openclaw plugins install ./multipass
```

OpenClaw asks you to confirm a plugin from outside its own directory. A clone in the skills folder still works and gives you `ocas-multipass` alone.

### Codex

```
git clone https://github.com/indigokarasu/multipass ~/.agents/skills/ocas-multipass
```

## What the hooks do

They run where Claude runs, on your machine or in its container. They need `python3` on the path and nothing else, and they make no network calls.

| When | What happens | Setting |
|---|---|---|
| A tool call fails | Claude gets a note: the kind of failure, fixes that worked before, routes it has not tried | `coach` |
| The same call failed twice | A third identical try is blocked until something changes | `breaker_live` |
| Claude's turn ends with a failure still open | The turn is held once, with the next step | `stop_hold` |
| The last message reports a problem and leaves it | The turn is held once: fix it, or say why not | `unfixed_hold` |
| A call was refused | Claude is told to stop there, or that your go-ahead is missing | always, while `mode` is not `off` |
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

Any key from [`hooks/config.json`](hooks/config.json) works there, for example `{"manual_hold": false}`. Disabling the plugin turns all of it off.

### Your own fixes

`~/.multipass/recipes.jsonl` takes fixes of your own, one JSON object per line, in the format of [`recipes/index.jsonl`](recipes/index.jsonl). They appear next to a failed call like the ones that ship. `~/.multipass/people.txt` takes first names, one per line, so that "Zorblax can't open the file" is not read as Claude being stuck.

Set `MULTIPASS_HOME` to use another folder. In a Claude project with shared files, `/mnt/project-files/.multipass` is read too.

Claude's containers come and go, and what a session learned goes with them. If you have a server that Claude can reach, [`store/`](store/README.md) keeps fixes, past refusals and past questions there. It is optional.

### What they write down

Each session has a small log in the plugin's data folder: tool names, program names, the kind of failure and digests of the input. It holds no message text, and nothing sends it anywhere. If you set up a store, Claude copies those lines to your server when it is reminded to. The words you or Claude type into `mp stop`, `mp gap` or `mp recipe add` are kept as typed, minus anything that looks like a key, an address or a phone number.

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

```
python3 -m pytest
scripts/package.sh
```

`scripts/private_check.py` fails the tests and the build when an email address, a phone number, a home folder, a key or a private host shows up in the repository. Keep a list of names and places that must stay out in `~/.multipass/private-terms.txt`, and it checks those too.

The evals are in [`evals/`](evals/). The changes are in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
