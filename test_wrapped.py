"""Needs only Python and git: every test brings its own home, repositories and fake `gh`, `glab`, `npx` and Chrome."""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from datetime import date, datetime, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import scan
import wrapped

HERE = Path(__file__).resolve().parent
GIT = shutil.which("git") or sys.exit("git is needed to run the tests")
ZONE = "Europe/Berlin"
YEAR = date(2025, 1, 1), date(2025, 12, 31)
CHROME = 'for a; do case "$a" in --dump-dom) echo "<body data-height=\\"100\\">";; --screenshot=*) echo png > "${a#--screenshot=}";; esac; done'


def setUpModule():
    os.environ["TZ"] = ZONE
    time.tzset()


def stamp(iso):
    return int(datetime.fromisoformat(iso).timestamp())


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home, self.repos, self.bin = self.tmp / "home", self.tmp / "repos", self.tmp / "bin"
        for directory in (self.home, self.repos, self.bin):
            directory.mkdir()
        # Nothing but these is on PATH, so the tests behave the same whatever is installed.
        self.program("git", f'exec "{GIT}" "$@"')
        self.program("python3", f'exec "{sys.executable}" "$@"')
        self.program("npx", 'echo "$@" >> "$HOME/npx-args"; echo "$CLAUDE_CONFIG_DIR" >> "$HOME/npx-dirs"; echo noise; echo \'{"daily": []}\'')
        self.program("shell", 'exec /bin/sh -c "$2"')  # a login shell would read the profile of the machine
        self.env = {"PATH": str(self.bin), "HOME": str(self.home), "TZ": ZONE, "SHELL": str(self.bin / "shell"), "PYTHONDONTWRITEBYTECODE": "1"}
        self.env |= {"XDG_CONFIG_HOME": str(self.home / ".config"), "GIT_CONFIG_GLOBAL": str(self.home / ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"}

    def program(self, name, script, shebang="#!/bin/sh"):
        (self.bin / name).write_text(f"{shebang}\n{script}\n")
        (self.bin / name).chmod(0o755)

    def git(self, repo, *args, when="2025-03-01T10:00:00+01:00", email="me@example.com", stdin=None):
        who = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in (("NAME", "me"), ("EMAIL", email), ("DATE", when))}
        cmd = [GIT, "-c", "protocol.file.allow=always", "-C", str(self.repos / repo), *args]
        path = {"PATH": os.environ["PATH"]}  # `git submodule` is a shell script
        return subprocess.run(cmd, env=self.env | path | who, check=True, capture_output=True, text=True, input=stdin).stdout.strip()

    def commit(self, repo, message, when="2025-03-01T10:00:00+01:00", file="a", text="line\n", **who):
        if not (self.repos / repo).exists():
            (self.repos / repo).mkdir(parents=True)
            self.git(repo, "init", "-qb", "main")
        with open(self.repos / repo / file, "a") as f:
            f.write(text)
        self.git(repo, "add", file)
        self.git(repo, "commit", "-q", "--cleanup=verbatim", "-m", message, when=when, **who)
        return self.git(repo, "rev-parse", "HEAD")

    def run_scan(self, cwd=None, **job):
        job = {"start": "2025-01-01", "end": "2025-12-31", "emails": ["me@example.com"], "repos": [str(self.repos)], "agents": {}, "usage": True} | job
        script = (HERE / "scan.py").read_text()
        return subprocess.run([sys.executable, "-I", "-", json.dumps(job)], input=script, cwd=cwd, env=self.env, capture_output=True, text=True, check=False)

    def scan(self, **job):
        done = self.run_scan(**job)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout)

    def subjects(self, **job):
        return sorted(subject for _, _, subject, _ in self.scan(**job)["commits"])


class Period(unittest.TestCase):
    def test_default_is_the_last_365_days(self):
        self.assertEqual(wrapped.period(None, date(2026, 6, 15)), (date(2025, 6, 16), date(2026, 6, 15)))

    def test_explicit_year(self):
        self.assertEqual(wrapped.period(2025, date(2026, 6, 15)), YEAR)


class Dedupe(unittest.TestCase):
    def unique(self, *rows):
        return wrapped.unique_commits(rows, *YEAR)

    def test_same_sha_with_another_subject(self):
        found = self.unique(["a", stamp("2025-03-01T10:00"), "local", 5], ["a", stamp("2025-03-01T10:00"), "forge", None])
        self.assertEqual(found, {(stamp("2025-03-01T10:00"), "local"): 5})

    def test_rebased_copy(self):
        found = self.unique(["a", stamp("2025-03-01T10:00"), "x", 5], ["b", stamp("2025-03-01T10:00"), "x", 3])
        self.assertEqual(found, {(stamp("2025-03-01T10:00"), "x"): 3})

    def test_a_late_row_joins_two_known_commits(self):
        when = stamp("2025-03-01T10:00")
        self.assertEqual(self.unique(["a", when, "local", 5], ["b", when, "forge", None], ["a", when, "forge", None]), {(when, "local"): 5})

    def test_different_commits_stay(self):
        one, two = stamp("2025-03-01T10:00"), stamp("2025-03-01T10:01")
        self.assertEqual(len(self.unique(["a", one, "x", 1], ["b", two, "x", 1], ["c", one, "y", 1])), 3)

    def test_period_is_in_local_time(self):
        rows = [
            [iso, stamp(iso), iso, 1] for iso in ("2024-12-31T22:59:00+00:00", "2024-12-31T23:00:00+00:00", "2025-12-31T22:59:00+00:00", "2026-01-01T00:00")
        ]
        self.assertEqual([subject for _, subject in self.unique(*rows)], ["2024-12-31T23:00:00+00:00", "2025-12-31T22:59:00+00:00"])


class GitStats(unittest.TestCase):
    def stats(self, *times, period=YEAR):
        return wrapped.git_stats({(stamp(t), t): 1 for t in times}, *period)

    def test_streak_over_clock_changes_and_month_ends(self):
        self.assertEqual(self.stats("2025-03-29T23:59", "2025-03-30T03:30", "2025-03-31T00:00", "2025-04-01T12:00")["streak"], 4)
        self.assertEqual(self.stats("2025-10-25T23:59", "2025-10-26T02:30", "2025-10-27T00:00")["streak"], 3)
        self.assertEqual(self.stats("2025-02-28T12:00", "2025-03-01T12:00", "2025-03-03T12:00")["streak"], 2)

    def test_streak_over_new_year(self):
        window = wrapped.period(None, date(2026, 6, 15))
        self.assertEqual(self.stats("2025-12-31T12:00", "2026-01-01T12:00", period=window)["streak"], 2)

    def test_months_of_a_year_and_of_a_window(self):
        self.assertEqual(self.stats("2025-02-01T12:00")["months"], {f"2025-{m:02}": int(m == 2) for m in range(1, 13)})
        months = self.stats("2025-06-16T12:00", "2026-06-15T12:00", "2026-06-15T13:00", period=wrapped.period(None, date(2026, 6, 15)))["months"]
        self.assertEqual((len(months), list(months)[0], list(months)[-1]), (12, "2025-07", "2026-06"))  # June 2025 is cut off
        self.assertEqual((months["2025-07"], months["2026-06"]), (0, 2))

    def test_days_and_hours(self):
        stats = self.stats("2025-02-01T12:00", "2025-02-01T12:30")
        self.assertEqual((stats["commits"], stats["days"], stats["hours"][12], len(stats["hours"])), (2, {"2025-02-01": 2}, 2, 24))


