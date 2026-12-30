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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from functools import partial
from itertools import count, dropwhile, takewhile
from pathlib import Path
from statistics import median
from time import sleep, time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit(f"Python 3.11 or newer is needed, this is {sys.version.split()[0]}: https://www.python.org/downloads/")
import tomllib  # noqa: E402

HERE = Path(__file__).parent
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "coding-wrapped/config.toml"
DATA, IMAGE = Path("wrapped.json"), Path("wrapped.png")
MAX_LINES = 1000  # per commit, so that single imports do not dominate the estimate
CHROMES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)
TEMPLATE = """\
emails = [{email}]  # every address you commit with
color = "#e76624"
language = "en"  # any file in i18n/
first_agent_commit = true  # show the day of your first commit with a coding agent
# First day your AI logs are complete; the time before, back to your first use of an agent, is estimated from commit sizes.
# Found automatically, set it if that is wrong.
# usage_since = {year}-01-01

# Optional extras: pull requests, issues, reviews and repositories you have not cloned. Clones count from any git server.
[github]  # host = login or [logins], as in `gh auth status`
{github}

# [gitlab]  # host = username, one per host, as in `glab auth status`
# "gitlab.com" = "me"

# One block per machine: "local" or anything ssh accepts.
# repos: searched recursively, clones without a remote count too. [] = no repos.
# agents: only for directories ccusage does not find itself, see https://ccusage.com/guide/environment-variables
[hosts.local]
repos = ["~"]
agents = {{ CLAUDE_CONFIG_DIR = ["~/.claude*/", "~/.config/claude/"] }}

# [hosts."me@server.example.com"]
# repos = ["~/work"]
# usage = false  # do not read AI logs there
"""


def is_text(value):
    return isinstance(value, str) and bool(value) and "\0" not in value  # which no program accepts as an argument


def is_list(value):
    return isinstance(value, list) and all(map(is_text, value))


def is_table(value, *checks):
    return isinstance(value, dict) and all(any(check(v) for check in checks) for v in value.values())


# Every key of the config, what it has to be, and an example.
KEYS = {
    "emails": (lambda v: is_list(v) and v, 'emails = ["me@example.com"]'),
    "color": (is_text, 'color = "#e76624"'),
    "language": (is_text, 'language = "en"'),
    "first_agent_commit": (lambda v: isinstance(v, bool), "first_agent_commit = true"),
    "usage_since": (lambda v: type(v) is date, "usage_since = 2025-01-31"),
    "github": (lambda v: is_table(v, is_text, is_list), '`"github.com" = "login"` below `[github]`'),
    "gitlab": (lambda v: is_table(v, is_text), '`"gitlab.com" = "username"` below `[gitlab]`'),
    "hosts": (lambda v: is_table(v, lambda host: isinstance(host, dict)) and is_list(list(v)) and v, '`[hosts.local]` or `[hosts."me@server.example.com"]`'),
}
HOST_KEYS = {
    "repos": (is_list, 'repos = ["~"]'),
    "agents": (lambda v: is_table(v, is_list) and all(re.fullmatch(r"[A-Za-z_]\w*", name) for name in v), 'agents = { CLAUDE_CONFIG_DIR = ["~/.claude"] }'),
    "usage": (lambda v: isinstance(v, bool), "usage = false"),
}


LOOK = ("color", "language", "first_agent_commit")  # all that matters if nothing is read with the config


def checked(config, needed=("emails", "hosts")):
    """The config, if every key is known and has the right type."""
    hosts = config.get("hosts") if isinstance(config.get("hosts"), dict) else {}
    tables = [("", KEYS, dict.fromkeys(needed) | config)]
    tables += [(f" in [hosts.{json.dumps(name)}]", HOST_KEYS, host) for name, host in hosts.items() if isinstance(host, dict)]
    for where, keys, table in tables:
        for key, value in table.items():
            if key not in keys:
                sys.exit(f"{CONFIG}: unknown key `{key}`{where}; there are {', '.join(keys)} (names with dots need quotes)")
            valid, example = keys[key]
            if not valid(value):
                sys.exit(f"{CONFIG}: `{key}`{where} is {'missing' if value is None else 'wrong'}; example: {example}")
    return config


def run(cmd, **kw):
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)
    if done.returncode:
        sys.exit(f"failed: {shlex.join(map(str, cmd))[:200]}\n{done.stderr.strip()}")
    return done


