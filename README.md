# coding-wrapped

Your coding year as one phone-sized image: commits from every machine and any Git server, plus what your AI agents used.

![Example](example.png)

GitHub, GitHub Enterprise, GitLab, Gitea, Forgejo, your own server or never pushed at all: every repository you have cloned counts. For GitHub, GitHub Enterprise and GitLab, pull requests or merge requests, issues, reviews and repositories you have not cloned come on top.

**State of things:** I had Claude code this to the best of my knowledge and belief, but have not reviewed every line. Use it at your own risk: as it is, or as a template for whatever you like.

## Use your beloved coding agent

Paste this into Claude Code, Codex, OpenCode or whatever you like, answer its questions, done:

> Clone https://github.com/burka/coding-wrapped, read its README and follow "For the coding agent" to draw my coding year.

## Only your public profiles

No config, no login, no clones: give it the addresses of your GitHub and GitLab profiles, one or several, and it draws them as one year.

```sh
./wrapped.py --public https://github.com/me https://gitlab.com/me
./wrapped.py 2025 --public https://github.com/me
```

This only needs Python and Chrome or Chromium. The image has no AI usage, and it shows less than your real year:

- Only public work on default branches counts. Private repositories and commits that were never pushed are missing.
- GitHub answers slowly without a login: expect a few minutes for a thousand commits. The estimate is printed at the start.
- GitLab does not say whose account a commit belongs to. Commits count if their author has the name or the public email address of your profile, so a namesake in the same project counts too. If you commit under another name, none are found, and a `skipped` line says so.
- GitLab only lists projects you contributed to in the last year, so earlier years are incomplete there.
- Your own GitLab server works if it can be read without a login. GitHub Enterprise, Gitea and Forgejo do not; use the full mode for them.

If a config exists, only `color` and `language` are taken from it.

## For the coding agent

