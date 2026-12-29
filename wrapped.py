#!/usr/bin/env python3
"""Draws your coding year (git from any server, GitHub extras, AI agents, any number of machines) as one phone-sized PNG."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

HERE = Path(__file__).parent
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "coding-wrapped/config.toml"
DATA, IMAGE = Path("wrapped.json"), Path("wrapped.png")
MAX_LINES = 1000  # per commit, so that single imports do not dominate the estimate
CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
TEMPLATE = """\
emails = [{email}]  # every address you commit with
color = "#e76624"
language = "en"  # any file in i18n/
first_agent_commit = true  # show the day of your first commit with a coding agent
# First day your AI logs are complete; the time before, back to your first use of an agent, is estimated from commit sizes.
# Found automatically, set it if that is wrong.
# usage_since = {year}-01-01

# Optional extras: pull requests, issues, reviews and repositories you have not cloned. Clones count from any git server.
[github]  # host = login, as in `gh auth status`
{github}

# One block per machine: "local" or anything ssh accepts.
# repos: searched recursively, clones without a remote count too. [] = no repos.
# agents: only for directories ccusage does not find itself, see https://ccusage.com/guide/environment-variables
[hosts.local]
repos = ["~"]
agents = {{ CLAUDE_CONFIG_DIR = ["~/.claude*/", "~/.config/claude/"] }}