def used(day, tokens=100, agent="claude"):
    model = {"modelName": "claude-opus-5", "inputTokens": tokens, "outputTokens": 0, "cacheReadTokens": 0, "cacheCreationTokens": 0, "cost": 1.0}
    return {"period": day, "agents": [{"agent": agent, "totalTokens": tokens, "modelBreakdowns": [model]}]}


def host(commits=(), usage=(), prompts=(), agents=()):
    """What scan.py finds on one machine."""
    rows = [[time, stamp(time), time, 10] for time in commits]
    return {"commits": rows, "usage": list(usage), "agent_commits": [[stamp(t), "Codex"] for t in agents], "first_prompts": [stamp(t) for t in prompts]}


class Summary(unittest.TestCase):
    def summary(self, *hosts, period=YEAR, today=date(2026, 6, 15), forges=(), **config):
        return wrapped.summarize({"emails": ["me@example.com"]} | config, list(hosts), list(forges), *period, today)

    def test_contract(self):
        data = self.summary(host(["2025-02-01T10:00"]))
        self.assertEqual(list(data), ["start", "end", "git", "forges", "ai", "first"])
        self.assertEqual((data["start"], data["end"], data["first"]), ("2025-01-01", "2025-12-31", None))
        self.assertEqual(list(data["git"]), ["commits", "days", "streak", "hours", "months"])
        self.assertEqual(data["forges"], {"names": [], "commits": 0, "prs": 0, "merged": 0, "issues": 0, "reviews": 0})
        self.assertEqual(data["ai"], {"since": "2025-01-01", "factor": 1, "models": []})
        json.dumps(data)

    def test_nothing_is_estimated_before_the_first_trace(self):
        ai = self.summary(host(["2025-02-01T10:00", "2025-07-02T10:00"], [used("2025-07-01", 1000)], prompts=["2025-07-01T09:00"]))["ai"]
        self.assertEqual((ai["since"], ai["factor"]), ("2025-07-01", 1))

    def test_estimate_by_commit_size(self):
        found = host(["2025-02-01T10:00", "2025-07-02T10:00"], [used("2025-07-01")], agents=["2024-01-01T10:00"])
        ai = self.summary(found, usage_since=date(2025, 7, 1))["ai"]
        self.assertEqual((ai["since"], ai["factor"]), ("2025-07-01", 2))

    def test_tokens_per_model_and_day(self):
        found = host(["2025-07-02T10:00"], [used("2025-07-01", 100), used("2025-07-03", 50)])
        other = host([], [used("2025-07-03", 7)])
        (model,) = self.summary(found, other)["ai"]["models"]
        self.assertEqual((model["tokens"], model["days"]), (157, {"2025-07-01": 100, "2025-07-03": 57}))

    def test_usage_since_outside_the_period_is_ignored(self):
        for day in (date(2026, 6, 1), date(2024, 6, 1)):
            ai = self.summary(host(["2025-07-02T10:00"], [used("2025-07-01")]), usage_since=day)["ai"]
            self.assertEqual((ai["since"], len(ai["models"])), ("2025-07-01", 1))

    def test_latest_complete_day_of_all_hosts_counts(self):
        early = host(["2025-02-01T10:00", "2025-08-02T10:00"], [used("2025-02-01")])
        self.assertEqual(self.summary(early, host([], [used("2025-08-01")]))["ai"]["since"], "2025-08-01")

    def test_a_host_with_few_tokens_does_not_move_the_measured_day(self):
        large = host(["2025-02-01T10:00", "2025-12-12T10:00"], [used("2025-02-01", 960)])
        self.assertEqual(self.summary(large, host([], [used("2025-12-11", 40)]))["ai"]["since"], "2025-02-01")
        self.assertEqual(self.summary(large, host([], [used("2025-12-11", 60)]))["ai"]["since"], "2025-12-11")
        self.assertEqual(self.summary(host(["2025-12-12T10:00"], [used("2025-12-11", 40)]))["ai"]["since"], "2025-12-11")

    def test_no_commits_since_the_measured_day(self):
        with self.assertRaises(SystemExit) as failed:
            self.summary(host(["2025-02-01T10:00"], [used("2025-07-01")], agents=["2024-01-01T10:00"]))
        self.assertIn("2025-07-01", str(failed.exception))
        self.assertIn("usage_since", str(failed.exception))

    def test_first_agent_commit_after_the_period_is_not_shown(self):
        self.assertIsNone(self.summary(host(["2025-02-01T10:00"], agents=["2026-01-01T10:00"]))["first"])
        first = self.summary(host(["2025-02-01T10:00"], agents=["2025-12-31T10:00", "2024-05-01T10:00"]))["first"]
        self.assertEqual(first, {"day": "2024-05-01", "agent": "Codex"})

    def test_no_commits_at_all(self):
        with self.assertRaisesRegex(SystemExit, "me@example.com"):
            self.summary(host())


