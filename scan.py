"""Runs on every host (over stdin, installs nothing): prints own commits and AI usage as one JSON object.

Only timestamps, commit subjects, line counts and token totals leave the host, never code or chats.
"""
import glob, json, os, re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

SKIP = {"node_modules", "target", "snap", ".cache", ".cargo", ".rustup", ".npm", ".bun", ".local", ".git"}
MAX_DEPTH = 8
GENERATED = re.compile(r"(^|/)(node_modules|vendor|dist|build|target)/|lock(\.json|\.yaml|b)?$|go\.sum$|\.(min\.\w+|map|snap|svg|csv|jsonl?)$")


def expand(patterns):
    return sorted({path for p in patterns for path in glob.glob(os.path.expanduser(p))})


def git_dirs(root):
    for path, dirs, files in os.walk(root):
        if ".git" in dirs:
            yield os.path.join(path, ".git")
        if path.endswith(".git") and "HEAD" in files and "objects" in dirs:  # bare repository
            yield path
        too_deep = path[len(root):].count("/") >= MAX_DEPTH
        dirs[:] = [] if too_deep else [d for d in dirs if d not in SKIP]


def changed_lines(numstat):
    rows = [line.split("\t", 2) for line in numstat.splitlines() if line]
    return sum(int(added) + int(deleted) for added, deleted, path in rows if added != "-" and not GENERATED.search(path))


def commits(git_dir, year, emails):
    """[author time, subject, changed lines] from all branches, whether or not the repository has a remote."""
    log = subprocess.run(
        ["git", "--git-dir", git_dir, "log", "--branches", "--remotes", "--no-merges", "--fixed-strings",
         f"--since={year - 1}-12-30", "--numstat", "--no-renames", "--format=%x00%at%x09%ae%x09%s", *(f"--author=<{e}>" for e in emails)],
        capture_output=True, encoding="utf-8", errors="replace", env=os.environ | {"GIT_NO_LAZY_FETCH": "1"})
    if log.returncode:
        print(f"skipped {git_dir}: {log.stderr.strip()}", file=sys.stderr)
    for record in log.stdout.split("\0")[1:]:
        head, _, numstat = record.partition("\n")
        stamp, email, subject = head.split("\t", 2)
        if email in emails:
            yield int(stamp), subject, changed_lines(numstat)


def usage(year, agents):
    dirs = {variable: ",".join(expand(patterns)) for variable, patterns in agents.items() if expand(patterns)}
    # A login shell, because node version managers set PATH only there.
    command = f"npx -y ccusage@latest daily --json --by-agent --since {year}0101 --until {year}1231"
    done = subprocess.run([os.environ.get("SHELL", "bash"), "-lic", command], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL, text=True, env=os.environ | dirs | {"DO_NOT_TRACK": "1"})
    if done.returncode:
        sys.exit(f"ccusage failed (is Node.js installed?):\n{done.stderr}")
    return json.loads(done.stdout[done.stdout.index("{"):])["daily"]


year, emails, repos, agents = json.loads(sys.argv[1])
with ThreadPoolExecutor(max(1, (os.cpu_count() or 2) // 2)) as pool:
    ai = pool.submit(usage, year, agents)
    found = sorted({g for root in expand(repos) for g in git_dirs(root)})
    rows = [row for repo in pool.map(lambda g: list(commits(g, year, emails)), found) for row in repo]
    print(json.dumps({"commits": rows, "usage": ai.result()}))
