"""Needs only Python and git: every test brings its own home, repositories and fake `gh`, `glab`, `npx` and Chrome."""

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path

import scan
import wrapped

HERE = Path(__file__).resolve().parent
GIT = shutil.which("git") or sys.exit("git is needed to run the tests")
ZONE = "Europe/Berlin"
YEAR = date(2025, 1, 1), date(2025, 12, 31)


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

    def run_scan(self, **job):
        job = {"start": "2025-01-01", "end": "2025-12-31", "emails": ["me@example.com"], "repos": [str(self.repos)], "agents": {}, "usage": True} | job
        script = (HERE / "scan.py").read_text()
        return subprocess.run([sys.executable, "-", json.dumps(job)], input=script, env=self.env, capture_output=True, text=True, check=False)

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
        self.assertEqual((len(months), list(months)[0], list(months)[-1]), (13, "2025-06", "2026-06"))
        self.assertEqual((months["2025-06"], months["2025-07"], months["2026-06"]), (1, 0, 2))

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

    def test_usage_since_outside_the_period_is_ignored(self):
        for day in (date(2026, 6, 1), date(2024, 6, 1)):
            ai = self.summary(host(["2025-07-02T10:00"], [used("2025-07-01")]), usage_since=day)["ai"]
            self.assertEqual((ai["since"], len(ai["models"])), ("2025-07-01", 1))

    def test_latest_complete_day_of_all_hosts_counts(self):
        early = host(["2025-02-01T10:00", "2025-08-02T10:00"], [used("2025-02-01")])
        self.assertEqual(self.summary(early, host([], [used("2025-08-01")]))["ai"]["since"], "2025-08-01")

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

    def test_runs_on_python_3_8(self):
        ast.parse((HERE / "scan.py").read_text(), feature_version=(3, 8))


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


if __name__ == "__main__":
    unittest.main()