def create_config():
    def output(*cmd):
        return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout.strip() if shutil.which(cmd[0]) else ""

    email = output("git", "config", "--global", "user.email")
    logins = {}
    for host, login in re.findall(r"Logged in to (\S+) account (\S+)", output("gh", "auth", "status")):
        logins.setdefault(host, []).append(login)
    github = "\n".join(f"{json.dumps(host)} = {json.dumps(names if len(names) > 1 else names[0])}" for host, names in logins.items())
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(TEMPLATE.format(email=json.dumps(email) if email else "", year=date.today().year, github=github or '# "github.com" = "me"'))
    print(f"Created {CONFIG}\nCheck the email addresses, the logins and the directories with your repositories, add more machines, then run again.")


def load_config(only_look):
    try:
        config = tomllib.loads(CONFIG.read_text(encoding="utf-8")) if CONFIG.exists() else {}
        return checked({key: config[key] for key in LOOK if key in config}, needed=()) if only_look else checked(config)
    except ValueError as error:
        sys.exit(f'{CONFIG}: {error}; example: emails = ["me@example.com"]')


def chrome():
    return next(filter(None, map(shutil.which, CHROMES)), None)


def language_file(config):
    return HERE / "i18n" / f"{config.get('language', 'en')}.json"


def missing(config):
    """Everything that has to be there first, and how to get it."""
    texts, remote = language_file(config), [name for name in config.get("hosts", {}) if name != "local"]
    needs = [
        (os.access(".", os.W_OK), f"permission to write to {Path.cwd()}, where the image goes: run this in another directory"),
        (chrome(), "Chrome or Chromium, draws the image: https://www.google.com/chrome/"),
        (texts.exists(), f"{texts}: copy i18n/en.json to it and translate it, or change `language` in {CONFIG}"),
        (shutil.which("git") or not config.get("hosts"), "git: https://git-scm.com/downloads"),
        (shutil.which("gh") or not config.get("github"), "gh, reads [github]: https://cli.github.com"),
        (shutil.which("glab") or not config.get("gitlab"), "glab, reads [gitlab]: https://gitlab.com/gitlab-org/cli"),
        (shutil.which("ssh") or not remote, f"ssh, reads {', '.join(remote)}: https://www.openssh.com"),
    ]
    return [how for there, how in needs if not there]


def period(year, today):
    return (date(year, 1, 1), date(year, 12, 31)) if year else (today - timedelta(364), today)


def scan(name, host, start, end, emails):
    job = {"start": str(start), "end": str(end), "emails": emails, "repos": host.get("repos", []), "agents": host.get("agents", {})}
    job["usage"] = host.get("usage", True)
    python = ["-I", "-", json.dumps(job)]  # -I: import nothing from the current directory
    cmd = [sys.executable, *python] if name == "local" else ["ssh", "-C", "-o", "BatchMode=yes", "--", name, shlex.join(["python3", *python])]
    done = subprocess.run(cmd, input=(HERE / "scan.py").read_text(encoding="utf-8"), capture_output=True, encoding="utf-8", check=False)
    lines = list(dict.fromkeys(done.stderr.splitlines()))
    if done.returncode:
        reason = "\n".join(line for line in lines if not line.startswith("skipped"))
        sys.exit(f"{reason}; check `ssh {name}`" if done.returncode == 255 else reason)
    return json.loads(done.stdout) | {"skipped": [line for line in lines if line.startswith("skipped")]}


def api(tool, host, path, env=None):
    """Headers and body of a response from `gh` or `glab`."""
    for wait in (10, 30, 60, None):  # seconds until a busy server is asked again
        done = subprocess.run([tool, "api", "-i", "--hostname", host, path], capture_output=True, encoding="utf-8", check=False, env=env)
        if not done.returncode or not wait or not re.search(r"HTTP (429|5\d\d)", done.stderr):
            break
        sleep(wait)
    if done.returncode:
        login = f"; run `{tool} auth login --hostname {host}`" if "HTTP 401" in done.stderr else ""
        sys.exit(f"{path.partition('?')[0]}: {' '.join(done.stderr.split())}{login}")
    head, _, body = done.stdout.replace("\r\n", "\n").partition("\n\n")
    return head, json.loads(body)