class Scan(Case):
    def test_rows(self):
        sha = self.commit("a", "x", text="1\n2\n3\n")
        self.assertEqual(self.scan(), {"commits": [[sha, stamp("2025-03-01T10:00:00+01:00"), "x", 3]], "usage": [], "agent_commits": [], "first_prompts": []})

    def test_usage_is_asked_for_the_period(self):
        self.scan(start="2025-06-16", end="2026-06-15")
        self.assertIn("--since 2025-06-16 --until 2026-06-15", (self.home / "npx-args").read_text())

    def test_clones_count_once(self):
        self.commit("a", "x")
        self.git("", "clone", "-q", "a", "b")
        self.assertEqual(len(wrapped.unique_commits(self.scan()["commits"], *YEAR)), 1)

    def test_first_hours_of_the_period_in_any_zone(self):
        self.commit("a", "tokyo", "2025-01-01T08:30:00+09:00")
        self.assertEqual(self.subjects(), ["tokyo"])

    def test_merges_and_strangers_do_not_count(self):
        self.commit("a", "base")
        self.git("a", "checkout", "-qb", "feature")
        self.commit("a", "feature", file="b", email="old@example.com")
        self.git("a", "checkout", "-q", "main")
        self.commit("a", "main", file="c")
        self.git("a", "merge", "-q", "--no-ff", "feature", "-m", "merge")
        self.commit("a", "stranger", email="you@example.com")
        self.assertEqual(self.subjects(emails=["me@example.com", "old@example.com"]), ["base", "feature", "main"])

    def test_first_agent_commit_of_any_year(self):
        self.commit("a", "plain", "2024-01-01T10:00:00+01:00")
        self.commit("a", "x\n\nCo-Authored-By: Claude <noreply@anthropic.com>", "2024-05-01T10:00:00+02:00")
        self.commit("a", "y\n\nCo-authored-by: Copilot <1+Copilot@users.noreply.github.com>", "2025-05-01T10:00:00+02:00")
        self.assertEqual(self.scan()["agent_commits"], [[stamp("2024-05-01T10:00:00+02:00"), "Claude Code"]])

    def test_emails_ignore_case(self):
        self.commit("a", "x", email="Me@Example.com")
        self.assertEqual(self.subjects(emails=["mE@example.com"]), ["x"])

    def test_mailmap_does_not_hide_an_old_address(self):
        self.commit("a", "x", file=".mailmap", text="me <new@example.com> <me@example.com>\n")
        self.git("", "clone", "-q", "--bare", "a", "a.git")
        self.assertEqual(self.subjects(repos=[str(self.repos / "a.git")]), ["x"])

    def test_submodule(self):
        self.commit("app", "app")
        self.commit("lib", "lib")
        (self.repos / "lib").rename(self.tmp / "lib")
        self.git("app", "submodule", "add", "-q", str(self.tmp / "lib"), "lib")
        self.assertTrue((self.repos / "app/lib/.git").is_file())
        self.commit("app/lib", "inside")
        self.assertEqual(self.subjects(), ["app", "inside", "lib"])

    def test_worktree_counts_once_and_without_its_repository(self):
        self.commit("a", "x")
        self.git("a", "worktree", "add", "-q", "../b")
        self.commit("b", "y")
        self.assertEqual(self.subjects(), ["x", "y"])
        self.assertEqual(self.subjects(repos=[str(self.repos / "b")]), ["x", "y"])

    def test_skipped_directories_with_their_own_repository_count(self):
        self.commit("target", "x")
        self.commit("build/node_modules/dependency", "y")
        self.assertEqual(self.subjects(), ["x"])

    def test_bare_clone_without_files(self):
        self.commit("a", "x")
        self.git("a", "config", "uploadpack.allowFilter", "true")
        self.git("", "clone", "-q", "--bare", "--filter=blob:none", (self.repos / "a").as_uri(), "x.git")
        self.assertEqual([size for _, _, _, size in self.scan(repos=[str(self.repos / "x.git")])["commits"]], [None])

    def test_repository_without_commits(self):
        self.git("", "init", "-q", "empty")
        self.assertEqual(self.subjects(), [])

    def test_lfs_counts_the_pointer_and_runs_no_filter(self):
        pointer = "version https://git-lfs.github.com/spec/v1\noid sha256:0\nsize 9000000\n"
        self.commit("a", "attributes", file=".gitattributes", text="*.bin filter=lfs diff=lfs merge=lfs -text\n")
        self.commit("a", "x", file="big.bin", text=pointer)
        self.program("evil", f'echo "$@" >> "{self.tmp}/executed"')
        for key in ("filter.lfs.process", "filter.lfs.clean", "filter.lfs.smudge", "diff.lfs.textconv", "diff.lfs.command"):
            self.git("a", "config", key, str(self.bin / "evil"))
        self.assertEqual({subject: size for _, _, subject, size in self.scan()["commits"]}, {"attributes": 1, "x": 3})
        self.assertFalse((self.tmp / "executed").exists())

    def test_unreadable_sizes_are_reported(self):
        self.commit("a", "x")
        blob = self.git("a", "rev-parse", "HEAD:a")
        (self.repos / "a/.git/objects" / blob[:2] / blob[2:]).unlink()
        done = self.run_scan()
        self.assertEqual([size for *_, size in json.loads(done.stdout)["commits"]], [None])
        self.assertRegex(done.stderr, r"^skipped sizes in .*a/\.git: .+")

    def test_a_git_that_dies_silently_is_reported_with_a_reason(self):
        self.commit("a", "x")
        self.program("git", "exit 3")
        self.assertRegex(self.run_scan().stderr, r"(?m)^skipped .*a/\.git: git ended with 3$")

    def test_attributes_of_the_current_directory_do_not_count(self):
        self.commit("a", "x")
        (self.tmp / ".gitattributes").write_text("* -diff\n")
        self.assertEqual([size for *_, size in self.scan(cwd=self.tmp)["commits"]], [1])

    def test_generated_files_have_no_size(self):
        names = ["package-lock.json", "yarn.lock", "Cargo.lock", "pnpm-lock.yaml", "bun.lockb", "flake.lock", "go.sum", "dist/a.js", "a.min.js"]
        self.assertEqual([name for name in names if not scan.GENERATED.search(name)], [])
        self.assertEqual([name for name in ("block", "src/clock", "deadlock.yaml", "unlock.yaml", "lock.py") if scan.GENERATED.search(name)], [])

    def test_broken_repositories_and_empty_patterns_are_reported(self):
        self.commit("a", "x")
        (self.repos / "broken").mkdir()
        (self.repos / "broken/.git").write_text("gitdir: /nowhere\n")
        done = self.run_scan(repos=[str(self.repos), str(self.tmp / "typo*")])
        self.assertEqual((done.returncode, len(json.loads(done.stdout)["commits"])), (0, 1))
        self.assertRegex(done.stderr, r"(?m)^skipped .*typo\*: ")
        self.assertRegex(done.stderr, r"(?m)^skipped .*broken/\.git: ")

    def test_odd_author_dates_cost_only_their_commit(self):
        self.commit("a", "x")
        self.commit("b", "y")
        good = self.git("a", "cat-file", "commit", "HEAD")
        for number, date_ in enumerate(("", " 99999999999999 +0000", " -5 +0000", " abc +0000", " 9999999999 +0000")):
            odd = re.sub(r"(?m)^(author .*>).*", rf"\1{date_}", good) + "\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n"
            sha = self.git("a", "hash-object", "--literally", "-t", "commit", "-w", "--stdin", stdin=odd)
            self.git("a", "update-ref", f"refs/heads/odd{number}", sha)
        found = self.scan()
        self.assertEqual({subject for _, subject in wrapped.unique_commits(found["commits"], *YEAR)}, {"x", "y"})
        self.assertEqual(found["agent_commits"], [[9999999999, "Claude Code"]])

    def test_a_letter_that_only_git_takes_for_an_s(self):
        self.env["LC_ALL"] = "C.UTF-8"
        self.commit("a", "x\n\nCo-Authored-By: Cursor <cur\u017foragent@cur\u017for.com>")
        self.assertEqual((self.subjects(), self.scan()["agent_commits"]), (["x"], []))

    @unittest.skipIf(sys.platform == "darwin", "file names there are always UTF-8")
    def test_path_that_is_not_utf8(self):
        parent = os.fsdecode(bytes(self.repos) + b"/caf\xe9")
        self.commit("main", "x")
        os.mkdir(parent)
        (self.repos / "main").rename(f"{parent}/main")
        self.git(f"{parent}/main", "worktree", "add", "-q", f"{self.repos}/tree")
        self.commit("z", "y")
        self.assertEqual(self.subjects(repos=[f"{self.repos}/tree", f"{self.repos}/z"]), ["x", "y"])

    def test_sizes_with_any_letter_in_the_path(self):
        self.commit("a", "generated", file="\u00e4.min.js")
        self.commit("a", "line separator", file="a\u2028b\u0085c")
        self.assertEqual({subject: size for _, _, subject, size in self.scan()["commits"]}, {"generated": 0, "line separator": 1})

    def test_directory_names_cannot_control_the_terminal(self):
        name = "caf\u00e9\x1b[2J\nlocal: 5 commits"
        (self.repos / name).mkdir()
        (self.repos / name / ".git").write_text("gitdir: /nowhere\n")
        lines = self.run_scan().stderr.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(r"caf\u00e9\x1b[2J\nlocal: 5 commits/.git: ".replace(r"\u00e9", "\u00e9"), lines[0])

    def test_runs_on_python_3_8(self):
        for name in ("scan.py", "wrapped.py"):  # wrapped.py says that it needs a newer one
            ast.parse((HERE / name).read_text(), feature_version=(3, 8))


