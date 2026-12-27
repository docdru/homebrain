# secrets/

Everything in this folder except this file is git-ignored. It is mounted read-only into the
gateway only, at `/run/secrets`. Each secret is one file, referenced by its name in
`config/access.yaml`. See `docs/setup-accounts.md`.

| File (example name) | Content |
|---|---|
| `authelia` | `homebrain:<long random password>` (only if services check Authelia headers) |
| `rustical` | `<rustical user>:<app token>` |
| `rustical-<person>` | `<their RustiCal user ID>:<app token>`, only to read birthdays from their own contacts |
| `seafile` | `<seafile login email>:<password>`, or `token:<api token>` |
| `forgejo` | `homebrain:<Forgejo access token>` for the brain's wiki repository |
| `shopapp` | only the shopping app's `MCP_TOKEN` |
| `llm` | only the API key, if the model runs at a hosted provider |

Keep the folder readable by the gateway's user (uid 10001), and by nobody else on a shared
machine: `chmod 750 secrets && chmod 640 secrets/*`.