def anonymous(root, path):
    """The same from a public API, without a login."""
    url = f"{root}/{path}"
    where = url.partition("?")[0]
    for wait in (10, 30, 60, None):
        try:
            with urlopen(url, timeout=60) as response:
                return str(response.headers), json.load(response)
        except HTTPError as error:
            with error:
                text, headers = error.read().decode(errors="replace"), error.headers
            problem = f"{where}: HTTP {error.code} {error.reason} {' '.join(text.split())[:200] if text.startswith('{') else ''}".rstrip()
            limited = error.code == 429 or "rate limit" in text.lower()
            if not limited and error.code < 500:
                break
        except ValueError:
            sys.exit(f"{where}: the answer is not JSON")
        except OSError as error:
            sys.exit(f"{where}: {error}")
        if wait and limited:
            until_reset = int(headers.get("X-RateLimit-Reset") or 0) - int(time()) + 1
            wait = int(headers.get("Retry-After") or 0) or (until_reset if until_reset > 0 else wait)
            if wait > 600:
                sys.exit(f"{where}: rate limit reached, try again in {wait // 60 + 1} minutes")
        if wait:
            sleep(wait)
    sys.exit(problem)


def responses(get, path):
    """The bodies of all pages. GitLab does not tell how many there are, so one after the other."""
    for page in count(1):
        head, body = get(f"{path}&per_page=100&page={page}")
        yield body
        if 'rel="next"' not in head:
            return


def pages(get, path):
    return (item for body in responses(get, path) for item in body)


def repo_commits(skipped, repo, get, path):
    """All commits of one repository; none if it is empty or gone, or blocked for this login, which is reported."""
    try:
        return list(pages(get, path))
    except SystemExit as error:
        if re.search("HTTP (404|409|451)", str(error)):
            return []
        if "HTTP 403" not in str(error) or re.search("rate limit|abuse", str(error).partition(": ")[2], re.IGNORECASE):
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


def github_counts(get, login, start, end):
    span = f"created:{start}..{end}"
    queries = {
        "prs": f"author:{login} is:pr {span}",
        "merged": f"author:{login} is:pr is:merged {span}",
        "issues": f"author:{login} is:issue {span}",
        "reviews": f"reviewed-by:{login} -author:{login} is:pr {span}",
    }
    return {key: get("search/issues?q=" + query.replace(" ", "+"))[1]["total_count"] for key, query in queries.items()}


def github_rows(found):
    return [(c["sha"], c["commit"]["author"]["date"], c["commit"]["message"], len(c["parents"])) for c in found]


def github(host, login, start, end):
    """Commits on default branches, cloned or not, plus the number of pull requests, issues and reviews."""
    token = subprocess.run(["gh", "auth", "token", "--hostname", host, "--user", login], capture_output=True, text=True, check=False)
    if token.returncode:
        sys.exit(f"no login {login} on {host}: run `gh auth login --hostname {host}` ({' '.join(token.stderr.split())})")
    get = partial(api, "gh", host, env=os.environ | dict.fromkeys(("GH_TOKEN", "GH_ENTERPRISE_TOKEN"), token.stdout.strip()))
    since = start - timedelta(2)  # because of time zones; forge_result knows the exact period
    counts = github_counts(get, login, start, end)
    repos = [r["full_name"] for r in pages(get, "user/repos?sort=pushed") if (r["pushed_at"] or "") >= str(since)]
    options, skipped = f"author={login}&since={since}T00:00:00Z", []
    with ThreadPoolExecutor(8) as pool:  # stays below GitHub's secondary rate limits
        found = pool.map(lambda repo: repo_commits(skipped, repo, get, f"repos/{repo}/commits?{options}"), repos)
        rows = github_rows(c for repo in found for c in repo)
    return forge_result("GitHub", rows, counts, skipped, start, end)


def search_commits(get, login, start, end, skipped):
    """All public commits of a login. The search shows only 1000 per question, so a longer list is split by date."""
    answers = responses(get, f"search/commits?q=author:{login}+author-date:{start}..{end}&sort=author-date")
    first = next(answers)
    if first["total_count"] > 1000 and start < end:
        middle = start + (end - start) // 2
        return search_commits(get, login, start, middle, skipped) + search_commits(get, login, middle + timedelta(1), end, skipped)
    if first["total_count"] > 1000 or first["incomplete_results"]:
        skipped.append(f"skipped some commits from {start} to {end}: GitHub's search does not show all")
    return first["items"] + [commit for body in answers for commit in body["items"]]