# [hosts."me@server.example.com"]
# repos = ["~/work"]
"""


def run(cmd, **kw):
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)
    if done.returncode:
        sys.exit(f"failed: {shlex.join(map(str, cmd))[:200]}\n{done.stderr.strip()}")
    return done


def load_config():
    if not CONFIG.exists():
        email = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True, check=False).stdout.strip()
        status = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, check=False) if shutil.which("gh") else None
        logins = re.findall(r"Logged in to (\S+) account (\S+)", status.stdout + status.stderr) if status else []
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(
            TEMPLATE.format(
                email=json.dumps(email) if email else "",
                year=date.today().year,
                github="\n".join(f'"{host}" = "{login}"' for host, login in dict(logins).items()),
            )
        )
        print(f"Created {CONFIG}: add more machines and addresses there.")
    config = tomllib.loads(CONFIG.read_text())
    if not config["emails"]:
        sys.exit(f"No email address: set `emails` in {CONFIG}")
    return config


def scan(name, host, year, emails):
    args = ["python3", "-", json.dumps([year, emails, host.get("repos", []), host.get("agents", {})])]
    done = run(args if name == "local" else ["ssh", "-C", "-o", "BatchMode=yes", name, shlex.join(args)], input=(HERE / "scan.py").read_text())
    for line in dict.fromkeys(done.stderr.splitlines()):
        if line.startswith("skipped"):
            print(f"{name}: {line}", file=sys.stderr)
    return json.loads(done.stdout)


def gh(host, path):
    """Body and number of the last page; empty for empty or vanished repositories."""
    done = subprocess.run(["gh", "api", "-i", "--hostname", host, path], capture_output=True, text=True, check=False)
    if done.returncode:
        if re.search("HTTP (404|409|451)", done.stderr):
            return [], 1
        sys.exit(f"failed: {host}/{path}\n{done.stderr.strip()}")
    head, _, body = done.stdout.replace("\r\n", "\n").partition("\n\n")
    last = re.search(r'[?&]page=(\d+)[^>]*>; rel="last"', head)
    return json.loads(body), int(last[1]) if last else 1


def github(host, login, year):
    """Commits on default branches, cloned or not, plus the number of pull requests, issues and reviews."""
    span = f"created:{year}-01-01..{year}-12-31"
    queries = {
        "prs": f"author:{login} is:pr {span}",
        "merged": f"author:{login} is:pr is:merged {span}",
        "issues": f"author:{login} is:issue {span}",
        "reviews": f"reviewed-by:{login} -author:{login} is:pr {span}",
    }
    with ThreadPoolExecutor(8) as pool:  # stays below GitHub's secondary rate limits

        def pages(paths):
            """All pages of all paths."""
            paths = [f"{p}&per_page=100" for p in paths]
            firsts = list(pool.map(lambda p: gh(host, p), paths))
            rest = [f"{p}&page={n}" for p, (_, last) in zip(paths, firsts, strict=True) for n in range(2, last + 1)]
            return [item for body, _ in [*firsts, *pool.map(lambda p: gh(host, p), rest)] for item in body]

        counts = {k: gh(host, "search/issues?q=" + q.replace(" ", "+"))[0]["total_count"] for k, q in queries.items()}
        repos = [r["full_name"] for r in pages(["user/repos?sort=pushed"]) if (r["pushed_at"] or "") >= str(year)]
        found = pages([f"repos/{r}/commits?author={login}&since={year}-01-01T00:00:00Z" for r in repos])
    rows = [
        (
            int(datetime.fromisoformat(c["commit"]["author"]["date"]).timestamp()),
            " ".join(c["commit"]["message"].strip().split("\n\n")[0].splitlines()),
            len(c["parents"]) > 1,
        )
        for c in found
    ]
    rows = [row for row in rows if datetime.fromtimestamp(row[0]).year == year]
    return {"commits": [(stamp, subject, None) for stamp, subject, merge in rows if not merge], "counts": counts | {"commits": len(rows)}}


def local_day(stamp):
    return datetime.fromtimestamp(stamp).date().isoformat()


def unique_commits(rows, year):
    """Changed lines by (author time, subject), which survives rebases and extra clones. None = only GitHub knows it."""
    unique = {}
    for stamp, subject, lines in rows:
        if datetime.fromtimestamp(stamp).year == year:
            # A shallow clone shows its oldest commit as adding everything, so the smallest size is the real one.
            unique[stamp, subject] = min((n for n in (unique.get((stamp, subject)), lines) if n is not None), default=None)
    return unique


def git_stats(commits, year):
    times = [datetime.fromtimestamp(stamp) for stamp, _ in commits]
    days, hours, months = Counter(t.date().isoformat() for t in times), Counter(t.hour for t in times), Counter(t.month for t in times)
    longest = streak = 0
    for i in range(366):
        streak = streak + 1 if (date(year, 1, 1) + timedelta(i)).isoformat() in days else 0
        longest = max(longest, streak)
    return {"commits": len(times), "days": days, "streak": longest, "hours": [hours[h] for h in range(24)], "months": [months[m] for m in range(1, 13)]}


def complete_since(days, year):
    """First day with complete AI logs. Only Claude Code deletes old ones (after 30 days by default), leaving a few strays:
    skip the oldest 1 % of its tokens to get past them, but not the last 30 days."""
    claude = sorted((d["period"], a["totalTokens"]) for d in days for a in d["agents"] if a["agent"] == "claude")
    strays = sum(tokens for _, tokens in claude) / 100
    for day, tokens in claude:
        strays -= tokens
        if strays < 0:
            return min(day, (date.today() - timedelta(30)).isoformat())
    return f"{year}-01-01"


def ai_stats(days, commits, start, since):
    """Measured usage per agent and model from `since` on, and the factor that scales it to all commits from `start` on by size."""
    models = {}
    for agent in (a for d in days if d["period"] >= since for a in d["agents"]):
        for m in agent["modelBreakdowns"]:
            total = models.setdefault(f"{agent['agent']} {m['modelName']}", Counter(agent=agent["agent"], model=m["modelName"]))
            total["cached"] += m["cacheReadTokens"]
            total["tokens"] += m["inputTokens"] + m["outputTokens"] + m["cacheReadTokens"] + m["cacheCreationTokens"]
            total["cost"] += m["cost"]
    typical = median([n for n in commits.values() if n is not None] or [1])
    sizes = [(local_day(stamp), min(typical if n is None else n, MAX_LINES)) for (stamp, _), n in commits.items()]
    measured = sum(n for day, n in sizes if day >= since)
    return {
        "since": since,
        "models": [m for m in models.values() if m["tokens"]],
        "factor": sum(n for day, n in sizes if day >= start) / measured if measured else 1,
    }


def collect(config, year):
    print(f"Reading {', '.join([*config['hosts'], *config.get('github', {})])}; this can take a few minutes.", flush=True)
    with ThreadPoolExecutor() as pool:
        hosts = [pool.submit(scan, name, host, year, config["emails"]) for name, host in config["hosts"].items()]
        hubs = [pool.submit(github, host, login, year) for host, login in config.get("github", {}).items()]
        hosts, hubs = [f.result() for f in hosts], [f.result() for f in hubs]
    commits = unique_commits([row for source in hosts + hubs for row in source["commits"]], year)
    if not commits:
        sys.exit(f"No commits by {', '.join(config['emails'])} in {year}: check {CONFIG}")
    days = [day for h in hosts for day in h["usage"]]
    first = min((c for h in hosts for c in h["agent_commits"]), default=None)
    # Nobody used an agent before the first trace of one, so nothing is estimated for that time.
    traces = [*(c[0] for h in hosts for c in h["agent_commits"]), *(stamp for h in hosts for stamp in h["first_prompts"])]
    start = max(f"{year}-01-01", min([*map(local_day, traces), *(d["period"] for d in days)], default=""))
    since = str(config.get("usage_since") or max(start, complete_since(days, year)))
    return {
        "year": year,
        "git": git_stats(commits, year),
        "github": sum((Counter(h["counts"]) for h in hubs), Counter()),
        "ai": ai_stats(days, commits, min(start, since), since),
        "first": {"day": local_day(first[0]), "agent": first[1]} if first and local_day(first[0]) <= f"{year}-12-31" else None,
    }


def draw(data, language):
    texts = HERE / "i18n" / f"{language}.json"
    if not texts.exists():
        sys.exit(f"No texts for language {language!r}: copy i18n/en.json to {texts} and translate it.")
    data |= {"language": language, "texts": json.loads(texts.read_text())}
    chrome = next(filter(None, map(shutil.which, CHROMES)), None) or sys.exit("Chrome or Chromium is needed to draw the image.")
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        page = Path(tmp).resolve() / "card.html"
        page.write_text((HERE / "card.html").read_text().replace("/*DATA*/", json.dumps(data).replace("<", "\\u003c")))
        base = [chrome, "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={page.parent}/profile"]
        dom = run([*base, "--window-size=540,800", "--dump-dom", page.as_uri()]).stdout
        height = re.search(r'data-height="(\d+)"', dom) or sys.exit("card.html did not render: open it in a browser and check the console.")
        run([*base, f"--window-size=540,{height[1]}", "--force-device-scale-factor=3", f"--screenshot={IMAGE.resolve()}", page.as_uri()])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, epilog=f"config: {CONFIG}")
    parser.add_argument("year", nargs="?", type=int, default=date.today().year)
    parser.add_argument("--redraw", action="store_true", help=f"reuse {DATA}, for trying out colors and card.html")
    args, config = parser.parse_args(), load_config()
    if not args.redraw:
        DATA.write_text(json.dumps(collect(config, args.year), indent=1))
    data = json.loads(DATA.read_text()) | {"color": config.get("color", "#e76624")}
    if not config.get("first_agent_commit", True):
        data["first"] = None
    draw(data, config.get("language", "en"))
    print(IMAGE.resolve())
