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
from itertools import count, dropwhile, takewhile
from pathlib import Path
from statistics import median
from urllib.parse import quote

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


def period(year, today):
    return (date(year, 1, 1), date(year, 12, 31)) if year else (today - timedelta(364), today)


def scan(name, host, start, end, emails):
    job = {
        "start": str(start),
        "end": str(end),
        "emails": emails,
        "repos": host.get("repos", []),
        "agents": host.get("agents", {}),
        "usage": host.get("usage", True),
    }
    args = ["python3", "-", json.dumps(job)]
    done = run(args if name == "local" else ["ssh", "-C", "-o", "BatchMode=yes", name, shlex.join(args)], input=(HERE / "scan.py").read_text())
    for line in dict.fromkeys(done.stderr.splitlines()):
        if line.startswith("skipped"):
            print(f"{name}: {line}", file=sys.stderr)
    return json.loads(done.stdout)


def api(tool, host, path, env=None):
    """Headers and body of a response from `gh` or `glab`."""
    done = subprocess.run([tool, "api", "-i", "--hostname", host, path], capture_output=True, encoding="utf-8", check=False, env=env)
    if done.returncode:
        sys.exit(f"{path.partition('?')[0]}: {' '.join(done.stderr.split())}")
    head, _, body = done.stdout.replace("\r\n", "\n").partition("\n\n")
    return head, json.loads(body)


def pages(tool, host, path, env=None):
    """The items of all pages. GitLab does not tell how many there are, so one after the other."""
    for page in count(1):
        head, body = api(tool, host, f"{path}&per_page=100&page={page}", env)
        yield from body
        if 'rel="next"' not in head:
            return


def repo_commits(skipped, repo, *request):
    """All commits of one repository; none if it is empty or gone, or blocked for this login, which is reported."""
    try:
        return list(pages(*request))
    except SystemExit as error:
        if re.search("HTTP (404|409|451)", str(error)):
            return []
        if "HTTP 403" not in str(error) or re.search("rate limit|abuse", str(error), re.IGNORECASE):
            raise
        skipped.append(f"skipped {repo}: {error}")
        return []


def subject(message):
    """The subject as git shows it: the first lines up to a blank one, joined."""
    lines = (line.rstrip(" \t\r") for line in message.split("\n"))
    return " ".join(takewhile(bool, dropwhile(lambda line: not line, lines)))


def forge_result(name, found, counts, skipped, start, end):
    """What a login did in the period, from (hash, author time, message, number of parents)."""
    rows = [(sha, int(datetime.fromisoformat(time).timestamp()), subject(message), parents) for sha, time, message, parents in found]
    rows = [row for row in rows if str(start) <= local_day(row[1]) <= str(end)]
    commits = [(sha, stamp, text, None) for sha, stamp, text, parents in rows if parents < 2]
    return {"name": name, "commits": commits, "shas": {row[0] for row in rows}, "counts": counts, "skipped": skipped}


def github(host, login, start, end):
    """Commits on default branches, cloned or not, plus the number of pull requests, issues and reviews."""
    token = subprocess.run(["gh", "auth", "token", "--hostname", host, "--user", login], capture_output=True, text=True, check=False)
    if token.returncode:
        sys.exit(f"no login {login} on {host}: run `gh auth login --hostname {host}` ({' '.join(token.stderr.split())})")
    env = os.environ | dict.fromkeys(("GH_TOKEN", "GH_ENTERPRISE_TOKEN"), token.stdout.strip())
    span = f"created:{start}..{end}"
    queries = {
        "prs": f"author:{login} is:pr {span}",
        "merged": f"author:{login} is:pr is:merged {span}",
        "issues": f"author:{login} is:issue {span}",
        "reviews": f"reviewed-by:{login} -author:{login} is:pr {span}",
    }
    counts = {key: api("gh", host, "search/issues?q=" + query.replace(" ", "+"), env)[1]["total_count"] for key, query in queries.items()}
    repos = [r["full_name"] for r in pages("gh", host, "user/repos?sort=pushed", env) if (r["pushed_at"] or "") >= str(start)]
    options, skipped = f"author={login}&since={start - timedelta(2)}T00:00:00Z", []
    with ThreadPoolExecutor(8) as pool:  # stays below GitHub's secondary rate limits
        found = pool.map(lambda repo: repo_commits(skipped, repo, "gh", host, f"repos/{repo}/commits?{options}", env), repos)
        rows = [(c["sha"], c["commit"]["author"]["date"], c["commit"]["message"], len(c["parents"])) for repo in found for c in repo]
    return forge_result("GitHub", rows, counts, skipped, start, end)