def public_github(get, login, start, end):
    """What everybody can see: commits on the default branches of all public repositories, and the usual numbers."""
    get(f"users/{login}")  # the search does not say that a login does not exist
    counts, skipped = github_counts(get, login, start, end), []
    first, last = start - timedelta(2), end + timedelta(1)  # because of time zones; forge_result knows the exact period
    total = get(f"search/commits?q=author:{login}+author-date:{first}..{last}&per_page=1")[1]["total_count"]
    print(f"GitHub {login}: {counted(total, 'commit')}, forks included; without a login that takes about {counted(total // 700 + 1, 'minute')}", flush=True)
    return forge_result("GitHub", github_rows(search_commits(get, login, first, last, skipped)), counts, skipped, start, end)


def gitlab_counts(get, login, start, end, issues):
    span = f"created_after={start}&created_before={end + timedelta(1)}"
    queries = {
        "prs": f"merge_requests?scope=all&author_username={login}&{span}",
        "merged": f"merge_requests?scope=all&author_username={login}&state=merged&{span}",
        "issues": issues,
        "reviews": f"merge_requests?scope=all&reviewer_username={login}&not%5Bauthor_username%5D={login}&{span}",
    }
    totals = {key: re.search(r"(?im)^x-total: (\d+)", get(f"{query}&per_page=1")[0]) for key, query in queries.items()}
    return {key: int(total[1]) if total else sys.exit(f"no number of {key} in the answer") for key, total in totals.items()}


def gitlab_rows(get, projects, options, authors, is_own, skipped):
    """The commits of some authors, given by name or address, in all these projects."""
    # `author` is a regular expression that minds the case, and may match more than wanted.
    patterns = [quote("".join(f"[{c.lower()}{c.upper()}]" if c.isascii() and c.isalnum() else ".*" for c in author), safe="") for author in authors]
    paths = [(p["path_with_namespace"], f"projects/{p['id']}/repository/commits?{options}&author={pattern}") for p in projects for pattern in patterns]
    with ThreadPoolExecutor(8) as pool:
        found = {c["id"]: c for repo in pool.map(lambda path: repo_commits(skipped, path[0], get, path[1]), paths) for c in repo}
    return [(c["id"], c["authored_date"], c["message"], len(c["parent_ids"])) for c in found.values() if is_own(c)]


def gitlab(host, login, start, end, emails):
    """Commits on all branches, cloned or not, plus the number of merge requests, issues and reviews."""
    get = partial(api, "glab", host)
    since = start - timedelta(2)  # because of time zones; forge_result knows the exact period
    issues = f"issues?scope=created_by_me&created_after={start}&created_before={end + timedelta(1)}"  # gitlab.com refuses scope=all here
    counts = gitlab_counts(get, login, start, end, issues)
    projects = pages(get, f"projects?membership=true&simple=true&last_activity_after={since}")
    own, skipped = {email.lower() for email in emails}, []
    rows = gitlab_rows(get, projects, f"all=true&since={since}", emails, lambda c: c["author_email"].lower() in own, skipped)
    return forge_result("GitLab", rows, counts, sorted(set(skipped)), start, end)


def public_gitlab(get, login, start, end):
    """What everybody can see: commits on the default branches of the projects GitLab lists for a user, and the usual numbers."""
    try:
        users = get(f"users?username={login}")[1]
    except SystemExit as error:
        sys.exit(f"{error}; is this a GitLab server? Only those and github.com can be read without a login")
    user = users[0] if users else sys.exit(f"no user {login}")
    # The list of issues needs a login, the events do not; their days are exclusive.
    issues = f"users/{user['id']}/events?action=created&target_type=issue&after={start - timedelta(1)}&before={end + timedelta(1)}"
    counts = gitlab_counts(get, login, start, end, issues)
    projects = pages(get, f"users/{user['id']}/contributed_projects?simple=true")
    # GitLab does not tell whose commit it is, only the name and address in it.
    authors, skipped = [user["name"], *filter(None, [user.get("public_email")])], []
    own = {author.lower() for author in authors}
    since = start - timedelta(2)  # because of time zones; forge_result knows the exact period
    rows = gitlab_rows(get, projects, f"since={since}", authors, lambda c: not own.isdisjoint((c["author_name"].lower(), c["author_email"].lower())), skipped)
    if not rows:
        skipped.append(f"skipped commits: none found by {' or '.join(authors)}, which is how GitLab knows {login}")
    if start < date.today() - timedelta(366):
        skipped.append("skipped projects without a contribution in the last year: GitLab does not list them")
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
    # Only months whose first day is in the period: a rest of a month would look like a bad one.
    by_month = {day[:7]: months[day[:7]] for day in period_days if day.endswith("-01")}
    return {"commits": len(times), "days": days, "streak": longest, "hours": [hours[h] for h in range(24)], "months": by_month}


