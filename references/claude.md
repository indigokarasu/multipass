# Running ocas-multipass in Claude

The skill was written for agents that run on their own machine with an identity of their own. Claude works inside someone's account, under a permission system. These notes win over the rest of the skill when Claude runs it.

| The skill says | In Claude |
|---|---|
| `{agent_root}` | The session's working directory. In a project with shared files, use a folder there so the output outlasts the session. |
| Spawn a worker | Use a subagent (the Agent or Task tool). Without one, do the searches one after another. |
| `web_search`, `web_fetch` | WebSearch, WebFetch |
| Check mcporter | Look at the connectors in the session first, then search for deferred ones. |
| Token files under `~/.hermes/` | Skip them. Use a connector the user has set up. Never read or write a token file. |
| Disposable identity | Skip it. Do not create an email address or an account, and do not sign up for anything. A candidate that needs an account goes to the user as one question at the end. |
| No approval gates | Work without check-ins, but the permission system and the user's rules still decide. Paying, sending, posting, deleting, installing on the user's machine and signing in wait for the user's yes. |
| Skip a blocked capability silently | Say in the report what was refused. Do not look for a way around a refusal. |
| CAPTCHA and gate tactics in `resilience.md` | Do not use them. Stop at the check and say so. |

The `stuck` skill in this plugin says how to sort a refusal from a failure. Follow it when a step stops.
