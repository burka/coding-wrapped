"""Runs on every host (over stdin, installs nothing): prints own commits and AI usage as one JSON object.

Only timestamps, commit subjects, line counts, token totals and the names of agents leave the host, never code or chats.
"""

import glob
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

SKIP = {"node_modules", "target", "snap", ".cache", ".cargo", ".rustup", ".npm", ".bun", ".local", ".git"}
MAX_DEPTH = 8
GENERATED = re.compile(r"(^|/)(node_modules|vendor|dist|build|target)/|lock(\.json|\.yaml|b)?$|go\.sum$|\.(min\.\w+|map|snap|svg|csv|jsonl?)$")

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
    return sorted({path for p in patterns for path in glob.glob(os.path.expanduser(p))})


def git_dirs(root):
    for path, dirs, files in os.walk(root):
        if ".git" in dirs:
            yield os.path.join(path, ".git")
        if path.endswith(".git") and "HEAD" in files and "objects" in dirs:  # bare repository
            yield path
        too_deep = path[len(root) :].count("/") >= MAX_DEPTH
        dirs[:] = [] if too_deep else [d for d in dirs if d not in SKIP]


def changed_lines(numstat):
    rows = [line.split("\t", 2) for line in numstat.splitlines() if line]
    return sum(int(added) + int(deleted) for added, deleted, path in rows if added != "-" and not GENERATED.search(path))


def own_commits(git_dir, emails, *options):
    """(hash, author time, subject, rest of the output) from all branches, whether or not the repository has a remote."""
    log = subprocess.run(
        ["git", "--git-dir", git_dir, "log", "--branches", "--remotes", "--no-merges", "--fixed-strings", *(f"--author=<{e}>" for e in emails), *options],
        check=False,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=os.environ | {"GIT_NO_LAZY_FETCH": "1"},
    )
    if log.returncode:
        print(f"skipped {git_dir}: {log.stderr.strip()}", file=sys.stderr)
    for record in log.stdout.split("\0")[1:]:
        head, _, rest = record.partition("\n")
        sha, stamp, email, subject = head.split("\t", 3)
        if email in emails:
            yield sha, int(stamp), subject, rest


def commits(git_dir, start, emails):
    """[hash, author time, subject, changed lines]"""
    # Two days earlier because of time zones; wrapped.py knows the exact period.
    since = f"--since={date.fromisoformat(start) - timedelta(2)}T00:00:00"
    found = own_commits(git_dir, emails, since, "--numstat", "--no-renames", "--format=%x00%H%x09%at%x09%ae%x09%s")
    return [(sha, stamp, subject, changed_lines(numstat)) for sha, stamp, subject, numstat in found]


def agent_commits(git_dir, emails):
    """[author time, agent] of the first commit marked by a coding agent, in any year; empty if there is none."""
    found = own_commits(git_dir, emails, "--regexp-ignore-case", *(f"--grep={mark}" for mark in MARKS), "--format=%x00%H%x09%at%x09%ae%x09%s%n%b")
    return sorted((stamp, next(agent for mark, agent in MARKS.items() if mark in f"{subject}\n{body}".lower())) for _, stamp, subject, body in found)[:1]


def first_prompts(agents):
    """Time of the first prompt per Claude Code directory: its prompt history outlives its logs."""
    for directory in expand(agents.get("CLAUDE_CONFIG_DIR", ["~/.claude"])):
        history = os.path.join(directory, "history.jsonl")
        if os.path.exists(history):
            with open(history) as lines:
                yield from (json.loads(line)["timestamp"] // 1000 for line in [lines.readline()] if line.strip())


def usage(start, end, agents):
    dirs = {variable: ",".join(expand(patterns)) for variable, patterns in agents.items() if expand(patterns)}
    # A login shell, because node version managers set PATH only there.
    command = f"npx -y ccusage@latest daily --json --by-agent --since {start} --until {end}"
    done = subprocess.run(
        [os.environ.get("SHELL", "bash"), "-lic", command],
        check=False,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        env=os.environ | dirs | {"DO_NOT_TRACK": "1"},
    )
    if done.returncode:
        sys.exit(f"ccusage failed (is Node.js installed?):\n{done.stderr}")
    return json.loads(done.stdout[done.stdout.index("{") :])["daily"]


def main(job):
    with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
        ai = pool.submit(usage, job["start"], job["end"], job["agents"])
        found = sorted({g for root in expand(job["repos"]) for g in git_dirs(root)})
        marked = pool.map(lambda g: agent_commits(g, job["emails"]), found)
        rows = [row for repo in pool.map(lambda g: commits(g, job["start"], job["emails"]), found) for row in repo]
        first = [c for repo in marked for c in repo]
        print(json.dumps({"commits": rows, "usage": ai.result(), "agent_commits": first, "first_prompts": list(first_prompts(job["agents"]))}))


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
