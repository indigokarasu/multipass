# Shared store (optional)

Multipass works without this. By default a fix that one session finds is kept on the machine that session ran on. If your sessions run in throwaway containers, that memory goes with them. This script keeps recipes, refused steps, asks and a small log on a server you own, where Claude can reach them through a connector with a `run_command` tool.

It is one Python file with no dependencies. It opens no port and runs no background job.

## Install

On your server:

```
mkdir -p /var/lib/multipass/bin
cp store/bin/mp.py /var/lib/multipass/bin/mp.py
chmod 700 /var/lib/multipass
chmod 755 /var/lib/multipass/bin/mp.py
/var/lib/multipass/bin/mp.py find "github push"
```

The last line prints `{"hits": []}` on a new store.

Then tell the plugin where it is, in `~/.multipass/config.json` on the machine Claude runs on:

```
{"store": "/var/lib/multipass/bin/mp.py"}
```

A new version of `mp.py` can replace the old one. It leaves your files alone.

## Commands

`--root` is `/var/lib/multipass` unless you say otherwise.

- `find "<words>" [--target host]` looks through recipes, refused steps, asks and the log, and prints JSON. A recipe last confirmed more than 30 days ago is marked `health_check_due`.
- `ask add --text T --subject S --channel C`, `ask answer ID --answer A [--acted X]`, `ask drop ID`
- `recipe add --goal G --keywords a,b --gap-type D|S|T|A|H|C --route R4 [--target T] [--step S ...] [--needs-yes] [--health-check H]`
- `recipe ok ID` and `recipe fail ID [--reason R]`. Two failures in a row make a recipe suspect and three retire it.
- `stop add --target T --effect E --signal S --source SRC [--alternative A]`, where `SRC` is `denial:<session>:<ts>` or `words:<date>:<channel>:<quote>`
- `ledger add < lines.jsonl` takes the output of the plugin's `mp flush`
- `mine [--since YYYY-MM-DD]` prints the saved fixes and the counts

It refuses to write anything that looks like a token, a password, a long random string, a link with a query, a phone number or an email address, and says why. A record is never a yes to anything.