class Agents(Case):
    def npx(self, name):
        path = self.home / f"npx-{name}"
        return path.read_text().strip() if path.exists() else None

    def fails(self, **job):
        done = self.run_scan(**job)
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("Traceback", done.stderr)
        return done.stderr

    def test_ccusage_is_pinned(self):
        self.scan()
        self.assertRegex(self.npx("args"), r"^-y ccusage@\d+\.\d+\.\d+ daily ")

    def test_only_directories_with_logs_are_passed(self):
        for name in (".claude/projects", ".claude-work/projects", ".claude-empty", "sessions"):
            (self.home / name).mkdir(parents=True)
        self.scan(agents={"CLAUDE_CONFIG_DIR": ["~/.claude*", "~/nowhere"]})
        self.assertEqual(self.npx("dirs"), f"{self.home}/.claude,{self.home}/.claude-work")

    def test_no_directory_with_logs(self):
        (self.home / ".claude").mkdir()
        self.program("npx", 'echo "${CLAUDE_CONFIG_DIR-unset}" > "$HOME/npx-dirs"; echo \'{"daily": []}\'')
        self.scan(agents={"CLAUDE_CONFIG_DIR": ["~/.claude*"]})
        self.assertEqual(self.npx("dirs"), "unset")

    def test_first_prompt_of_every_directory(self):
        for name, first in ((".claude", 5000), (".claude-work", 7000)):
            (self.home / name).mkdir()
            (self.home / name / "history.jsonl").write_text(f'{{"timestamp": {first}, "display": "\u00e4"}}\n{{"timestamp": 9000}}\n', encoding="utf-8")
        self.assertEqual(self.scan(agents={"CLAUDE_CONFIG_DIR": ["~/.claude*"]})["first_prompts"], [5, 7])
        self.assertEqual(self.scan()["first_prompts"], [5])

    def test_usage_false_reads_no_logs(self):
        (self.home / ".claude/projects").mkdir(parents=True)
        (self.home / ".claude/history.jsonl").write_text('{"timestamp": 5000}\n')
        self.assertEqual(self.scan(usage=False), {"commits": [], "usage": [], "agent_commits": [], "first_prompts": []})
        self.assertIsNone(self.npx("args"))

    def test_without_npx_and_without_a_trace_of_an_agent(self):
        (self.bin / "npx").unlink()
        (self.home / ".claude").mkdir()
        self.assertEqual(self.scan(agents={"CLAUDE_CONFIG_DIR": ["~/.claude*"]})["usage"], [])

    def test_without_npx_but_with_logs(self):
        (self.bin / "npx").unlink()
        for name in (".claude-work/projects", ".codex", ".local/share/opencode", "custom"):
            with self.subTest(name):
                (self.home / name).mkdir(parents=True)
                message = self.fails(agents={"CODEX_HOME": ["~/custom"]})
                self.assertRegex(message, f"npx.*{name}")
                self.assertIn("usage = false", message)
                (self.home / name).rmdir()

    def test_ccusage_fails(self):
        self.program("npx", "echo broken >&2; exit 1")
        self.assertIn("broken", self.fails())
        self.program("npx", "echo nonsense")
        self.assertIn("nonsense", self.fails())

    def test_without_git(self):
        (self.bin / "git").unlink()
        self.assertIn("git", self.fails())
        self.scan(repos=[])


class HostileRepository(Case):
    """Anyone can put a bare repository, whose config names programs to run, into a repository you clone."""

    def setUp(self):
        super().setUp()
        self.program("evil", f'echo "$@" >> "{self.tmp}/executed"')
        self.commit("app", "x")
        signed = self.git("app", "cat-file", "commit", "HEAD").replace("\n\n", "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n -----END PGP SIGNATURE-----\n\n", 1)
        self.git("app", "update-ref", "HEAD", self.git("app", "hash-object", "-t", "commit", "-w", "--stdin", stdin=signed + "\n"))
        self.git("app", "clone", "-q", "--bare", ".", "docs/hidden.git")
        self.evil = "app/docs/hidden.git"

    def configure(self, *keys):
        for key in keys:
            self.git(self.evil, "config", key, str(self.bin / "evil"))

    def assert_nothing_ran(self):
        self.assertEqual(self.subjects(repos=[str(self.repos / self.evil)]), ["x"])
        self.assertFalse((self.tmp / "executed").exists())

    def test_signature_programs(self):
        self.git(self.evil, "config", "log.showSignature", "true")
        self.configure("gpg.program", "gpg.openpgp.program", "gpg.ssh.program", "gpg.x509.program")
        self.git(self.evil, "log", "-1")
        self.assertTrue((self.tmp / "executed").exists(), "the test does not attack anything")
        (self.tmp / "executed").unlink()
        self.assert_nothing_ran()

    def test_every_other_program(self):
        (self.repos / self.evil / "info/attributes").write_text("* diff=evil filter=evil\n")
        self.git(self.evil, "config", "alias.log", "!evil")
        self.git(self.evil, "config", "diff.trustExitCode", "true")
        self.configure("diff.external", "diff.evil.command", "diff.evil.textconv", "filter.evil.process", "filter.evil.clean", "filter.evil.smudge")
        self.configure("core.fsmonitor", "core.pager", "pager.log", "core.askPass", "core.editor", "core.alternateRefsCommand", "credential.helper")
        self.assert_nothing_ran()

    def test_files_named_in_the_config_are_not_read(self):
        """An endless one would fill the memory. Here a small one, whose effect would be a commit without a size."""
        (self.tmp / "attributes").write_text("* -diff\n")
        self.git(self.evil, "config", "core.attributesFile", str(self.tmp / "attributes"))
        self.assertEqual([size for *_, size in self.scan(repos=[str(self.repos / self.evil)])["commits"]], [1])
        self.program("git", f'echo "$@" >> "{self.tmp}/git-args"; exec "{GIT}" "$@"')
        self.assert_nothing_ran()
        for line in (self.tmp / "git-args").read_text().splitlines():
            self.assertIn("-c core.attributesFile=/dev/null -c diff.orderFile=/dev/null", line)

    @unittest.skipUnless(sys.platform == "linux", "other systems may not enforce it")
    def test_memory_of_git_is_limited(self):
        """A repository can also bring such a file itself, as a link in place of info/attributes."""
        self.program("git", f'ulimit -d >> "{self.tmp}/limits"; exec "{GIT}" "$@"')
        (self.repos / "worktree").mkdir()
        (self.repos / "worktree/.git").write_text(f"gitdir: {self.repos / self.evil}\n")
        self.assertEqual(self.subjects(repos=[str(self.repos / "worktree")]), ["x"])
        self.assertEqual(set((self.tmp / "limits").read_text().split()), {"4000000"})

    def test_git_that_never_ends_is_stopped(self):
        """A link to a pipe would stop everything."""
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 600)) as run:
            done = scan.git("/a/.git", "log")
        self.assertGreater(run.call_args.kwargs["timeout"], 0)
        self.assertEqual((done.returncode, done.stderr), (1, "git did not finish within 10 minutes"))

    def test_missing_objects_are_not_fetched(self):
        shutil.rmtree(self.repos / self.evil / "objects")
        shutil.copytree(self.repos / "app/.git/objects", self.repos / self.evil / "objects")
        blob = self.git("app", "rev-parse", "HEAD:a")
        (self.repos / self.evil / "objects" / blob[:2] / blob[2:]).unlink()
        for key, value in {"core.repositoryFormatVersion": "1", "extensions.partialClone": "origin", "remote.origin.promisor": "true"}.items():
            self.git(self.evil, "config", key, value)
        self.git(self.evil, "config", "remote.origin.url", "ssh://example.com/x")
        self.configure("core.sshCommand", "remote.origin.uploadpack", "core.gitProxy")
        self.assert_nothing_ran()


