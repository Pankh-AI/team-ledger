# teamledger

> The name is a placeholder and will change.

**One record of what each person on a team did, whether by hand or through their AI agent.**

AI agents do not do a team's work. People do, and an agent is one of their tools. Today that work is scattered: commits in GitHub, agent sessions on each laptop, deploys in a pipeline. A manager sees it only after it has merged, and nobody can show which person stood behind which agent action.

teamledger writes all of it into one append-only record, under the name of the person responsible, and turns each day into a short report in plain words.

**Status: early.** The record, the GitHub receiver, the agent hook and the daily report work and are tested. The chat side described under [Where this is going](#where-this-is-going) is not built yet.

## What it does today

- **Records GitHub work**: commits, pull requests, reviews, issues and deploy outcomes, from a signed webhook.
- **Records agent work**: prompts given, files changed, commands run and outside tools used, from the hooks of the coding agent each developer already uses (Claude Code today).
- **Records anything else** as a one-line note, for work that happens in a cloud console or a meeting.
- **Keeps the record tamper-evident**: every entry carries a hash of the entry before it, so a changed, removed or reordered entry is found by `teamledger verify`.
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
Record: 10 entries in total, chain intact, head `3f2a9c0d81be`.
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
export TEAMLEDGER_TOKEN=<another long random string>
teamledger serve --host 0.0.0.0 --port 8787
```

Put it behind HTTPS (a reverse proxy or a tunnel) before pointing GitHub at it.

**2. Add a GitHub webhook** on the repository or organisation: payload URL `https://<your-host>/webhooks/github`, content type `application/json`, the same secret, and these events: pushes, pull requests, pull request reviews, issues, deployment statuses.

**3. Connect each developer's agent.** On their machine:

```sh
export TEAMLEDGER_URL=https://<your-host>
export TEAMLEDGER_TOKEN=<the entries token>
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

The hook never blocks the agent: if the receiver is down, the event is skipped and the developer carries on.

**4. Say who is who** in a `people.toml` beside the record:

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

**5. Read the day:**

```sh
teamledger report --people people.toml --tz +05:30                 # the whole team
teamledger report --people people.toml --tz +05:30 --person asha   # one person's own section
teamledger note "Rotated the production database password"         # work outside GitHub
teamledger verify                                                  # has the record been altered?
```

To try it alone on one laptop, skip steps 1 to 3: leave `TEAMLEDGER_URL` unset and `hook` and `note` write straight to `teamledger.db` in the current folder.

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

The record keeps raw identities (a GitHub login, an email). Which person an identity belongs to is decided when a report is read, so correcting `people.toml` never rewrites history.

If you run this on a team, tell the team first: what is recorded, who reads the reports and how long the record is kept. In some countries the law requires that, or an agreement with employee representatives, before you start.

## Limits you should know about

- **One shared entries token.** Anyone holding it can post an entry under any identity. Per-person credentials are not built yet. Until they are, treat agent entries as self-reported and GitHub entries as the verified ones.
- **Tamper-evident, not tamper-proof.** Someone with write access to the record file can rewrite the whole chain. Detecting that needs the head hash to be kept somewhere they cannot reach; publishing the head is not built yet.
- **Missed webhooks stay missed.** GitHub does not retry a failed delivery, and the catch-up poll is not built yet.
- **SQLite, one machine.** Fine for a trial team. A Postgres backend is planned.
- **Activity is not value.** The report says what was done, not how good or how hard it was. It should not be used to rank people.

## Where this is going

1. Per-person credentials, a catch-up poll for GitHub, and a published chain head.
2. The handoff in one place: a requirement, the code for it and its deploy tied together, across business analyst, developer and DevOps.
3. Reports that roll up a reporting line.
4. A chat surface, so the thread where a team already talks is also where its agents are directed and its approvals are given. It will integrate with Slack first.

## Development

```sh
uv run pytest
```

Issues are welcome. The project is too young to promise that outside pull requests can be merged quickly; open an issue first.

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
