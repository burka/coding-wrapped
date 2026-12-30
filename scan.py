"""Runs on every host (over stdin, installs nothing): prints own commits and AI usage as one JSON object.

Only timestamps, commit subjects, line counts, token totals and the names of agents leave the host, never code or chats.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

SKIP = {"node_modules", "target", "snap", ".cache", ".cargo", ".rustup", ".npm", ".bun", ".local", ".git"}
MAX_DEPTH = 8
GENERATED = re.compile(r"(^|/)(node_modules|vendor|dist|build|target)/|[._-]lock(\.json|\.yaml|b)?$|go\.sum$|\.(min\.\w+|map|snap|svg|csv|jsonl?)$")

GIT_CONFIG = ["core.fsmonitor=false", "core.attributesFile=/dev/null", "diff.orderFile=/dev/null", "core.quotePath=false"]

GIT_MINUTES = 10

CCUSAGE = "npx -y ccusage@20.1.7"
AGENT_LOGS = ["~/.claude*/projects", "~/.config/claude/projects", "~/.codex", "~/.local/share/opencode"]

# What coding agents leave in the commits they help with.
MARKS = {
    "noreply@anthropic.com": "Claude Code",
    "generated with [claude code]": "Claude Code",
    "noreply@openai.com": "Codex",
    "copilot@users.noreply.github.com": "Copilot",
    "cursoragent@cursor.com": "Cursor",
    "noreply@opencode.ai": "OpenCode",
    "noreply@aider.chat": "Aider",
}


def expand(patterns):
    return sorted({os.path.abspath(path) for p in patterns for path in glob.glob(os.path.expanduser(p))})


def skipped(what, why):
    line = f"skipped {what}: {' '.join(why.split())}"
    print("".join(c if c.isprintable() else ascii(c)[1:-1] for c in line), file=sys.stderr)  # names can contain terminal commands


def git(git_dir, *args, errors="surrogateescape"):
    """Runs git on a repository that can come from a stranger, so nothing in it may start a program, fill the memory or stop the scan."""
    # The config can name programs to run: for signatures, for diffs and for fetching what is missing.
    # Config and links can lead to endless files, so git gets a limit of 4 GB, set by a shell because threads rule out preexec_fn.
    limited = ["/bin/sh", "-c", 'ulimit -d 4000000 2>/dev/null; exec "$@"', "sh"]
    config = [arg for value in GIT_CONFIG for arg in ("-c", value)]
    try:
        done = subprocess.run(
            [*limited, "git", *config, "--git-dir", git_dir, *args],
            check=False,
            cwd="/",  # git reads .gitattributes of the current directory
            capture_output=True,
            encoding="utf-8",
            errors=errors,
            # GIT_ALLOW_PROTOCOL is for git before 2.45, LANGUAGE for messages in English.
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "LANGUAGE": "en"},
            timeout=GIT_MINUTES * 60,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(git_dir, 1, "", f"git did not finish within {GIT_MINUTES} minutes")
    done.stderr = done.stderr.strip() or f"git ended with {done.returncode}"
    return done


def shared_git_dir(file):
    """Where the `.git` file of a submodule or worktree leads; all worktrees share one repository, which needs reading only once."""
    done = git(file, "rev-parse", "--git-common-dir")
    return os.path.realpath(os.path.join("/", done.stdout.rstrip("\n"))) if done.returncode == 0 else file


def git_dirs(root):
    for path, dirs, files in os.walk(root):
        if ".git" in dirs:
            yield os.path.join(path, ".git")
        if ".git" in files:
            yield shared_git_dir(os.path.join(path, ".git"))
        if path.endswith(".git") and "HEAD" in files and "objects" in dirs:  # bare repository
            yield path
        too_deep = path[len(root) :].count("/") >= MAX_DEPTH
        dirs[:] = [] if too_deep else [d for d in dirs if d not in SKIP or os.path.exists(os.path.join(path, d, ".git"))]


def changed_lines(numstat):
    rows = [line.split("\t", 2) for line in numstat.split("\n") if line]
    return sum(int(added) + int(deleted) for added, deleted, path in rows if added != "-" and not GENERATED.search(path))


def git_log(git_dir, emails, *options):
    """Own commits from all branches, whether or not the repository has a remote."""
    safe = ["--no-show-signature", "--no-ext-diff", "--no-textconv", "--no-mailmap"]
    authors = ["--fixed-strings", "--regexp-ignore-case", *(f"--author=<{e}>" for e in emails)]
    return git(git_dir, "log", *safe, "--branches", "--remotes", "--no-merges", *authors, *options, errors="replace")


def own_commits(log, emails):
    """(hash, author time, subject, rest of the output); a commit without a usable time is left out."""
    for record in log.stdout.split("\0")[1:]:
        head, _, rest = record.partition("\n")
        sha, stamp, email, subject = head.split("\t", 3)
        if email.lower() in emails and re.fullmatch(r"\d{1,10}", stamp):
            yield sha, int(stamp), subject, rest


def commits(git_dir, start, emails):
    """[hash, author time, subject, changed lines], without lines if the clone has no files (git clone --filter=blob:none)."""
    # Two days earlier because of time zones; wrapped.py knows the exact period.
    options = [f"--since={date.fromisoformat(start) - timedelta(2)}T00:00:00", "--no-renames", "--format=%x00%H%x09%at%x09%ae%x09%s"]
    log = git_log(git_dir, emails, *options, "--numstat")
    sized = log.returncode == 0
    if not sized:
        why = log.stderr
        log = git_log(git_dir, emails, *options)
        if log.returncode == 0 and "fetch" not in why:  # a clone without files is fine
            skipped(f"sizes in {git_dir}", why)
    if log.returncode:
        skipped(git_dir, log.stderr)
    return [(sha, stamp, subject, changed_lines(numstat) if sized else None) for sha, stamp, subject, numstat in own_commits(log, emails)]


def agent_commits(git_dir, emails):
    """[author time, agent] of the first commit marked by a coding agent, in any year; empty if there is none."""
    log = git_log(git_dir, emails, *(f"--grep={mark}" for mark in MARKS), "--format=%x00%H%x09%at%x09%ae%x09%s%n%b")
    texts = ((stamp, f"{subject}\n{body}".lower()) for _, stamp, subject, body in own_commits(log, emails))
    # git takes some more letters for the same than lower() does, so there may be no mark.
    return sorted((stamp, agent) for stamp, text in texts for agent in [next((MARKS[mark] for mark in MARKS if mark in text), None)] if agent)[:1]


def first_prompts(claude_dirs):
    """Time of the first prompt per Claude Code directory: its prompt history outlives its logs."""
    for directory in claude_dirs:
        history = os.path.join(directory, "history.jsonl")
        if os.path.exists(history):
            with open(history, encoding="utf-8") as lines:
                yield from (json.loads(line)["timestamp"] // 1000 for line in [lines.readline()] if line.strip())


def usage(start, end, agent_dirs):
    # ccusage refuses Claude directories without logs.
    agent_dirs = {key: [p for p in paths if key != "CLAUDE_CONFIG_DIR" or os.path.isdir(os.path.join(p, "projects"))] for key, paths in agent_dirs.items()}
    dirs = {key: ",".join(paths) for key, paths in agent_dirs.items() if paths}
    # A login shell, because node version managers set PATH only there.
    done = subprocess.run(
        [os.environ.get("SHELL", "bash"), "-lic", f"{CCUSAGE} daily --json --by-agent --since {start} --until {end}"],
        check=False,
        cwd=os.path.expanduser("~"),  # npx prefers packages and settings of the current directory
        capture_output=True,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        env={**os.environ, **dirs, "DO_NOT_TRACK": "1"},
    )
    if done.returncode == 127:  # command not found
        logs = expand(AGENT_LOGS) + [path for paths in agent_dirs.values() for path in paths]
        if not logs:
            return []
        sys.exit(f"npx is missing, needed to read {logs[0]}: install Node.js there or set `usage = false` for this host")
    if done.returncode or "{" not in done.stdout:
        sys.exit(f"ccusage failed: {done.stderr.strip() or done.stdout.strip()}")
    return json.loads(done.stdout[done.stdout.index("{") :])["daily"]


def main(job):
    if job["repos"] and not shutil.which("git"):
        sys.exit("git is missing: install it there")
    emails = [email.lower() for email in job["emails"]]
    for pattern in job["repos"]:
        if not expand([pattern]):
            skipped(pattern, "no such directory")
    agent_dirs = {variable: expand(patterns) for variable, patterns in job["agents"].items()} if job["usage"] else {}
    prompts = list(first_prompts(agent_dirs.get("CLAUDE_CONFIG_DIR", expand(["~/.claude"])))) if job["usage"] else []
    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        ai = pool.submit(usage, job["start"], job["end"], agent_dirs) if job["usage"] else None
        found = sorted({g for root in expand(job["repos"]) for g in git_dirs(root)})
        marked = pool.map(lambda g: agent_commits(g, emails), found)
        rows = [row for repo in pool.map(lambda g: commits(g, job["start"], emails), found) for row in repo]
        first = [c for repo in marked for c in repo]
        print(json.dumps({"commits": rows, "usage": ai.result() if ai else [], "agent_commits": first, "first_prompts": prompts}))


if __name__ == "__main__":
    if sys.version_info < (3, 8):  # noqa: UP036
        sys.exit("Python 3.8 or newer is needed there")
    main(json.loads(sys.argv[1]))