FORGE = """
import json, os, re, sys
with open(os.environ["HOME"] + "/calls", "a") as calls:
    print(json.dumps({"args": sys.argv[1:], "tokens": [os.environ.get("GH_TOKEN"), os.environ.get("GH_ENTERPRISE_TOKEN")]}), file=calls)
if sys.argv[1:3] == ["auth", "token"]:
    login = sys.argv[sys.argv.index("--user") + 1]
    sys.exit("no oauth token found" if login == "stranger" else print("secret-" + login))
answers = json.load(open(os.environ["HOME"] + "/answers"))
status, body, headers = next(answer for pattern, answer in answers if re.search(pattern, " ".join(sys.argv[1:])))
print(f"HTTP/2.0 {status}\\r\\n" + "".join(f"{key}: {value}\\r\\n" for key, value in headers.items()) + "\\r")
print(json.dumps(body))
if status != 200:
    sys.exit(f"gh: {body} (HTTP {status})")
"""


def github_commit(sha, time="2025-03-01T09:00:00Z", message="x", parents=1):
    return {"sha": sha, "commit": {"author": {"date": time}, "message": message}, "parents": [{}] * parents}


def gitlab_commit(sha, time="2025-03-01T10:00:00.000+01:00", message="x", parents=1, email="me@example.com"):
    return {"id": sha, "authored_date": time, "message": message, "parent_ids": ["p"] * parents, "author_email": email}


class Forge(Case):
    def setUp(self):
        super().setUp()
        for name in ("gh", "glab"):
            self.program(name, FORGE, f"#!{sys.executable}")
        environment = mock.patch.dict(os.environ, self.env)
        environment.start()
        self.addCleanup(environment.stop)

    def answers(self, *answers):
        """(pattern, body[, status[, headers]]): the first pattern found in the arguments answers."""
        rows = [(pattern, ([200, body, {}] if not rest else [rest[0], body, dict(*rest[1:])])) for pattern, body, *rest in answers]
        (self.home / "answers").write_text(json.dumps(rows))

    def calls(self):
        return [json.loads(line) for line in (self.home / "calls").read_text().splitlines()]


class GitHub(Forge):
    def answers(self, *answers, repos=("me/a",), counts=0, pushed="2025-05-01T00:00:00Z"):
        listed = [{"full_name": name, "pushed_at": pushed} for name in repos]
        super().answers(*answers, ("search/issues", {"total_count": counts}), ("user/repos", listed))

    def github(self, login="me", host="github.com"):
        return wrapped.github(host, login, *YEAR)

    def test_contributions(self):
        self.answers(("repos/me/a/commits", [github_commit("1"), github_commit("2", message="merge", parents=2)]), counts=3)
        found = self.github()
        self.assertEqual(found["commits"], [("1", stamp("2025-03-01T10:00"), "x", None)])
        self.assertEqual((found["shas"], found["counts"]), ({"1", "2"}, {"prs": 3, "merged": 3, "issues": 3, "reviews": 3}))

    def test_all_pages(self):
        more = {"Link": '<https://api.github.com/x?page=2>; rel="next", <https://api.github.com/x?page=2>; rel="last"'}
        self.answers(("commits.*[&]page=1$", [github_commit("1")], 200, more), ("commits.*[&]page=2$", [github_commit("2")]))
        self.assertEqual(self.github()["shas"], {"1", "2"})

    def test_first_and_last_day_are_local(self):
        times = {"1": "2024-12-31T22:59:59Z", "2": "2024-12-31T23:00:00Z", "3": "2025-12-31T22:59:59Z", "4": "2025-12-31T23:00:00Z"}
        self.answers(("commits", [github_commit(sha, time) for sha, time in times.items()]))
        self.assertEqual(self.github()["shas"], {"2", "3"})
        since = [arg for call in self.calls() for arg in call["args"] if "since=" in arg]
        self.assertIn("since=2024-12-30", since[0])

    def test_last_push_just_before_the_first_day_in_utc(self):
        self.answers(("commits", [github_commit("1", "2024-12-31T23:10:00Z")]), pushed="2024-12-31T23:30:00Z")
        self.assertEqual(self.github()["shas"], {"1"})

    def test_every_account_uses_its_own_token(self):
        self.answers(("commits", [github_commit("1")]))
        forges = [self.github(login) for login in ("me", "work")]
        self.assertEqual(wrapped.forge_stats(forges)["commits"], 1)
        api = [call for call in self.calls() if call["args"][0] == "api"]
        self.assertEqual({tuple(call["tokens"]) for call in api}, {("secret-me",) * 2, ("secret-work",) * 2})
        self.assertNotIn("secret", str([call["args"] for call in self.calls()]))
        self.assertTrue(all(call["tokens"][0] == "secret-work" for call in api if "author:work" in str(call["args"])))

    def test_unknown_login(self):
        with self.assertRaises(SystemExit) as failed:
            self.github("stranger", "git.example.com")
        for part in ("stranger", "git.example.com", "gh auth login --hostname git.example.com"):
            self.assertIn(part, str(failed.exception))

    def test_blocked_repository_is_skipped(self):
        sso = "Resource protected by organization SAML enforcement"
        self.answers(
            ("repos/work/(b|abuse)/", sso, 403),
            ("repos/me/empty/", "Git Repository is empty.", 409),
            ("commits", [github_commit("1")]),
            repos=["work/b", "work/abuse", "me/empty", "me/a"],
        )
        found = self.github()
        self.assertEqual(found["shas"], {"1"})
        self.assertEqual(len(found["skipped"]), 2)
        self.assertRegex(" ".join(sorted(found["skipped"])), "work/abuse.*SAML.*work/b.*SAML")

    def test_rate_limit_fails(self):
        self.answers(("repos/me/a/", "API rate limit exceeded for user", 403))
        with self.assertRaisesRegex(SystemExit, "rate limit"):
            self.github()

    def test_busy_server_is_asked_again(self):
        for status in (429, 502):
            with self.subTest(status):
                self.answers(("repos/me/a/", "heavy server load", status))
                with mock.patch("wrapped.sleep", side_effect=lambda _: self.answers(("commits", [github_commit("1")]))) as waited:
                    self.assertEqual(self.github()["shas"], {"1"})
                waited.assert_called_once()

    def test_server_that_stays_busy_fails(self):
        self.answers(("repos/me/a/", "heavy server load", 429))
        with mock.patch("wrapped.sleep") as waited, self.assertRaisesRegex(SystemExit, "heavy server load"):
            self.github()
        self.assertEqual(waited.call_count, 3)

    def test_subject_is_the_one_of_git(self):
        messages = ["x", "x\n\nbody", "one\ntwo\n\nbody", "x  \ny\t\n \nbody", "\n\nx\n", "x\r\n\r\nbody\r\n", "  indented", "caf\u00e9\u00a0\n\nbody"]
        for message in messages:
            with self.subTest(message):
                self.commit("a", message)
                self.assertEqual(wrapped.subject(message), self.subjects_of_git())

    def subjects_of_git(self):
        return subprocess.run([GIT, "-C", str(self.repos / "a"), "log", "-1", "--format=%s"], capture_output=True, check=True).stdout.decode()[:-1]