def claude_tokens(host):
    return sorted((d["period"], a["totalTokens"]) for d in host["usage"] for a in d["agents"] if a["agent"] == "claude")


def complete_since(claude, all_tokens, start, today):
    """First day with complete AI logs of one host. Only Claude Code deletes old ones (after 30 days by default), leaving a few strays:
    skip the oldest 1 % of its tokens to get past them, but not the last 30 days. A host with hardly any tokens has no say."""
    own_tokens = sum(tokens for _, tokens in claude)
    if own_tokens < all_tokens * 0.05:
        return str(start)
    strays = own_tokens / 100
    for day, tokens in claude:
        strays -= tokens
        if strays < 0:
            return min(day, str(today - timedelta(30)))
    return str(start)


def ai_stats(days, commits, start, since):
    """Measured usage per agent and model from `since` on, in total and per day, and the factor that scales it to all commits from `start` on by size."""
    models = {}
    for day, agent in ((d["period"], a) for d in days if d["period"] >= since for a in d["agents"]):
        for m in agent["modelBreakdowns"]:
            total = models.setdefault(f"{agent['agent']} {m['modelName']}", Counter(agent=agent["agent"], model=m["modelName"], days=Counter()))
            tokens = m["inputTokens"] + m["outputTokens"] + m["cacheReadTokens"] + m["cacheCreationTokens"]
            total["cached"] += m["cacheReadTokens"]
            total["tokens"] += tokens
            total["days"][day] += tokens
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
        if "emails" not in config:
            sys.exit(f"No public commits from {start} to {end}")
        sys.exit(f"No commits by {', '.join(config['emails'])} from {start} to {end}: check {CONFIG}")
    days = [day for h in hosts for day in h["usage"]]
    first = min((c for h in hosts for c in h["agent_commits"]), default=None)
    # Nobody used an agent before the first trace of one, so nothing is estimated for that time.
    traces = [*(c[0] for h in hosts for c in h["agent_commits"]), *(stamp for h in hosts for stamp in h["first_prompts"])]
    ai_start = max(str(start), min([*map(local_day, traces), *(d["period"] for d in days)], default=""))
    claude = [claude_tokens(h) for h in hosts]
    all_tokens = sum(tokens for rows in claude for _, tokens in rows)
    since = max([ai_start, *(complete_since(rows, all_tokens, start, today) for rows in claude)])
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


def configured(config, start, end):
    """What to call for every host and login."""
    emails = config["emails"]
    sources = {name: (scan, name, host, start, end, emails) for name, host in config["hosts"].items()}
    sources |= {f"GitHub {login}@{host}": (github, host, login, start, end) for host, logins in config.get("github", {}).items() for login in listed(logins)}
    sources |= {f"GitLab {login}@{host}": (gitlab, host, login, start, end, emails) for host, login in config.get("gitlab", {}).items()}
    return sources


def public(profiles, start, end):
    """What to call for every (server, login)."""
    sources = {}
    for server, login in profiles:
        host = server.partition("://")[2]
        name, read, root = ("GitHub", public_github, "https://api.github.com") if host == "github.com" else ("GitLab", public_gitlab, f"{server}/api/v4")
        sources[f"{name} {login}@{host}"] = (read, partial(anonymous, root), login, start, end)
    return sources


def collect(sources):
    """What the hosts and the forges found, and why the others failed."""
    print(f"Reading {', '.join(sources)}; this can take a few minutes.", flush=True)
    found, failures = {}, []
    with ThreadPoolExecutor(len(sources)) as pool:
        running = {pool.submit(*call): name for name, call in sources.items()}
        for done in as_completed(running):
            name = running[done]
            try:
                found[name] = done.result()
            except (Exception, SystemExit) as error:  # the others may still succeed
                failures.append(f"{name}: {error if isinstance(error, SystemExit) else repr(error)}")
                print(f"{name}: failed", flush=True)
                continue
            print(f"{name}: {counted(len(found[name]['commits']), 'commit')}", flush=True)
            for line in found[name]["skipped"]:
                print(f"{name}: {line}", file=sys.stderr)
    # In the order of the config, whoever was first.
    hosts, forges = ([found[name] for name, call in sources.items() if name in found and (call[0] is scan) == is_host] for is_host in (True, False))
    return hosts, forges, failures


def counted(number, what):
    return f"{number:,} {what}{'' if number == 1 else 's'}"