def gitlab(host, login, start, end, emails):
    """Commits on all branches, cloned or not, plus the number of merge requests, issues and reviews."""
    span = f"created_after={start}&created_before={end + timedelta(1)}"
    queries = {
        "prs": f"merge_requests?scope=all&author_username={login}&{span}",
        "merged": f"merge_requests?scope=all&author_username={login}&state=merged&{span}",
        "issues": f"issues?scope=created_by_me&{span}",  # gitlab.com refuses scope=all here
        "reviews": f"merge_requests?scope=all&reviewer_username={login}&not%5Bauthor_username%5D={login}&{span}",
    }
    totals = {key: re.search(r"(?im)^x-total: (\d+)", api("glab", host, f"{query}&per_page=1")[0]) for key, query in queries.items()}
    counts = {key: int(total[1]) if total else sys.exit(f"no number of {key} in the answer") for key, total in totals.items()}
    projects = [(p["path_with_namespace"], p["id"]) for p in pages("glab", host, f"projects?membership=true&simple=true&last_activity_after={start}")]
    # `author` is a regular expression that minds the case.
    authors = [quote("".join(f"[{c}]" if c.lower() == c.upper() else f"[{c.lower()}{c.upper()}]" for c in email), safe="") for email in emails]
    paths = [
        (name, f"projects/{number}/repository/commits?all=true&author={author}&since={start - timedelta(2)}") for name, number in projects for author in authors
    ]
    skipped = []
    with ThreadPoolExecutor(8) as pool:
        found = [c for repo in pool.map(lambda path: repo_commits(skipped, path[0], "glab", host, path[1]), paths) for c in repo]
    own = {email.lower() for email in emails}
    rows = [(c["id"], c["authored_date"], c["message"], len(c["parent_ids"])) for c in found if c["author_email"].lower() in own]
    return forge_result("GitLab", rows, counts, sorted(set(skipped)), start, end)


def local_day(stamp):
    return datetime.fromtimestamp(stamp).date().isoformat()


def unique_commits(rows, start, end):
    """Changed lines by (author time, subject). The same hash is the same commit, whatever a forge did to its subject; the same time
    and subject is a rebased or cherry-picked copy. None = size unknown."""
    known = {}  # hash or (time, subject) -> (name, all its keys, size)
    for sha, stamp, subject, size in rows:
        if str(start) <= local_day(stamp) <= str(end):
            name, keys = (stamp, subject), {sha, (stamp, subject)}
            for old_name, old_keys, old_size in [known[key] for key in (name, sha) if key in known]:
                name, keys = old_name, keys | old_keys
                # A shallow clone shows its oldest commit as adding everything, so the smallest size is the real one.
                size = min((n for n in (size, old_size) if n is not None), default=None)
            known |= dict.fromkeys(keys, (name, keys, size))
    return {name: size for name, _, size in known.values()}


def git_stats(commits, start, end):
    times = [datetime.fromtimestamp(stamp) for stamp, _ in commits]
    days, hours, months = Counter(str(t.date()) for t in times), Counter(t.hour for t in times), Counter(f"{t:%Y-%m}" for t in times)
    period_days = [str(start + timedelta(i)) for i in range((end - start).days + 1)]
    longest = streak = 0
    for day in period_days:
        streak = streak + 1 if day in days else 0
        longest = max(longest, streak)
    by_month = {month: months[month] for month in dict.fromkeys(day[:7] for day in period_days)}
    return {"commits": len(times), "days": days, "streak": longest, "hours": [hours[h] for h in range(24)], "months": by_month}


