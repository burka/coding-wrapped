# coding-wrapped

Your coding year as one phone-sized image: commits from every machine and GitHub (Enterprise) account, plus what your AI agents used.

**State of things:** I had Claude code this to the best of my knowledge and belief, but have not reviewed every line. Use it at your own risk: as it is, or as a template for whatever you like.

## Use your beloved coding agent

Paste this into Claude Code, Codex, OpenCode or whatever you like, answer its questions, done:

> Clone https://github.com/burka/coding-wrapped, read its README and follow "For the coding agent" to draw my coding year.

## For the coding agent

1. Check the requirements below. Ask before installing anything.
2. Run `./wrapped.py --help`. If the config file it names does not exist yet, run `./wrapped.py` once to create it.
3. Find out what you can yourself: other addresses in `~/.gitconfig` and the files it includes, logins in `gh auth status`, machines in `~/.ssh/config`, agent directories such as `~/.claude*`.
4. Ask your human, with your findings as suggestions:
   - Which email addresses are yours? Old and work ones count too.
   - Which GitHub and GitHub Enterprise accounts?
   - Which other machines do you code on, and should their repositories count, their AI usage, or both? Do not connect to a machine before they agree.
   - Which language (see `i18n/`) and which color?
5. Write the answers to the config file and run `./wrapped.py`. It can take a few minutes. Lines starting with `skipped` name repositories git could not read; tell your human if one of them matters.
6. Look at `wrapped.png` and show it. Name the day "Measured since" was set to and ask whether it fits: it is wrong if they only started using Claude Code during the year. If so, set `usage_since`.
7. Leave sharing to your human: do not upload the image or commit the config anywhere.

## By hand

```sh
./wrapped.py            # this year
./wrapped.py 2025       # another year
./wrapped.py --redraw   # only draw again, after changing color, language or card.html
```

The result is `wrapped.png` in the current directory; the numbers behind it are in `wrapped.json`.

**Needs** Python 3.11+, git, Node.js (for [ccusage](https://github.com/ccusage/ccusage)) and Chrome or Chromium. Optional: [`gh`](https://cli.github.com), logged in, for GitHub numbers. Other machines need Python, git and Node.js, and SSH access with a key.

## Configure

The first run creates `~/.config/coding-wrapped/config.toml` from your git and `gh` settings. It lists your email addresses and, per machine, which directories are searched for repositories and AI logs:

```toml
emails = ["me@example.com", "me@work.example"]
color = "#e76624"
language = "en"

[github]
"github.com" = "me"

[hosts.local]
repos = ["~"]
agents = { CLAUDE_CONFIG_DIR = ["~/.claude*/"] }

[hosts."me@server.example.com"]
repos = ["~/work", "/srv/git"]
```

Repositories that were never pushed anywhere count too. Hidden system directories such as `~/.local` are skipped unless you list a path inside them.

## How it counts

- A commit counts once, however many clones it is in. Merges are left out, except in the total next to it, which counts like GitHub does.
- Claude Code deletes logs after 30 days by default. The first complete day is found automatically, and the time before it is estimated from the size of your commits. If you only started during the year, set `usage_since = 2026-01-01`, so that nothing is estimated. To keep logs longer, raise `cleanupPeriodDays` in `~/.claude/settings.json`.
- Models with less than 0.1 % of the tokens are not listed, but count in the totals.
- Your code and chats stay where they are. Only commit times, subjects, line counts and token totals are read from other machines.

## Fork and customize

This is deliberately small, so there are few options and no plugin system. Fork it and change it:

- `card.html`: look
- `i18n/`: texts; copy `en.json` to add a language
- `wrapped.py`: config, GitHub, statistics
- `scan.py`: what is read on each machine

## License

[MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE) or [WTFPL](LICENSE-WTFPL), whichever you like. Do what the fuck you want, but don't blame me: no warranty.