def draw(data, config):
    data |= {"color": config.get("color", "#e76624"), "language": config.get("language", "en")}
    data["texts"] = json.loads(language_file(config).read_text(encoding="utf-8"))
    if not config.get("first_agent_commit", True):
        data["first"] = None
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        page = Path(tmp).resolve() / "card.html"
        card = (HERE / "card.html").read_text(encoding="utf-8")
        page.write_text(card.replace("/*DATA*/", json.dumps(data).replace("<", "\\u003c")), encoding="utf-8")
        base = [chrome(), "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={page.parent}/profile"]
        dom = run([*base, "--window-size=540,800", "--dump-dom", page.as_uri()]).stdout
        height = re.search(r'data-height="(\d+)"', dom) or sys.exit("card.html did not render: open it in a browser and check the console.")
        run([*base, f"--window-size=540,{height[1]}", "--force-device-scale-factor=3", f"--screenshot={IMAGE.resolve()}", page.as_uri()])


def saved():
    """The data of the last run."""
    try:
        data = json.loads(DATA.read_text(encoding="utf-8"))
        complete = {"start", "end", "git", "forges", "ai", "first"} <= data.keys()
        if complete and all("days" in model for model in (data["ai"] or {"models": []})["models"]):
            return data
        problem = "is from an older version"
    except FileNotFoundError:
        problem = "does not exist here"
    except (ValueError, AttributeError):
        problem = "is damaged"
    sys.exit(f"{DATA} {problem}: run {sys.argv[0]} without --redraw first")


def make(config, year, profiles):
    """Reads everything and draws it, even if something failed; that is told at the end."""
    today = date.today()
    start, end = period(year, today)
    hosts, forges, failures = collect(public(profiles, start, end) if profiles else configured(config, start, end))
    try:
        if not hosts + forges:
            sys.exit("Nothing could be read, so there is no image.")
        data = summarize(config, hosts, forges, start, end, today)
        DATA.write_text(json.dumps(data, indent=1), encoding="utf-8")
        draw(dict(data), config)
        print(f"{counted(data['git']['commits'], 'commit')} from {start} to {end}")
        ai, skipped = data["ai"], sum(len(source["skipped"]) for source in hosts + forges)
        if ai["models"]:
            print(
                f"AI usage measured since {ai['since']}"
                + (f", extrapolated to the time before by a factor of {ai['factor']:.2f}" if ai["factor"] > 1.005 else "")
            )
        if skipped:
            print(f"{skipped} skipped, see above")
    finally:
        print("".join(f"\nfailed: {failure}" for failure in failures), file=sys.stderr, end="\n" if failures else "")
    print(IMAGE.resolve())
    if failures:
        sys.exit("Fix that and run again: the image is incomplete.")


def profile(url):
    """(server, login) of the address of a profile page."""
    parts = re.fullmatch(r"(?:(https?)://)?(?:www\.)?([\w-]+(?:\.[\w-]+)+(?::\d+)?)/([\w.-]+)/?", url, re.ASCII)
    if not parts:
        raise argparse.ArgumentTypeError(f"{url} is not the address of a profile such as https://github.com/me; a year goes before --public")
    return f"{parts[1] or 'https'}://{parts[2].lower()}", parts[3]


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=f"config: {CONFIG}")
    parser.add_argument("year", nargs="?", type=int, help="January to December of that year instead of the last 365 days")
    parser.add_argument("--redraw", action="store_true", help=f"reuse {DATA}, for trying out colors and card.html")
    parser.add_argument(
        "--public",
        nargs="+",
        type=profile,
        metavar="URL",
        help="read only these public GitHub and GitLab profiles, such as https://github.com/me: no login, no AI usage",
    )
    args = parser.parse_args()
    if args.redraw and args.public:
        parser.error("--redraw draws the last run again, whatever was read: leave out --public")
    if args.redraw and args.year:
        parser.error("--redraw draws the last run again, whatever its period: leave out the year")
    if args.year is not None and not 1970 <= args.year <= date.today().year:
        parser.error(f"the year has to be between 1970 and {date.today().year}")
    only_look = args.redraw or bool(args.public)
    if not only_look and not CONFIG.exists():
        return create_config()
    config = load_config(only_look)
    if needed := missing(config):
        sys.exit("\n".join(["Missing:", *needed]))
    if args.redraw:
        draw(saved(), config)
        print(IMAGE.resolve())
    else:
        make(config, args.year, args.public)


if __name__ == "__main__":
    main()
