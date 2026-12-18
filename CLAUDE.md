# teamledger

One append-only, hash-chained record of what each person on a team did, by hand or through their AI agent, and a daily report written from it. This repository is public (Apache-2.0). The product name is a placeholder.

## Commands

- Tests: `uv run pytest`
- Run locally: `uv run teamledger --help`

## Layout

- `src/teamledger/record.py`: the record (`Ledger`, `NewEntry`, `Entry`), SQLite, hash chain, `verify`.
- `src/teamledger/github.py`: webhook signature check, and one entry builder per event kind (shared with the poll, so dedupe keys match).
- `src/teamledger/poll.py`: catch-up poll of the GitHub REST API for missed webhooks.
- `src/teamledger/agent_hook.py`: Claude Code hook event to entry, with the `minimal` and `full` detail levels.
- `src/teamledger/people.py`: `people.toml`, raw identity to person.
- `src/teamledger/tokens.py`: per-person tokens for `POST /entries`, stored hashed; the token decides the actor.
- `src/teamledger/checkpoint.py`: chain-head checkpoints, kept outside the record, to catch a full rewrite.
- `src/teamledger/report.py`: the daily report.
- `src/teamledger/server.py`: the HTTP receiver. `cli.py`: the commands.

## Rules that hold the design together

- **People do the work; an agent is its owner's tool.** Every entry has a human `actor`. Never write an entry whose actor is an agent, and never word a report as if the agent did the work.
- **The record stores facts; reports interpret them.** Entries keep raw identities (`github:login`, `email:address`). Mapping to a person happens at read time, so nothing in the record is ever rewritten.
- **Append-only.** No code path updates or deletes an entry. Changing which fields go into the hash, or their order, breaks every existing record: do not do it without a versioned migration.
- **Dedupe keys describe the event** (commit SHA, review id), not the delivery, so a catch-up poll can write the same keys.
- **No scores, counts as headlines, or rankings in reports.** People are listed by name. The report says what it cannot see.
- **Store the least that makes the report true.** New recorded fields default to the `minimal` level and get a row in the README's "What is stored" table.
- **Hooks never block the developer.** `teamledger hook` exits 0 whatever happens.
- **Secrets come from the environment**, never from arguments or files in the repository.
- **No runtime dependencies yet.** Standard library only until something clearly needs more.
- **Naming.** Do not put "Slack" or "Claude Code" in the product name, package name or domain. "Integrates with Slack" and "Powered by Claude" are the allowed forms.

## Not in the repository

`research/` (market and platform research, sources) is on disk but ignored by git. Read it for background; do not copy its contents into tracked files.
