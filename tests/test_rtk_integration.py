"""Integration tests: real pinned RTK rewrite on a harmless temp git fixture.

Uses the staged, checksum-verified RTK binary (see docs/EVIDENCE.md).
Creates a throwaway git repo as the fixture — never a user repo. Verifies the
adapter produces a real rewrite, that passthrough stays untouched, and that the
rewritten command is a meaningful, executable transform with sane exit semantics.
"""

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import STAGED_RTK, load_plugin_module


def _make_git_fixture(base: Path) -> Path:
    repo = base / "fixture"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.invalid"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hello world\n")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)
    return repo


class RtkIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not STAGED_RTK.is_file():
            raise unittest.SkipTest("staged RTK binary not present")
        cls.m = load_plugin_module()
        cls.m._reset_rtk_cache()
        # These tests exercise RTK's real rewrite, not backend detection (covered by
        # the unit and dispatch suites). Without a Hermes tree on the path the
        # backend is "unknown" and the adapter rightly skips, so pin it to local.
        cls._backend_patch = mock.patch.object(cls.m, "_active_backend", return_value="local")
        cls._backend_patch.start()
        cls._old_rtk_bin = os.environ.get("RTK_BIN")
        os.environ["RTK_BIN"] = str(STAGED_RTK)

    @classmethod
    def tearDownClass(cls):
        cls._backend_patch.stop()
        if cls._old_rtk_bin is None:
            os.environ.pop("RTK_BIN", None)
        else:
            os.environ["RTK_BIN"] = cls._old_rtk_bin

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = _make_git_fixture(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def _rewrite(self, command):
        return self.m._pre_tool_call(tool_name="terminal", args={"command": command})

    def _rtk_rewrite(self, command):
        return subprocess.run(
            [str(STAGED_RTK), "rewrite", "--", command],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )

    def test_cat_rewrites_to_rtk_read(self):
        result = self._rewrite("cat a.txt")
        self.assertIsNotNone(result)
        self.assertEqual(result["action"], "modify")
        self.assertEqual(result["args"]["command"], "rtk read a.txt")

    def test_git_status_rewrites_to_rtk_git(self):
        result = self._rewrite("git status")
        self.assertIsNotNone(result)
        self.assertEqual(result["args"]["command"], "rtk git status")

    def test_cargo_rewrite_preserves_supported_prefixes(self):
        for command in ("cargo +stable test", "cargo --locked check"):
            with self.subTest(command=command):
                self.assertEqual(self._rewrite(command), {
                    "action": "modify", "args": {"command": f"rtk {command}"},
                })

    def test_unknown_cargo_prefix_is_passthrough(self):
        self.assertIsNone(self._rewrite("cargo --unknown test"))

    def test_explicit_rtk_fallback_after_global_flags_is_passthrough(self):
        command = "rtk -v --skip-env echo fallback"
        self.assertIsNone(self._rewrite(command))

        result = subprocess.run(
            [str(STAGED_RTK), *shlex.split(command)[1:]],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "fallback\n")

    def test_passthrough_command_untouched(self):
        self.assertIsNone(self._rewrite("pwd"))

    def test_help_flags_do_not_become_rtk_usage_text(self):
        for command in ("--help", "-h"):
            with self.subTest(command=command):
                self.assertIsNone(self._rewrite(command))

    def test_staged_binary_reports_pinned_version(self):
        result = subprocess.run(
            [str(STAGED_RTK), "--version"], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "rtk 1.4.0")

    def test_git_diff_error_preserves_bytes_and_exit(self):
        env = {**os.environ, "LC_ALL": "C", "GIT_PAGER": "cat"}
        args = ["git", "diff", "--", ":(invalid)a.txt"]
        original = subprocess.run(args, cwd=self.repo, capture_output=True, env=env)
        rewritten = subprocess.run(
            [str(STAGED_RTK), *args], cwd=self.repo, capture_output=True, env=env
        )
        self.assertNotEqual(original.returncode, 0)
        self.assertEqual((rewritten.returncode, rewritten.stdout, rewritten.stderr),
                         (original.returncode, original.stdout, original.stderr))

    def _fake_tool(self, name, script):
        bindir = self.repo / "bin"
        bindir.mkdir(exist_ok=True)
        tool = bindir / name
        tool.write_text("#!/bin/sh\n" + script)
        tool.chmod(0o755)
        return {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}

    def test_grep_unsupported_parse_flags_fall_back(self):
        real_grep = shutil.which("grep")
        self.assertIsNotNone(real_grep)
        env = self._fake_tool("grep", '''\
for arg in "$@"; do
  case "$arg" in
    --null|--line-buffered) echo "grep: unrecognized option: $arg" >&2; exit 2 ;;
  esac
done
exec "$RTK_TEST_GREP" "$@"
''')
        env["RTK_TEST_GREP"] = real_grep
        for args, data, expected in ((["hello", "a.txt"], None, b"hello world\n"),
                                     (["hello"], b"hello stdin\nbye\n", b"hello stdin\n")):
            with self.subTest(args=args):
                out = subprocess.run([str(STAGED_RTK), "grep", *args], cwd=self.repo,
                                     input=data, capture_output=True, env=env)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(out.stdout, expected)

    def test_jest_positional_run_is_preserved(self):
        env = self._fake_tool("jest", '''\
printf '%s\\n' "$@" > args.txt
printf '%s\\n' '{"numTotalTests":1,"numPassedTests":1,"numFailedTests":0,"numPendingTests":0,"testResults":[]}'
''')
        out = subprocess.run([str(STAGED_RTK), "jest", "-t", "run", "src/ok.test.js"],
                             cwd=self.repo, capture_output=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual((self.repo / "args.txt").read_text().splitlines(),
                         ["--no-watch", "--json", "-t", "run", "src/ok.test.js"])

    def test_vitest_preserves_configured_json_report(self):
        # Adapted from upstream tests/vitest_report_file_test.rs.
        report = {"numTotalTests": 3, "numPassedTests": 2, "numFailedTests": 1,
                  "numPendingTests": 0, "testResults": [{"name": "/repo/math.test.js",
                  "status": "failed", "message": "", "assertionResults": [{
                      "fullName": "math adds", "status": "failed",
                      "failureMessages": ["expected 3 to be 4"]}]}]}
        (self.repo / "source.json").write_text(json.dumps(report))
        env = self._fake_tool("vitest", '''\
printf '%s\\n' "$@" > args.txt
cp source.json results.json
printf 'JSON report written to %s/results.json\\n' "$PWD"
exit 1
''')
        out = subprocess.run([str(STAGED_RTK), "vitest"], cwd=self.repo,
                             capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertEqual(json.loads((self.repo / "results.json").read_text()), report)
        self.assertNotIn("--outputFile", (self.repo / "args.txt").read_text())
        self.assertIn("PASS (2) FAIL (1)", out.stdout)
        self.assertIn("math adds", out.stdout)
        self.assertNotIn("JSON report written", out.stdout)

    def test_rtk_rewrites_each_command_in_a_chain(self):
        command = "cat a.txt && git status"
        result = self._rtk_rewrite(command)
        expected = "rtk read a.txt && rtk git status"
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout.strip(), expected)

        directive = self._rewrite(command)
        self.assertIsNotNone(directive)
        self.assertEqual(directive["args"]["command"], expected)

    def test_pipeline_rewrites_only_safe_stages(self):
        # A semantic consumer must see the original producer output, whereas a
        # display-only cat permits rewriting the producer before the pipe.
        cases = (
            ("git status | grep branch", "git status | rtk grep branch"),
            ("git status | cat", "rtk git status | cat"),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                result = self._rtk_rewrite(command)
                self.assertEqual(result.returncode, 3)
                self.assertEqual(result.stdout.strip(), expected)

    def test_redirections_are_preserved_or_left_unrewritten_when_unsafe(self):
        redirected_stdout = self._rtk_rewrite("cat a.txt > copy.txt")
        self.assertEqual(redirected_stdout.returncode, 1)
        self.assertEqual(redirected_stdout.stdout, "")
        self.assertIsNone(self._rewrite("cat a.txt > copy.txt"))
        self.assertFalse((self.repo / "copy.txt").exists())

        merged_stderr = self._rtk_rewrite("cat a.txt 2>&1")
        self.assertEqual(merged_stderr.returncode, 3)
        self.assertEqual(merged_stderr.stdout.strip(), "rtk read a.txt 2>&1")

    def test_rtk_bypass_command_is_passthrough(self):
        command = "rtk bypass cat a.txt"
        rewrite = self._rtk_rewrite(command)
        self.assertEqual(rewrite.returncode, 3)
        self.assertEqual(rewrite.stdout.strip(), command)
        self.assertIsNone(self._rewrite(command))

        bypassed = subprocess.run(
            [str(STAGED_RTK), "bypass", "cat", "a.txt"],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )
        self.assertEqual(bypassed.returncode, 0)
        self.assertEqual(bypassed.stdout, "hello world\n")

    def test_rewritten_command_is_executable_and_meaningful(self):
        """The rewritten command must run and produce the same content as the
        original (RTK's read is a faithful cat replacement for this fixture)."""
        original = subprocess.run(
            ["cat", "a.txt"], cwd=self.repo, capture_output=True, text=True
        )
        directive = self._rewrite("cat a.txt")
        argv = shlex.split(directive["args"]["command"])
        self.assertEqual(argv[0], "rtk")
        # Execute the actual rewrite with the same verified binary used above.
        argv[0] = str(STAGED_RTK)
        rewritten = subprocess.run(argv, cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(original.returncode, 0)
        self.assertEqual(rewritten.returncode, 0)
        self.assertEqual(rewritten.stdout, original.stdout)

    def test_rtk_rewrite_exit_semantics(self):
        """Confirm the pinned RTK's rewrite exit codes match the adapter's
        documented contract: 3 = rewrite, 1 = passthrough."""
        rw = self._rtk_rewrite("cat a.txt")
        self.assertEqual(rw.returncode, 3)
        self.assertEqual(rw.stdout.strip(), "rtk read a.txt")

        ps = self._rtk_rewrite("pwd")
        self.assertEqual(ps.returncode, 1)


if __name__ == "__main__":
    unittest.main()