If your human only wants their public profiles, ask for the addresses, follow [Only your public profiles](#only-your-public-profiles) and go on with step 6. Otherwise:

1. Check the requirements below. Ask before installing anything.
2. Run `./wrapped.py --help`. If the config file it names does not exist yet, run `./wrapped.py` once: the first run only creates it.
3. Find out what you can yourself: other addresses in `~/.gitconfig` and the files it includes, logins in `gh auth status` and `glab auth status`, machines in `~/.ssh/config`, agent directories such as `~/.claude*`.
4. Ask your human, with your findings as suggestions:
   - Which email addresses are yours? Old and work ones count too.
   - Which Git servers and accounts do you use? GitHub, GitHub Enterprise and GitLab are read through their APIs. Repositories on any other server count only if they are cloned on one of the machines. Offer to clone missing ones (see [Repositories you have not cloned](#repositories-you-have-not-cloned)).
   - Which other machines do you code on, and should their repositories count, their AI usage, or both? Do not connect to a machine before they agree, and tell them that ccusage is downloaded and run there.
   - Which language (see `i18n/`) and which color?
   - Should the image show the day of their first commit with a coding agent? Yes by default; `first_agent_commit = false` hides it.
5. Write the answers to the config file and run `./wrapped.py` again. It can take a few minutes. Lines containing `skipped` name what could not be read, and failed sources are listed at the end; tell your human if one of them matters.
6. Look at `wrapped.png` and show it. Name the day "Tokens per day since" was set to and ask whether it fits; if not, set `usage_since`. If the first commit with a coding agent is shown, check that day too.
7. Leave sharing to your human: do not upload the image or commit the config anywhere.

## By hand

```sh
./wrapped.py            # the last 365 days, today included
./wrapped.py 2025       # one calendar year
./wrapped.py --public https://github.com/me   # only public profiles, see above
./wrapped.py --redraw   # only draw again, after changing color, language or card.html
```

The first run only creates the config. Check it, then run again. The result is `wrapped.png` in the current directory; the numbers behind it are in `wrapped.json`.

If a machine or server fails, the rest is still finished and drawn. The failed sources are listed at the end and the exit code is 1: the image is incomplete then.

**Needs** Linux or macOS (on Windows use WSL; untested), Python 3.11+, git, Node.js (for [ccusage](https://github.com/ccusage/ccusage)) and Chrome or Chromium. Optional, logged in: [`gh`](https://cli.github.com) for GitHub, [`glab`](https://gitlab.com/gitlab-org/cli) for GitLab. Other machines need Python, git and Node.js, and SSH access with a key.

## Configure

The first run creates `~/.config/coding-wrapped/config.toml` from your git and `gh` settings. It lists your email addresses, your accounts and, per machine, which directories are searched for repositories and AI logs:

```toml
emails = ["me@example.com", "me@work.example"]
color = "#e76624"
language = "en"
first_agent_commit = true

[github]  # host = login, or a list of logins
"github.com" = ["me", "me-at-work"]

[gitlab]  # host = username, one account per host
"gitlab.com" = "me"

[hosts.local]
repos = ["~"]
agents = { CLAUDE_CONFIG_DIR = ["~/.claude*/"] }

[hosts."me@server.example.com"]
repos = ["~/work", "/srv/git"]
usage = false  # repositories only: no AI logs or prompt history are read there
```

Repositories that were never pushed anywhere count too. Hidden system directories such as `~/.local` are skipped unless you list a path inside them.

## Repositories you have not cloned

GitHub and GitLab are read through their APIs: only the time, message and SHA of your commits, nothing is cloned. On GitHub that covers the default branches of repositories you own, collaborate on or reach through an organization; clone the others. For any other server, clone the history without the files into a directory that is searched:

```sh
git clone --bare --filter=blob:none <url> <name>.git
```

GitLab support has not been tried with a real login yet; only the response formats were checked against gitlab.com. If something is off, please open an issue.

## What is read, what leaves your machine

With `--public`, only the public APIs of the servers you name are asked. Otherwise:

- On each machine with AI usage, `npx` downloads a pinned version of [ccusage](https://github.com/ccusage/ccusage) and runs it. It is third-party code with access to your files.
- `git` reads your clones. `gh` and `glab` talk to your servers with your logins.
- Your code and chats stay where they are. Only commit IDs, times, subjects, line counts, agent names and token totals are read from other machines.
- Nothing is uploaded. But the finished image reveals your working hours, your AI spend and possibly the day you first used a coding agent, so look at it before you share it.

## How it counts

- The period is the last 365 days, or the calendar year you name. For an earlier year, the AI numbers are only right if the logs of that year were kept.
- A commit counts once, however many clones, worktrees or submodules it is in: same checksum, or, after a rebase or cherry-pick, same author time and subject. Merges are left out, except in the contributions total, which counts them like GitHub does.
- Claude Code deletes logs after 30 days by default. The first complete day is found automatically (with several machines the latest one, leaving out machines with less than 5 % of the Claude tokens), and the time before it is estimated from the size of your commits. If you only started during the period, nothing is estimated for the time before: the start is the first trace of an agent in your commits, Claude Code's prompt history or the logs. If the complete day is wrong, set `usage_since = 2026-03-01`; it only applies if it lies in the period. To keep logs longer, raise `cleanupPeriodDays` in `~/.claude/settings.json`.
- The first commit with a coding agent is the oldest one of yours, from any time up to the end of the period, that carries an agent's mark such as `Co-Authored-By: Claude`. Only clones are searched. Agents that leave no mark are not found.
- In the model chart, the color is the vendor (Claude, GPT, all others). The shade is the model: the more it costs per token the stronger, and older versions are paler. Days are smoothed, so the areas are right but single peaks are not. If there are more models than fit, the smallest have no name.

## Fork and customize

This is deliberately small, so there are few options and no plugin system. Fork it and change it:

- `card.html`: look
- `i18n/`: texts; copy `en.json` to add a language
- `wrapped.py`: config, GitHub and GitLab, statistics
- `scan.py`: what is read on each machine

Run the tests with `python3 -m unittest`.

## License

[MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE) or [WTFPL](LICENSE-WTFPL), whichever you like. Do what the fuck you want, but don't blame me: no warranty.

Contributions are accepted under all three licences.