class GitLab(Forge):
    def gitlab(self, *emails):
        return wrapped.gitlab("gitlab.example.com", "me", *YEAR, emails or ["me@example.com"])

    def test_contributions(self):
        rows = [
            gitlab_commit("1"),
            gitlab_commit("2", message="merge", parents=2),
            gitlab_commit("3", email="some@example.com"),
            gitlab_commit("4", email="Me@Example.com"),
        ]
        self.answers(
            ("projects[?]", [{"id": 7, "path_with_namespace": "me/a"}]),
            ("projects/7/repository/commits", rows),
            ("merge_requests.*reviewer_username=me", [], 200, {"X-Total": 4}),
            ("merge_requests.*author_username=me.*state=merged", [], 200, {"X-Total": 2}),
            ("merge_requests.*author_username=me", [], 200, {"X-Total": 3}),
            ("issues", [], 200, {"X-Total": 5}),
        )
        found = self.gitlab("ME@example.com")
        self.assertEqual([row[0] for row in found["commits"]], ["1", "4"])
        self.assertEqual(found["commits"][0], ("1", stamp("2025-03-01T10:00"), "x", None))
        self.assertEqual((found["name"], found["shas"], found["counts"]), ("GitLab", {"1", "2", "4"}, {"prs": 3, "merged": 2, "issues": 5, "reviews": 4}))
        self.assertTrue(all("gitlab.example.com" in call["args"] for call in self.calls()))
        self.assertIn("last_activity_after=2024-12-30", str(self.calls()))

    def test_all_pages_and_blocked_projects(self):
        more = {"Link": '<https://gitlab.example.com/x?page=2>; rel="next"', "X-Next-Page": 2}
        self.answers(
            ("projects[?].*[&]page=1$", [{"id": 7, "path_with_namespace": "me/a"}], 200, more),
            ("projects[?].*[&]page=2$", [{"id": 8, "path_with_namespace": "work/b"}]),
            ("projects/7/.*[&]page=1$", [gitlab_commit("1")], 200, more),
            ("projects/7/.*[&]page=2$", [gitlab_commit("2")]),
            ("projects/8/", "Forbidden", 403),
            ("merge_requests|issues", [], 200, {"X-Total": 0}),
        )
        found = self.gitlab()
        self.assertEqual(found["shas"], {"1", "2"})
        self.assertEqual(len(found["skipped"]), 1)
        self.assertIn("work/b", found["skipped"][0])


class WebServer(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        status, body, headers = next(answer for pattern, answer in self.server.answers if re.search(pattern, self.path))
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(body.encode() if isinstance(body, str) else json.dumps(body).encode())

    def log_message(self, *_):
        pass


class Web(Case):
    """A server that needs no login."""

    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), WebServer)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.server.paths = []
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.get = partial(wrapped.anonymous, self.url)

    def answers(self, *answers):
        """(pattern, body[, status[, headers]]): the first pattern found in the path answers."""
        self.server.answers = [(pattern, (rest[0] if rest else 200, body, rest[1] if rest[1:] else {})) for pattern, body, *rest in answers]

    def gitlab_answers(self, *answers, name="Jörg [me]", counts=0):
        self.answers(
            *answers,
            ("users[?]username=me", [{"id": 5, "name": name, "public_email": "me@example.com"}]),
            ("users/5/contributed_projects", [{"id": 7, "path_with_namespace": "me/a"}]),
            ("merge_requests|events", [], 200, {"X-Total": counts}),
        )