def complete_since(days, start, today):
    """First day with complete AI logs of one host. Only Claude Code deletes old ones (after 30 days by default), leaving a few strays:
    skip the oldest 1 % of its tokens to get past them, but not the last 30 days."""
    claude = sorted((d["period"], a["totalTokens"]) for d in days for a in d["agents"] if a["agent"] == "claude")
    strays = sum(tokens for _, tokens in claude) / 100
    for day, tokens in claude:
        strays -= tokens
        if strays < 0:
            return min(day, str(today - timedelta(30)))
    return str(start)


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
    measured, scaled = (sum(n for day, n in sizes if day >= first) for first in (since, start))
    if days and scaled and not measured:
        sys.exit(
            f"No commits since {since}, the first day with complete AI logs, so the time before cannot be estimated: set an earlier `usage_since` in {CONFIG}"
        )
    return {"since": since, "factor": scaled / measured if measured else 1, "models": [m for m in models.values() if m["tokens"]]}


def forge_stats(forges):
    """Every commit once, however many accounts and forges list it."""
    counts = {key: sum(f["counts"][key] for f in forges) for key in ("prs", "merged", "issues", "reviews")}
    return {"names": sorted({f["name"] for f in forges}), "commits": len(set().union(*(f["shas"] for f in forges)))} | counts


def summarize(config, hosts, forges, start, end, today):
    # Hosts first: the subject git knows is the right one.
    commits = unique_commits([row for source in [*hosts, *forges] for row in source["commits"]], start, end)
    if not commits:
        sys.exit(f"No commits by {', '.join(config['emails'])} from {start} to {end}: check {CONFIG}")
    days = [day for h in hosts for day in h["usage"]]
    first = min((c for h in hosts for c in h["agent_commits"]), default=None)
    # Nobody used an agent before the first trace of one, so nothing is estimated for that time.
    traces = [*(c[0] for h in hosts for c in h["agent_commits"]), *(stamp for h in hosts for stamp in h["first_prompts"])]
    ai_start = max(str(start), min([*map(local_day, traces), *(d["period"] for d in days)], default=""))
    since = max([ai_start, *(complete_since(h["usage"], start, today) for h in hosts)])
    if start <= config.get("usage_since", date.min) <= end:
        since = str(config["usage_since"])
    return {
        "start": str(start),
        "end": str(end),
        "git": git_stats(commits, start, end),
        "forges": forge_stats(forges),
        "ai": ai_stats(days, commits, min(ai_start, since), since),
        "first": {"day": local_day(first[0]), "agent": first[1]} if first and local_day(first[0]) <= str(end) else None,
    }


def listed(value):
    return [value] if isinstance(value, str) else value


def collect(config, start, end, today):
    print(f"Reading {', '.join([*config['hosts'], *config.get('github', {})])}; this can take a few minutes.", flush=True)
    with ThreadPoolExecutor() as pool:
        hosts = [pool.submit(scan, name, host, start, end, config["emails"]) for name, host in config["hosts"].items()]
        forges = [pool.submit(github, host, login, start, end) for host, logins in config.get("github", {}).items() for login in listed(logins)]
        forges += [pool.submit(gitlab, host, login, start, end, config["emails"]) for host, login in config.get("gitlab", {}).items()]
        answers = [f.result() for f in forges]
        for line in (line for forge in answers for line in forge["skipped"]):
            print(line, file=sys.stderr)
        return summarize(config, [f.result() for f in hosts], answers, start, end, today)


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
    parser.add_argument("year", nargs="?", type=int, help="January to December of that year instead of the last 365 days")
    parser.add_argument("--redraw", action="store_true", help=f"reuse {DATA}, for trying out colors and card.html")
    args, config = parser.parse_args(), load_config()
    if not args.redraw:
        today = date.today()
        start, end = period(args.year, today)
        DATA.write_text(json.dumps(collect(config, start, end, today), indent=1))
    data = json.loads(DATA.read_text()) | {"color": config.get("color", "#e76624")}
    if not config.get("first_agent_commit", True):
        data["first"] = None
    draw(data, config.get("language", "en"))
    print(IMAGE.resolve())
