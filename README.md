# coding-wrapped

Your coding year as one phone-sized image: commits from every machine and GitHub (Enterprise) account, plus what your AI agents used.

```sh
./wrapped.py            # this year
./wrapped.py 2025       # another year
./wrapped.py --redraw   # only draw again, after changing the color or card.html
```

The result is `wrapped.png` in the current directory; the numbers behind it are in `wrapped.json`.

**Needs** Python 3.11+, git, Node.js (for [ccusage](https://github.com/ccusage/ccusage)) and Chrome or Chromium. Optional: [`gh`](https://cli.github.com), logged in, for GitHub numbers. Other machines need Python, git and Node.js, and SSH access with a key.

## Configure

The first run creates `~/.config/coding-wrapped/config.toml` from your git and `gh` settings. It lists your email addresses and, per machine, which directories are searched for repositories and AI logs:

```toml
emails = ["me@example.com", "me@work.example"]
color = "#e76624"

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
- AI agents delete old logs. If yours are incomplete, set `usage_since` to the first complete day: the rest of the year is then estimated from the size of your commits. Without gaps, set it to January 1st.
- Your code and chats stay where they are. Only commit times, subjects, line counts and token totals are read from other machines.

## Fork and customize

This is deliberately small, so there are few options and no plugin system. Fork it and change it:

- `card.html`: look and texts (German)
- `wrapped.py`: config, GitHub, statistics
- `scan.py`: what is read on each machine

## License

[MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE) or [WTFPL](LICENSE-WTFPL), whichever you like. Do what the fuck you want, but don't blame me: no warranty.