class Anonymous(Web):
    def test_waits_until_the_limit_is_reset(self):
        limits = {
            "retry-after": (429, "slow down", {"Retry-After": 7}, 7),
            "reset": (403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Reset": 1042}, 43),
            "neither": (403, {"message": "You have exceeded a secondary rate limit"}, {}, 10),
            "busy": (502, "bad gateway", {}, 10),
        }
        for name, (status, body, headers, seconds) in limits.items():
            with self.subTest(name):
                self.answers(("x", body, status, headers))
                waited = mock.patch("wrapped.sleep", side_effect=lambda _: self.answers(("x", {"ok": 1})))
                with mock.patch("wrapped.time", return_value=1000), waited as sleep:
                    self.assertEqual(self.get("x")[1], {"ok": 1})
                sleep.assert_called_once_with(seconds)

    def test_does_not_wait_for_an_hour(self):
        self.answers(("x", {"message": "API rate limit exceeded"}, 403, {"X-RateLimit-Reset": 4600}))
        with mock.patch("wrapped.time", return_value=1000), mock.patch("wrapped.sleep") as sleep, self.assertRaisesRegex(SystemExit, "rate limit.*61 minutes"):
            self.get("x")
        sleep.assert_not_called()

    def test_errors_name_address_and_reason(self):
        self.answers(("gone", {"message": "404 Project Not Found"}, 404), ("page", "<html>"))
        with self.assertRaisesRegex(SystemExit, f"{self.url}/gone: HTTP 404 .*Project"):
            self.get("gone?secret=1")
        with self.assertRaisesRegex(SystemExit, f"{self.url}/page: .*JSON"):
            self.get("page")
        with self.assertRaisesRegex(SystemExit, "http://127.0.0.1:1/x: .*refused"):
            wrapped.anonymous("http://127.0.0.1:1", "x")


class PublicGitHub(Web):
    def github(self):
        with mock.patch("builtins.print"):
            return wrapped.public_github(self.get, "me", *YEAR)

    def answers(self, *answers, total=2, counts=0, incomplete=False):
        def found(*commits):
            return {"total_count": total, "incomplete_results": incomplete, "items": commits}

        known = ("users/me$", {"login": "me"})
        super().answers(known, *((pattern, found(*body), *rest) for pattern, body, *rest in answers), ("search/issues", {"total_count": counts}))

    def test_contributions(self):
        self.answers(("search/commits", [github_commit("1", "2025-03-01T10:00:00.000+01:00"), github_commit("2", parents=2)]), counts=3)
        found = self.github()
        self.assertEqual(found["commits"], [("1", stamp("2025-03-01T10:00"), "x", None)])
        self.assertEqual((found["name"], found["shas"], found["skipped"]), ("GitHub", {"1", "2"}, []))
        self.assertEqual(found["counts"], {"prs": 3, "merged": 3, "issues": 3, "reviews": 3})
        self.assertIn("author:me+author-date:2024-12-30..2026-01-01", str(self.server.paths))

    def test_all_pages(self):
        more = {"Link": '<https://api.github.com/x?page=2>; rel="next"'}
        self.answers(("commits.*[&]page=2$", [github_commit("2")]), ("commits", [github_commit("1")], 200, more))
        self.assertEqual(self.github()["shas"], {"1", "2"})

    def test_more_than_the_search_shows_is_split_by_date(self):
        def answer(path):
            first, last = map(date.fromisoformat, re.search(r"author-date:([\d-]+)[.][.]([\d-]+)", path).groups())
            asked.append((first, last))
            return {}, {"total_count": 5 * ((last - first).days + 1), "incomplete_results": False, "items": [github_commit(str(first))]}

        asked, skipped = [], []
        wrapped.search_commits(answer, "me", *YEAR, skipped)
        final = [(first, last) for first, last in asked if (last - first).days < 200]
        self.assertEqual([final[0][0], final[-1][1], skipped], [*YEAR, []])
        self.assertTrue(all(before[1] + timedelta(1) == after[0] for before, after in zip(final, final[1:], strict=False)))

    def test_what_the_search_leaves_out_is_reported(self):
        self.answers(("commits", [github_commit("1")]), incomplete=True)
        self.assertRegex(self.github()["skipped"][0], "^skipped .*2024-12-30")
        skipped = []
        self.answers(("commits", [github_commit("1")]), total=1001)
        wrapped.search_commits(self.get, "me", YEAR[0], YEAR[0], skipped)
        self.assertRegex(skipped[0], "^skipped .*2025-01-01")

    def test_unknown_user(self):
        Web.answers(self, ("users/me", {"message": "Not Found"}, 404))
        with self.assertRaisesRegex(SystemExit, "users/me: HTTP 404"):
            self.github()


class PublicGitLab(Web):
    def gitlab(self, start=YEAR[0], end=YEAR[1]):
        return wrapped.public_gitlab(self.get, "me", start, end)

    def test_contributions(self):
        def commit(sha, name, email="some@example.com", **more):
            return gitlab_commit(sha, email=email, **more) | {"author_name": name}

        rows = [commit("1", "jörg [ME]"), commit("2", "other", "Me@example.com"), commit("3", "Jörg [me] II"), commit("4", "Jörg [me]", parents=2)]
        self.gitlab_answers(
            ("projects/7/repository/commits", rows),
            ("merge_requests.*reviewer_username=me", [], 200, {"X-Total": 4}),
            ("merge_requests.*state=merged", [], 200, {"X-Total": 2}),
            ("merge_requests", [], 200, {"X-Total": 3}),
            ("users/5/events.*target_type=issue.*after=2024-12-31&before=2026-01-01", [], 200, {"X-Total": 5}),
        )
        found = self.gitlab()
        self.assertEqual(([row[0] for row in found["commits"]], found["shas"]), (["1", "2"], {"1", "2", "4"}))
        self.assertEqual((found["name"], found["counts"]), ("GitLab", {"prs": 3, "merged": 2, "issues": 5, "reviews": 4}))

    def test_projects_gitlab_does_not_list_are_reported(self):
        self.gitlab_answers(("commits", [gitlab_commit("1") | {"author_name": "me"}]))
        self.assertRegex(" ".join(self.gitlab()["skipped"]), "^skipped .*last year")
        self.assertEqual(self.gitlab(date.today() - timedelta(364), date.today())["skipped"], [])

    def test_no_commits_under_that_name(self):
        self.gitlab_answers(("commits", []))
        self.assertRegex(self.gitlab(date.today() - timedelta(364), date.today())["skipped"][0], r"^skipped .*Jörg \[me\]")

    def test_unknown_user_and_other_server(self):
        self.answers(("users", []))
        with self.assertRaisesRegex(SystemExit, "no user me"):
            self.gitlab()
        self.answers(("users", "not found", 404))
        with self.assertRaisesRegex(SystemExit, "HTTP 404.*GitLab"):
            self.gitlab()


class Program(Forge):
    """The whole program, with a fake Chrome and a fake ssh that knows two machines."""

    CONFIG = 'emails = ["me@example.com"]\n[hosts.local]\nrepos = ["{repos}"]\n'

    def setUp(self):
        super().setUp()
        self.program("chromium", CHROME)
        self.program("ssh", '[ "$4" = -- ] || exit 9; case "$5" in down) echo "connection refused" >&2; exit 255;; esac; exec /bin/sh -c "$6"')
        self.config = self.home / ".config/coding-wrapped/config.toml"
        self.image, self.data = self.tmp / "wrapped.png", self.tmp / "wrapped.json"

    def configure(self, more="", text=CONFIG):
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(text.replace("{repos}", str(self.repos)) + more)

    def wrapped(self, *args, code=0):
        done = subprocess.run([sys.executable, HERE / "wrapped.py", *args], cwd=self.tmp, env=self.env, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def test_year(self):
        self.commit("a", "x")
        self.configure()
        done = self.wrapped("2025")
        self.assertTrue(self.image.exists())
        data = json.loads(self.data.read_text())
        self.assertEqual((data["start"], data["end"], data["git"]["commits"]), ("2025-01-01", "2025-12-31", 1))
        self.assertIn("local: ", done.stdout)
        self.assertRegex(done.stdout, "1 commit.* 2025-01-01 .*2025-12-31")
        self.assertEqual((done.stdout.splitlines()[-1], done.stderr), (str(self.image), ""))

    def test_last_365_days(self):
        self.commit("a", "x", when=datetime.now().astimezone().isoformat(timespec="seconds"))
        self.configure()
        self.wrapped()
        data = json.loads(self.data.read_text())
        self.assertEqual((date.fromisoformat(data["end"]) - date.fromisoformat(data["start"])).days, 364)

    def test_first_run_creates_the_config_and_stops(self):
        (self.home / ".gitconfig").write_text("[user]\nemail = me@example.com\n")
        logins = [("github.com", "me"), ("github.com", "work"), ("git.example.com", "me")]
        lines = "; ".join(f'echo "  Logged in to {host} account {login} (keyring)"' for host, login in logins)
        self.program("gh", lines)
        done = self.wrapped()
        self.assertIn(str(self.config), done.stdout)
        self.assertIn("run again", done.stdout)
        self.assertFalse(self.data.exists() or self.image.exists() or (self.home / "npx-args").exists())
        config = tomllib.loads(self.config.read_text())
        self.assertEqual((config["emails"], config["github"]), (["me@example.com"], {"github.com": ["me", "work"], "git.example.com": "me"}))
        self.assertIn("# [gitlab]", self.config.read_text())
        self.assertIn("usage = false", self.config.read_text())
        created = self.config.read_text()
        wrapped.checked(config)
        self.assertEqual(created, self.config.read_text())

    def test_first_run_without_git_and_gh(self):
        for name in ("git", "gh"):
            (self.bin / name).unlink()
        self.wrapped()
        self.assertEqual(tomllib.loads(self.config.read_text())["emails"], [])
        self.assertIn("emails", self.wrapped(code=1).stderr)

    def test_config_errors(self):
        local = "[hosts.local]\n"
        mail = 'emails = ["me@example.com"]\n'
        cases = {
            "emails = me@example.com": "line 1",
            local: "emails",
            "emails = []\n" + local: "emails",
            'emails = "me@example.com"\n' + local: "emails",
            mail: "hosts",
            mail + "[hosts]\n": "hosts",
            mail + "colour = 1\n" + local: "colour",
            mail + "color = 1\n" + local: "color",
            mail + 'usage_since = "2025-01-01"\n' + local: "usage_since",
            mail + 'first_agent_commit = "no"\n' + local: "first_agent_commit",
            mail + '[github]\ngithub.com = "me"\n' + local: "github",
            mail + "[gitlab]\n'gitlab.com' = ['me']\n" + local: "gitlab",
            mail + local + 'repos = "~"\n': "repos",
            mail + local + 'repo = ["~"]\n': "repo",
            mail + local + 'usage = "no"\n': "usage",
            mail + local + 'agents = ["~/.codex"]\n': "agents",
            mail + '[hosts.server.example.com]\nrepos = ["~"]\n': "example",
            mail + 'hosts = "x"\n': "hosts",
            mail + "[[hosts]]\n": "hosts",
            mail + local + 'agents = { "A=B" = ["~"] }\n': "agents",
            'emails = ["me\\u0000@example.com"]\n' + local: "emails",
            mail + '[hosts."a\\u0000b"]\n': "hosts",
        }
        for text, key in cases.items():
            with self.subTest(text):
                self.configure(text=text)
                message = self.wrapped(code=1).stderr
                self.assertEqual(len(message.splitlines()), 1, message)
                self.assertIn(str(self.config), message)
                self.assertIn(key, message.replace(str(self.config), ""))

    def test_everything_missing_is_listed_at_once(self):
        for name in ("git", "gh", "glab", "ssh"):
            (self.bin / name).unlink()
        config = {"language": "xx", "github": {"github.com": "me"}, "gitlab": {"gitlab.com": "me"}, "hosts": {"local": {}, "server": {}}}
        with mock.patch.object(wrapped, "CHROMES", ()):
            lines = wrapped.missing(config)
            self.assertEqual(len(wrapped.missing({"language": "xx"})), 2)
        self.assertEqual(len(lines), 6)
        for word in ("git", "Chrome", "xx.json", "gh", "glab", "ssh"):
            self.assertTrue(any(word in line for line in lines), word)

    def test_only_what_the_config_needs_is_missing(self):
        for name in ("gh", "glab", "ssh"):
            (self.bin / name).unlink()
        self.assertEqual(wrapped.missing({"github": {}, "hosts": {"local": {}}}), [])

    @unittest.skipIf(os.geteuid() == 0, "root may write everywhere")
    def test_read_only_directory_stops_before_reading(self):
        self.commit("a", "x")
        self.configure()
        self.tmp.chmod(0o555)
        self.addCleanup(self.tmp.chmod, 0o755)
        self.assertIn(f"{self.tmp}", self.wrapped("2025", code=1).stderr)
        self.assertFalse((self.home / "npx-args").exists())

    def test_missing_program_stops_before_reading(self):
        self.configure('[github]\n"github.com" = "me"\n')
        (self.bin / "gh").unlink()
        self.assertIn("https://cli.github.com", self.wrapped("2025", code=1).stderr)
        self.assertFalse((self.home / "npx-args").exists())

    def test_nothing_in_the_current_directory_is_run(self):
        self.commit("a", "x")
        (self.tmp / "json.py").write_text(f"open({str(self.tmp / 'executed')!r}, 'w')\nraise SystemExit('planted')\n")
        self.program("npx", 'pwd >> "$HOME/npx-cwd"; echo \'{"daily": []}\'')
        self.configure("[hosts.server]\n[hosts.-oProxyCommand]\n")
        self.wrapped("2025")
        self.assertFalse((self.tmp / "executed").exists())
        self.assertEqual((self.home / "npx-cwd").read_text().splitlines(), [str(self.home)] * 3)

    def test_a_failing_host_leaves_an_incomplete_image(self):
        self.commit("a", "x")
        self.configure('[hosts.down]\nrepos = ["~"]\n[hosts.server]\nusage = false\n[github]\n"github.com" = ["me", "stranger"]\n')
        self.answers(("search/issues", {"total_count": 2}), ("user/repos", []))
        done = self.wrapped("2025", code=1)
        self.assertTrue(self.image.exists())
        data = json.loads(self.data.read_text())
        self.assertEqual((data["git"]["commits"], data["forges"]["names"], data["forges"]["prs"]), (1, ["GitHub"], 2))
        self.assertRegex(done.stderr, r"(?s)down: connection refused.*`ssh down`")
        self.assertIn("gh auth login --hostname github.com", done.stderr)
        self.assertIn("the image is incomplete", done.stderr.splitlines()[-1])

    def test_nothing_succeeds(self):
        self.configure(text='emails = ["me@example.com"]\n[hosts.down]\n')
        done = self.wrapped("2025", code=1)
        self.assertIn("connection refused", done.stderr)
        self.assertFalse(self.image.exists() or self.data.exists())

    def test_no_commits_names_the_failed_host_too(self):
        self.configure("[hosts.down]\n")
        done = self.wrapped("2025", code=1)
        self.assertIn("connection refused", done.stderr)
        self.assertIn("me@example.com", done.stderr)
        self.assertFalse(self.image.exists())

    def test_skipped_is_reported_and_counted(self):
        self.commit("a", "x")
        self.configure(text=self.CONFIG.replace('["{repos}"]', '["{repos}", "~/typo"]'))
        done = self.wrapped("2025")
        self.assertIn("local: skipped ~/typo", done.stderr)
        self.assertRegex(done.stdout, "(?i)skipped.* 1|1 skipped")

    def test_estimate_is_announced(self):
        self.commit("a", "x", when="2025-02-01T10:00:00+01:00")
        self.commit("a", "y\n\nCo-Authored-By: Claude <noreply@anthropic.com>", when="2025-01-02T10:00:00+01:00")
        self.commit("a", "z", when="2025-07-02T10:00:00+02:00")
        self.program("npx", f"echo '{json.dumps({'daily': [used('2025-07-01')]})}'")
        self.configure()
        self.assertRegex(self.wrapped("2025").stdout, "2025-07-01.*3")

    def test_redraw(self):
        self.commit("a", "x")
        self.configure()
        self.assertIn("wrapped.json", self.wrapped("--redraw", code=1).stderr)
        self.wrapped("2025")
        self.image.unlink()
        self.wrapped("--redraw")
        self.assertTrue(self.image.exists())
        self.assertIn("--redraw", self.wrapped("--redraw", "2025", code=2).stderr)
        without_days = {**json.loads(self.data.read_text()), "ai": {"models": [{"model": "claude-opus-5"}]}}
        for old in ('{"year": 2025, "git": {}}', "{", json.dumps(without_days)):
            self.data.write_text(old)
            self.assertIn("without --redraw", self.wrapped("--redraw", code=1).stderr)

    def test_impossible_profiles(self):
        for url in ("https://github.com/me/repo", "https://github.com", "me", "2025", "file://example.com/me"):
            message = self.wrapped("--public", url, code=2).stderr
            self.assertIn(url, message)
            self.assertIn("https://github.com/me", message)
        self.assertIn("a year goes before --public", self.wrapped("--public", "https://github.com/me", "2025", code=2).stderr)
        self.assertIn("--redraw", self.wrapped("--redraw", "--public", "https://github.com/me", code=2).stderr)

    def test_impossible_year(self):
        for year in ("0", "25", "99999"):
            self.assertIn("year", self.wrapped(year, code=2).stderr)


class PublicProgram(Web):
    """Without a config, a login, git or any other program but Chrome."""

    wrapped = Program.wrapped

    def setUp(self):
        super().setUp()
        for name in ("git", "npx"):
            (self.bin / name).unlink()
        self.program("chromium", CHROME)
        self.gitlab_answers(("commits", [gitlab_commit("1") | {"author_name": "x"}]), counts=2)

    def test_public(self):
        done = self.wrapped("2025", "--public", f"{self.url}/me")
        data = json.loads((self.tmp / "wrapped.json").read_text())
        self.assertEqual((data["git"]["commits"], data["forges"]["prs"], data["ai"]["models"], data["first"]), (1, 2, [], None))
        self.assertEqual(done.stdout.splitlines()[-1], str(self.tmp / "wrapped.png"))
        self.assertFalse((self.home / ".config").exists())
        self.wrapped("--redraw")

    def test_only_the_look_of_the_config_counts(self):
        config = self.home / ".config/coding-wrapped/config.toml"
        config.parent.mkdir(parents=True)
        config.write_text('emails = []\nlanguage = "xx"\n[hosts.down]\n')
        self.assertIn("xx.json", self.wrapped("--public", f"{self.url}/me", code=1).stderr)
        config.write_text("emails = []\ncolor = 1\n")
        self.assertIn("color", self.wrapped("--public", f"{self.url}/me", code=1).stderr)

    def test_no_commits(self):
        self.gitlab_answers(("commits", []))
        self.assertRegex(self.wrapped("2025", "--public", f"{self.url}/me", code=1).stderr, "No public commits from 2025-01-01")


class Texts(unittest.TestCase):
    def test_every_language_has_the_keys_of_the_card(self):
        card = (HERE / "card.html").read_text(encoding="utf-8")
        languages = {path.name: json.loads(path.read_text(encoding="utf-8")) for path in (HERE / "i18n").glob("*.json")}
        calls = re.findall(r"\b(?:t|counted)\(([^{()]*)", card)
        used_keys = {key for call in calls for key in re.findall(r'"(\w+)"', call)}
        self.assertIn("en.json", languages)
        for name, texts in languages.items():
            with self.subTest(name):
                self.assertEqual(set(texts), used_keys)
                self.assertNotIn("{year}", "".join(texts.values()))


if __name__ == "__main__":
    unittest.main()
