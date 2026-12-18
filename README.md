# teamledger

> The name is a placeholder and will change.

**One record of what each person on a team did, whether by hand or through their AI agent.**

AI agents do not do a team's work. People do, and an agent is one of their tools. Today that work is scattered: commits in GitHub, agent sessions on each laptop, deploys in a pipeline. A manager sees it only after it has merged, and nobody can show which person stood behind which agent action.

teamledger writes all of it into one append-only record, under the name of the person responsible, and turns each day into a short report in plain words.

**Status: early.** The record, the GitHub receiver, the agent hook and the daily report work and are tested. The chat side described under [Where this is going](#where-this-is-going) is not built yet.

## What it does today

- **Records GitHub work**: commits, pull requests, reviews, issues and deploy outcomes, from a signed webhook, with a catch-up poll of the GitHub API for deliveries that were missed.
- **Records agent work**: prompts given, files changed, commands run and outside tools used, from the hooks of the coding agent each developer already uses (Claude Code today). Each person sends with their own token, so one person cannot send agent work or notes under another's name.
- **Records anything else** as a one-line note, for work that happens in a cloud console or a meeting.
- **Keeps the record tamper-evident**: every entry carries a hash of the entry before it, so a changed, removed or reordered entry is found by `teamledger verify`. Checkpoints of the chain, kept by people who cannot write to the record, catch even a rewrite of the whole chain.
- **Writes a daily report** per person, in words, with no scores and no ranking. Each person can print their own section, which is the same text their manager reads.

A report looks like this:

```markdown
# Work report for Friday 18 December 2026

## Asha Verma (developer)

**acme/api**
- Pushed 2 commits to `feature/phone` (1 with their agent): "Add phone login", "Fix typo"
- Opened pull request #12 "Phone login"
- Directed their agent: gave 1 prompt; changed `src/login.py`; ran 1 command

## Ravi Joshi (business analyst)

**acme/api**
- Opened issue #5 "Login with phone number"

---
Record: 10 entries in total, chain intact, checkpoint `10:3f2a9c0d81be4a7c`.
This record holds GitHub activity, agent sessions and notes people add. Meetings, design, support and other work are in it only if someone noted them.
```

## Try it

Needs Python 3.11 or later. There are no other dependencies.

```sh
pip install git+https://github.com/Pankh-AI/team-ledger
```

**1. Start the receiver** on a machine your team can reach:

```sh
export TEAMLEDGER_GITHUB_SECRET=<a long random string>
teamledger serve --host 0.0.0.0 --port 8787
```

Put it behind HTTPS (a reverse proxy or a tunnel) before pointing GitHub at it.

**2. Add a GitHub webhook** on the repository or organisation: payload URL `https://<your-host>/webhooks/github`, content type `application/json`, the same secret, and these events: pushes, pull requests, pull request reviews, issues, deployment statuses.

GitHub does not retry a delivery that fails, so also run the catch-up poll every hour or so (from cron or a scheduled task) on the receiver's machine:

```sh
export TEAMLEDGER_GITHUB_TOKEN=<a read-only token: contents, pull requests, issues, deployments>
teamledger poll --repo acme/api --repo acme/web     # looks back 48 hours by default
```

It writes only what the record does not already have, so running it often is safe. Use a token even for public repositories: without one GitHub allows 60 requests an hour, which a repository with many branches or pull requests uses up in one run.

**3. Say who is who** in a `people.toml` beside the record:

```toml
[people.asha]
name = "Asha Verma"
role = "developer"
github = "asha-v"
emails = ["asha@example.com"]
reports_to = "meera"

[people.meera]
name = "Meera Shah"
role = "manager"
github = "meera-s"
```

**4. Give each person their own token**, on the receiver's machine:

```sh
teamledger token create asha     # prints the token once; give it to Asha privately
teamledger token list            # ids, owners and dates, never the tokens
teamledger token revoke <id>     # a lost laptop, someone leaving
```

Everything sent with Asha's token is written as Asha (`person:asha`), whatever the entry says. A token can send only what a person reports about themselves: prompts, files their agent changed, commands and tools their agent ran, and notes. Commits, pull requests, reviews, issues and deploys come only from GitHub. An entry's time must be within the last hour, so a day's report cannot change after it was sent. Only a hash of each token is kept. Revoking a token stops it at once and leaves the entries already sent with it as they are. The receiver picks up new and revoked tokens without a restart.

**5. Connect each developer's agent.** On their machine:

```sh
export TEAMLEDGER_URL=https://<your-host>
export TEAMLEDGER_TOKEN=<their own token>
```

and in Claude Code's `settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command", "command": "teamledger hook" }] }
    ],
    "PostToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash|mcp__.*",
        "hooks": [{ "type": "command", "command": "teamledger hook" }]
      }
    ]
  }
}
```

The hook never blocks the agent: if the receiver is down, the event is skipped after at most two seconds and the developer carries on.

**6. Read the day:**

```sh
teamledger report --people people.toml --tz +05:30                 # the whole team
teamledger report --people people.toml --tz +05:30 --person asha   # one person's own section
teamledger note "Rotated the production database password"         # work outside GitHub
teamledger verify                                                  # has the record been altered?
```

**7. Keep checkpoints where the record's keeper cannot reach them.** Whoever can write to the record file could rewrite the whole chain, and the chain alone would look intact. A checkpoint (the number of entries and the hash of the last one) held by someone else catches that.

Every report ends with one, such as `10:3f2a9c0d81be4a7c`, so a report sent to managers by email or chat is already a checkpoint they hold.

For a steadier trail, someone other than the keeper fetches checkpoints from the receiver, on their own machine and schedule, using their own token. A manager is a good choice:

```sh
export TEAMLEDGER_URL=https://<your-host>
export TEAMLEDGER_TOKEN=<the manager's own token>
teamledger checkpoint --append-to ~/ledger-checkpoints/checkpoints.txt
```

If that file lives in a git repository, protect its branch against force-pushes, so old lines cannot be quietly removed. The keeper must not be able to write to it.

Then whoever holds the record can be held to them:

```sh
teamledger verify --checkpoint 10:3f2a9c0d81be4a7c                 # one, from a report
teamledger verify --checkpoints ../ledger-checkpoints/checkpoints.txt
```

To try it alone on one laptop, skip the receiver, the webhook and the tokens: leave `TEAMLEDGER_URL` unset, add the hook settings from step 5, and `hook` and `note` write straight to `teamledger.db` in the current folder, under `TEAMLEDGER_ACTOR` or your git email.

## What is stored, and what is not

People are being recorded here, so this is spelled out.

| | Stored by default | Stored only with `TEAMLEDGER_DETAIL=full` | Never stored |
|---|---|---|---|
| Prompts | that one was given, and its length | the text, cut to 2,000 characters | |
| File edits | the path inside the repository | | the contents or the diff |
| Commands | that one was run | the command, cut to 500 characters | the output |
| Outside tools | the tool's name | | its inputs and outputs |
| Reads and searches | | | not recorded at all |
| GitHub | titles, commit subject lines, branch, links | | code and diffs |
| Entries sent to the receiver | the id of the token that sent them | | the token itself (only its hash is kept, in a table outside the hash chain) |

The record keeps raw identities (a GitHub login, an email). Which person an identity belongs to is decided when a report is read, so correcting `people.toml` never rewrites history.

If you run this on a team, tell the team first: what is recorded, who reads the reports and how long the record is kept. In some countries the law requires that, or an agreement with employee representatives, before you start.

## Limits you should know about

- **Agent entries and notes are self-reported.** A person's token proves who sent an entry, not that the work in it happened. GitHub entries come only from the signed webhook or the poll.
- **A commit's author is whoever the commit names.** Git lets anyone write a commit under another person's name and email, and GitHub credits it to that person's account. The record does the same, as GitHub does. Who pushed it is not recorded yet.
- **The receiver's keeper can make a token for anyone.** Whoever runs `teamledger token create` can send entries as any person in the people file. Token creation and revocation are not in the hash chain yet.
- **A token is as safe as the laptop it is on.** Someone who copies Asha's token can send entries as Asha until it is revoked. Each entry sent to the receiver keeps the id of the token that sent it (in its `detail`), so what came in with a revoked token can be found. There is no command for that search yet.
- **Tamper-evident, not tamper-proof.** Someone with write access to the record file can rewrite the whole chain. A checkpoint shows that it happened, not what was there before, and only for entries up to the newest checkpoint held elsewhere. teamledger prints and serves checkpoints; where they are kept, and by whom, is up to you (see step 7).
- **The catch-up poll sees less than the webhook.** It finds commits by their date, so a commit made long ago and pushed today is missed; it credits a commit to the first branch it finds it on; it does not see a pull request being reopened; it misses commits on branches deleted before it runs (common after a squash merge); it misses a close if the pull request or issue was reopened since; and it finds a deploy's outcome only if the deploy started at most a day before the window. Run it often enough that its window covers any receiver outage.
- **SQLite, one machine.** Fine for a trial team. A Postgres backend is planned.
- **Activity is not value.** The report says what was done, not how good or how hard it was. It should not be used to rank people.

## Where this is going

1. The handoff in one place: a requirement, the code for it and its deploy tied together, across business analyst, developer and DevOps.
2. Reports that roll up a reporting line.
3. A chat surface, so the thread where a team already talks is also where its agents are directed and its approvals are given. It will integrate with Slack first.

## Development

```sh
uv run pytest
```

Issues are welcome. The project is too young to promise that outside pull requests can be merged quickly; open an issue first.

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
