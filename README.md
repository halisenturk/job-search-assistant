# Job Search Assistant

A job search assistant that runs inside [Claude Code](https://code.claude.com). It collects job postings, merges the copies, scores each one against **your own profile**, and gives you a short task list for today. It also remembers your applications and tells you when a follow-up is due.

It runs on your computer, keeps its data in one private folder, and **never applies, sends or clicks anything for you**.

*Built with Claude Code.*

## What it looks like

```
You:     what should I do today?

Claude:  3 tasks:
         1. Reporting Analyst, Leeds University (78), closes in 4 days.
            SQL and dashboards fit; asks for 1 year in the public sector.
         2. Junior Data Analyst, Acme (84). Strong match, hybrid 2 days.
         3. Follow-up due: Data Assistant at Example City Council, sent 8 days ago.
         17 more postings are waiting. Most urgent: number 1.
```

(Fictional example.)

## Why it is useful

- **It reads the requirements, not the first lines.** Long postings start with a company introduction. The assistant picks the passages about experience, degree, contract and on-site days, so the score is based on what decides the outcome.
- **One job, one entry.** The same opening appears on several sites with different links, titles and employer names. Two sets of rules handle this: a strict one merges copies, and a loose one only warns "maybe already applied". A probable repeat is never hidden on a guess.
- **Nothing fails silently.** If a source is down or a key is missing, the daily list says so. A mail that could not be processed comes back next time, and incomplete scores are refused.
- **Short lists.** You see three tasks, not three hundred links. Closing dates and preferred employers move up, and follow-ups never bury new postings.
- **Private by design.** Your profile, keys and database stay out of this repository, in a folder only your user can read. The scripts use the Python standard library only.

## Requirements

- Claude Code with a plan or API access
- Python 3.11 or newer
- For automatic collection: a free [Adzuna](https://developer.adzuna.com) or [Jooble](https://jooble.org/api/about) API key. Without a key you can still paste links and postings.

Developed and tested on Linux. macOS should behave the same; Windows is untested.

## Installation

**As a plugin**, inside Claude Code:

```
/plugin marketplace add halisenturk/job-search-assistant
/plugin install job-search-assistant@job-search-assistant
```

**Or as a personal skill**:

```bash
git clone https://github.com/halisenturk/job-search-assistant.git
mkdir -p ~/.claude/skills
cp -r job-search-assistant/skills/job-search ~/.claude/skills/
```

## First steps

1. Create a folder and start Claude Code in it. Working inside this folder keeps permission questions to a minimum.

   ```bash
   mkdir -p ~/job-search && cd ~/job-search && claude
   ```
2. Say: **"Set up my job search."** Claude asks about your goals and limits and fills in the first two files below.
3. Put your API key into `~/job-search/.env` yourself. Do not paste keys into the chat.
4. Say: **"Any new jobs today?"**

| File in `~/job-search` | Content |
|---|---|
| `config.toml` | Searches, place, preferred employers, sources ([example](skills/job-search/assets/config.example.toml)) |
| `profile.md` | What you can prove, what you are learning, your limits ([example](skills/job-search/assets/profile.example.md)) |
| `.env` | Your keys ([example](skills/job-search/assets/env.example)) |
| `jobs.db` | Postings and applications (SQLite), with 14 daily backups |

Set `JOB_SEARCH_HOME` to use another folder.

## Everyday use

| Say | What happens |
|---|---|
| "Any new jobs today?" | Collects, merges, scores, shows today's tasks |
| "Does this fit me?" and a link | Reads the posting, scores it, explains the gaps |
| "I applied to number 2" | Records it and plans the follow-up date |
| "Check my job mails" | Sorts answers into interviews, requests, refusals (optional, read-only) |
| "I have an interview on Tuesday" | Records it and offers a one-page preparation |

To collect on a schedule without Claude, call the script from cron. The postings are then scored the next time you open Claude Code:

```
0 8 * * *  python3 ~/.claude/skills/job-search/scripts/jobs.py collect
```

## How it works

```
official APIs ─┐
job-alert mails ├─► clean links ─► merge copies ─► score (Claude + profile.md) ─► today's list
pasted links ──┘                                                                     │
                       answers by mail ◄── follow-up dates ◄── you apply yourself ◄──┘
```

Python does the work that must be exact: collecting, matching, dates, storage. Claude does the work that needs judgement: reading, scoring, explaining. The scoring rules are plain text in [`scoring.md`](skills/job-search/references/scoring.md), so you can change them.

## Site terms

- **Official APIs (Adzuna, Jooble)** are the recommended way. Their own terms and limits apply.
- **Job-alert mails** are your own mail. Reading them is a good way to follow sites that do not allow automated access.
- **`jobspy` is off by default.** It uses the third-party package [JobSpy](https://github.com/speedyapply/JobSpy), which reads job sites automatically. The terms of sites such as LinkedIn and Indeed restrict this, and they may block your address or account. Check the terms of each site, and decide for yourself. It needs `pip install python-jobspy`.
- There is no automatic application and no browser automation, on purpose.

## Privacy

- Your data stays in `~/job-search`. There is no server and no telemetry.
- Claude reads your profile, the postings and, if you enable it, the matching job mails. That content is processed by Anthropic under the terms of your plan.
- Search words and place are sent to the job APIs you enable.
- Mail access is read-only. Use an app password that you can revoke at any time.
- `.gitignore` excludes personal files, but do not keep your data folder inside a repository.

## Limits

- A score is an opinion that helps you sort. Read the posting before you decide.
- API sources often return only the beginning of a posting. The assistant marks these scores as "posting not read".
- The matching rules were written for English and French postings in the Latin alphabet.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests need no network and no keys.

## Credits

The idea of scoring postings with a language model was inspired by [career-ops-fr](https://github.com/atoox-git/career-ops-fr) (MIT).

## En français

Un assistant de recherche d'emploi à installer dans Claude Code. Il rassemble les offres (API officielles, alertes reçues par e-mail, liens collés),
fusionne les doublons, note chaque offre selon **votre** profil et propose trois tâches par jour. Il suit aussi vos candidatures et les dates de
relance. Vos données restent sur votre ordinateur, et il ne postule ni n'envoie jamais rien à votre place.

## License

[MIT](LICENSE) © 2026 Halis Senturk
