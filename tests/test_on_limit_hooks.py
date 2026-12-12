"""The generic `proxy` and `on_limit` settings (docs/configuration.md)."""

import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

from helpers import TempHome

from cli_subagents import accounts, jobs
from cli_subagents.config import Account, load_config, save_config
from cli_subagents.runner import Runner, split_on_limit_command, strip_proxy_userinfo
from cli_subagents.runtimes.antigravity import AntigravityRuntime
from cli_subagents.runtimes.base import USAGE_LIMIT, AttemptResult, apply_proxy_env
from cli_subagents.runtimes.claude import ClaudeRuntime
from cli_subagents.runtimes.codex import CodexRuntime
from cli_subagents.runtimes.opencode import OpenCodeRuntime

PROXY = "http://127.0.0.1:25345"
ACCOUNT_PROXY = "http://127.0.0.1:25346"
PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")


def _clear_proxy_env():
    for key in (*PROXY_KEYS, "NO_PROXY", "no_proxy"):
        os.environ.pop(key, None)


class ConfigProxyOnLimitTests(TempHome):
    def write(self, text):
        path = self.home / "config.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_defaults(self):
        config = load_config()
        for runtime in config.runtimes.values():
            self.assertIsNone(runtime.proxy)
            self.assertIsNone(runtime.on_limit)
            self.assertEqual(runtime.on_limit_timeout, 120)
            self.assertEqual(runtime.on_limit_retries, 3)

    def test_parse_and_write_round_trip(self):
        home = json.dumps(str(self.root / "acct-home"))
        path = self.write(
            "[codex]\n"
            f"proxy = {json.dumps(PROXY)}\n"
            'on_limit = "switch-exit"\n'
            "on_limit_timeout = 45\n"
            "on_limit_retries = 2\n\n"
            "[[codex.accounts]]\n"
            'name = "a1"\n'
            f"home = {home}\n"
            f"proxy = {json.dumps(ACCOUNT_PROXY)}\n"
            'on_limit = "acct-switch"\n'
        )
        config = load_config()
        runtime = config.runtime("codex")
        self.assertEqual(runtime.proxy, PROXY)
        self.assertEqual(runtime.on_limit, "switch-exit")
        self.assertEqual((runtime.on_limit_timeout, runtime.on_limit_retries), (45, 2))
        [account] = runtime.accounts
        self.assertEqual(account.proxy, ACCOUNT_PROXY)
        self.assertEqual(account.on_limit, "acct-switch")
        save_config(config, path)
        text = path.read_text(encoding="utf-8")
        self.assertIn(f"proxy = {json.dumps(PROXY)}", text)
        self.assertIn('on_limit = "switch-exit"', text)
        self.assertIn("on_limit_timeout = 45", text)
        self.assertIn("on_limit_retries = 2", text)
        self.assertIn(f"proxy = {json.dumps(ACCOUNT_PROXY)}", text)
        self.assertIn('on_limit = "acct-switch"', text)
        self.assertEqual(load_config(path), config)

    def test_empty_values_mean_unset(self):
        self.write('[codex]\nproxy = ""\non_limit = ""\n\n[[codex.accounts]]\nname = "a1"\nproxy = ""\n')
        config = load_config()
        runtime = config.runtime("codex")
        self.assertIsNone(runtime.proxy)
        self.assertIsNone(runtime.on_limit)
        self.assertIsNone(runtime.accounts[0].proxy)

    def test_invalid_values_are_refused(self):
        cases = (
            ("[codex]\nproxy = 123\n", "proxy"),
            ("[codex]\non_limit = 123\n", "on_limit"),
            ("[codex]\non_limit_timeout = 0\n", "on_limit_timeout"),
            ("[codex]\non_limit_timeout = true\n", "on_limit_timeout"),
            ('[codex]\non_limit_timeout = "120"\n', "on_limit_timeout"),
            ("[codex]\non_limit_retries = -1\n", "on_limit_retries"),
            ("[codex]\non_limit_retries = 1.5\n", "on_limit_retries"),
            ('[[codex.accounts]]\nname = "a1"\nproxy = 123\n', "proxy"),
            ('[[codex.accounts]]\nname = "a1"\non_limit = 123\n', "on_limit"),
        )
        for text, key in cases:
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaisesRegex(ValueError, key):
                    load_config()


class ProxyEnvTests(TempHome):
    def setUp(self):
        super().setUp()
        _clear_proxy_env()

    def test_apply_merges_space_separated_no_proxy(self):
        env = {"NO_PROXY": "a.local b.local, c.local"}
        apply_proxy_env(env, PROXY)
        merged = env["NO_PROXY"].split(",")
        for wanted in ("a.local", "b.local", "c.local", "localhost", "127.0.0.1", "::1"):
            self.assertIn(wanted, merged)
        self.assertNotIn("a.local b.local", merged)

    def test_strip_proxy_userinfo(self):
        self.assertEqual(strip_proxy_userinfo("http://user:secret@127.0.0.1:25345"),
                         "http://127.0.0.1:25345")
        self.assertEqual(strip_proxy_userinfo("127.0.0.1:25345"), "127.0.0.1:25345")
        self.assertEqual(strip_proxy_userinfo("socks5://user@host:1080/path"), "socks5://host:1080/path")

    def test_apply_merges_no_proxy(self):
        env = {"NO_PROXY": "example.com", "no_proxy": "other.test,example.com"}
        apply_proxy_env(env, PROXY)
        for key in PROXY_KEYS:
            self.assertEqual(env[key], PROXY)
        merged = env["NO_PROXY"].split(",")
        self.assertEqual(env["no_proxy"], env["NO_PROXY"])
        for wanted in ("example.com", "other.test", "localhost", "127.0.0.1", "::1"):
            self.assertIn(wanted, merged)
        self.assertEqual(len(merged), len(set(merged)))

    def test_apply_without_a_proxy_changes_nothing(self):
        env = {"NO_PROXY": "example.com"}
        for value in (None, "", "   "):
            self.assertEqual(apply_proxy_env(dict(env), value), env)

    def test_every_runtime_account_env_gets_the_proxy_and_account_wins(self):
        home = json.dumps(str(self.root / "acct-home"))
        (self.home / "config.toml").write_text(
            f"[codex]\nproxy = {json.dumps(PROXY)}\n\n"
            f"[[codex.accounts]]\nname = \"a1\"\nhome = {home}\nproxy = {json.dumps(ACCOUNT_PROXY)}\n",
            encoding="utf-8",
        )
        os.environ["NO_PROXY"] = "example.com"
        config = load_config()
        codex = config.runtime("codex")
        [account] = codex.accounts
        runtimes = (
            (CodexRuntime(), codex, account, ACCOUNT_PROXY),
            (CodexRuntime(), codex, codex.primary_account(), PROXY),
            (ClaudeRuntime(), config.runtime("claude"), config.runtime("claude").primary_account(), None),
            (AntigravityRuntime(), config.runtime("antigravity"),
             config.runtime("antigravity").primary_account(), None),
            (OpenCodeRuntime(), config.runtime("opencode"),
             config.runtime("opencode").primary_account(), None),
        )
        codex_env = runtimes[0][0].account_env(codex, account)
        self.assertEqual(codex_env["HTTP_PROXY"], ACCOUNT_PROXY)
        self.assertIn("example.com", codex_env["NO_PROXY"].split(","))
        self.assertIn("localhost", codex_env["NO_PROXY"].split(","))
        for runtime, runtime_config, acct, wanted in runtimes:
            with self.subTest(runtime=runtime.name, account=acct.name):
                env = runtime.account_env(runtime_config, acct)
                if wanted:
                    for key in PROXY_KEYS:
                        self.assertEqual(env.get(key), wanted)
                else:
                    self.assertNotIn("HTTP_PROXY", env)

    def test_opencode_account_env_keeps_the_runtime_proxy(self):
        runtime_config = load_config().runtime("opencode")
        runtime_config.proxy = PROXY
        env = OpenCodeRuntime().account_env(runtime_config, runtime_config.primary_account())
        for key in PROXY_KEYS:
            self.assertEqual(env.get(key), PROXY)
        no_proxy = env["NO_PROXY"].split(",")
        for wanted in ("localhost", "127.0.0.1", "::1"):
            self.assertIn(wanted, no_proxy)


class SplitCommandTests(unittest.TestCase):
    def test_plain_command(self):
        self.assertEqual(split_on_limit_command("switch-exit --fast now"), ["switch-exit", "--fast", "now"])

    def test_quoted_windows_path_keeps_backslashes(self):
        # Documented tokenizer choice: backslashes are literal except \" and \\
        # inside double quotes, so a Windows path's backslashes survive.
        self.assertEqual(
            split_on_limit_command(r'"C:\tools dir\switch.cmd" --exit 2'),
            [r"C:\tools dir\switch.cmd", "--exit", "2"],
        )

    def test_equals_quoted_value_stays_one_token(self):
        self.assertEqual(split_on_limit_command('--msg="hello world"'), ["--msg=hello world"])
        self.assertEqual(split_on_limit_command("--msg='hello world'"), ["--msg=hello world"])

    def test_single_quoted_path(self):
        self.assertEqual(split_on_limit_command(r"'C:\a b\tool.exe' --x"), [r"C:\a b\tool.exe", "--x"])

    def test_escaped_quotes_inside_double_quotes(self):
        self.assertEqual(split_on_limit_command(r'"a \"b\" c"'), ['a "b" c'])
        self.assertEqual(split_on_limit_command(r'"a\\b"'), [r"a\b"])

    def test_apostrophe_and_mid_token_span(self):
        self.assertEqual(split_on_limit_command("don't"), ["don't"])
        self.assertEqual(split_on_limit_command('x"y z"w'), ["xy zw"])

    def test_unbalanced_quote_raises(self):
        with self.assertRaises(ValueError):
            split_on_limit_command('"unclosed')

    def test_empty(self):
        self.assertEqual(split_on_limit_command("  "), [])


HOOK_ENV_KEYS = (
    "CSA_LIMIT_RUNTIME", "CSA_LIMIT_ACCOUNT", "CSA_LIMIT_MODEL", "CSA_LIMIT_JOB",
    "CSA_LIMIT_AT", "CSA_LIMIT_RESETS_AT", "CSA_LIMIT_MESSAGE", "HTTP_PROXY", "HTTPS_PROXY",
)


class OnLimitRunnerTests(TempHome):
    def setUp(self):
        super().setUp()
        _clear_proxy_env()
        self.marker = self.root / "switched.marker"
        self.hook_count = self.root / "hook-count.txt"
        self.hook_env = self.root / "hook-env.jsonl"
        os.environ.update(
            FAKE_CODEX_SCENARIO="success",
            FAKE_CODEX_LIMITED="",
            FAKE_CODEX_LIMIT_UNTIL_MARKER=str(self.marker),
        )

    def hook_script(self, *, create_marker=True, exit_code=0, sleep=0.0, output="switched"):
        path = self.root / "hook.py"
        lines = [
            "import json, os, sys, time",
            "from pathlib import Path",
            f"count = Path({str(self.hook_count)!r})",
            "count.open('a', encoding='utf-8').write('x\\n')",
            f"envpath = Path({str(self.hook_env)!r})",
            "record = {key: os.environ.get(key) for key in " + repr(HOOK_ENV_KEYS) + "}",
            "envpath.open('a', encoding='utf-8').write(json.dumps(record) + '\\n')",
            f"print({output!r})",
            f"time.sleep({sleep!r})",
        ]
        if create_marker:
            lines.append(f"Path({str(self.marker)!r}).write_text('ok', encoding='utf-8')")
        lines.append(f"print({'hook done' if exit_code == 0 else output!r})")
        lines.append(f"sys.exit({exit_code!r})")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def hook_runs(self):
        if not self.hook_count.exists():
            return 0
        return len([line for line in self.hook_count.read_text(encoding="utf-8").splitlines() if line])

    def write_config(self, *, on_limit=None, retries=3, timeout=120, proxy=None, slots=1):
        config = load_config()
        runtime = config.runtime("codex")
        runtime.primary = self.root / "codex-primary"
        runtime.primary.mkdir(parents=True, exist_ok=True)
        runtime.include_primary = False
        runtime.failover = "off"
        runtime.max_jobs_per_account = slots
        runtime.accounts = [Account("a1", self.root / "codex" / "a1")]
        runtime.proxy = proxy
        runtime.on_limit = on_limit
        runtime.on_limit_timeout = timeout
        runtime.on_limit_retries = retries
        save_config(config)

    def runner(self):
        record = jobs.create_job(runtime="codex", prompt="task", cwd=str(self.project),
                                 access="read", start=False)
        return Runner(record["job_id"])

    def status(self, runner):
        return jobs.read_status(runner.job_id)

    def test_limited_once_succeeds_after_one_on_limit_run(self):
        script = self.hook_script()
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', proxy=PROXY)
        runner = self.runner()
        started = time.time()
        self.assertEqual(runner.run(), 0)
        wall = time.time() - started
        self.assertLess(wall, 60)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "success")
        self.assertEqual([a["account"] for a in status["attempts"]], ["a1", "a1"])
        self.assertEqual(self.hook_runs(), 1)
        # The retry resumes the same conversation on the same account.
        records = self.records()
        self.assertEqual(len(records), 2)
        self.assertNotIn("resume", records[0]["argv"])
        self.assertIn("resume", records[1]["argv"])
        self.assertIn("thread-a1", records[1]["argv"])
        for record in records:
            # A Windows environment block cannot hold both cases of a name; the
            # lowercase spellings exist in the launch dict (asserted above).
            keys = PROXY_KEYS if os.name != "nt" else ("HTTP_PROXY", "HTTPS_PROXY")
            for key in keys:
                self.assertEqual(record["env"].get(key), PROXY)
        self.assertTrue(any("usage limit; on_limit succeeded, resuming" in w for w in status["warnings"]),
                        status["warnings"])
        self.assertEqual(status["attempts"][0]["on_limit"]["exit_code"], 0)
        self.assertEqual(status["attempts"][0]["on_limit"]["output"], "hook done")
        self.assertIsNone(accounts.cooldown_until(accounts.load_usage("codex").get("a1")))
        [env_record] = [json.loads(line) for line in self.hook_env.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(env_record["CSA_LIMIT_RUNTIME"], "codex")
        self.assertEqual(env_record["CSA_LIMIT_ACCOUNT"], "a1")
        self.assertEqual(env_record["CSA_LIMIT_JOB"], runner.job_id)
        self.assertIn("CSA_LIMIT_AT", env_record)
        self.assertGreater(float(env_record["CSA_LIMIT_AT"]), 0)
        self.assertIn("usage limit", (env_record["CSA_LIMIT_MESSAGE"] or "").lower())

    def test_on_limit_failure_ends_usage_limit_as_today(self):
        script = self.hook_script(create_marker=False, exit_code=7, output="still limited")
        self.write_config(on_limit=f'"{sys.executable}" "{script}"')
        runner = self.runner()
        self.assertEqual(runner.run(), 1)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(len(status["attempts"]), 1)
        self.assertEqual(self.hook_runs(), 1)
        warnings = "\n".join(status["warnings"])
        self.assertIn("exit code 7", warnings)
        self.assertIn("still limited", warnings)
        # Today behaviour after a failed hook: the cooldown is published.
        self.assertIsNotNone(accounts.cooldown_until(accounts.load_usage("codex").get("a1")))

    def test_retry_cap(self):
        script = self.hook_script(create_marker=False)
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', retries=2)
        runner = self.runner()
        self.assertEqual(runner.run(), 1)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(len(status["attempts"]), 3)
        self.assertEqual(self.hook_runs(), 2)

    def test_hook_timeout_is_a_failure(self):
        script = self.hook_script(sleep=10)
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', timeout=1)
        runner = self.runner()
        started = time.time()
        self.assertEqual(runner.run(), 1)
        self.assertLess(time.time() - started, 30)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(self.hook_runs(), 1)
        self.assertTrue(any("timed out" in w for w in status["warnings"]), status["warnings"])

    def test_unclosed_on_limit_quote_fails_the_hook_not_the_job(self):
        self.write_config(on_limit='"unclosed')
        runner = self.runner()
        self.assertEqual(runner.run(), 1)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(len(status["attempts"]), 1)
        self.assertTrue(any("could not parse the on_limit command" in w for w in status["warnings"]),
                        status["warnings"])

    def test_hook_timeout_kills_its_grandchild(self):
        script = self.root / "hook-grandchild.py"
        child = f"import time; time.sleep(2); open({str(self.marker)!r}, 'w').write('x')"
        script.write_text(
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
            "print('spawned', flush=True)\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', timeout=1)
        runner = self.runner()
        self.assertEqual(runner.run(), 1)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertTrue(any("timed out" in w for w in status["warnings"]), status["warnings"])
        time.sleep(2.5)  # a surviving grandchild would write the marker by now
        self.assertFalse(self.marker.exists())

    def test_hook_proxy_env_drops_credentials_worker_keeps_them(self):
        creds = "http://user:secret@127.0.0.1:25345"
        script = self.hook_script()
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', proxy=creds)
        runner = self.runner()
        self.assertEqual(runner.run(), 0)
        [env_record] = [json.loads(line) for line in self.hook_env.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(env_record["HTTP_PROXY"], "http://127.0.0.1:25345")
        self.assertNotIn("secret", env_record["HTTP_PROXY"])
        for record in self.records():
            self.assertEqual(record["env"].get("HTTP_PROXY"), creds)

    def test_exit0_hook_with_stdout_inheriting_helper_succeeds_promptly(self):
        script = self.root / "hook-helper.py"
        script.write_text(
            "import subprocess, sys, time\n"
            "from pathlib import Path\n"
            # The helper inherits the hook's stdout and sleeps far past the hook's exit.
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
            "print('helper spawned', flush=True)\n"
            f"Path({str(self.marker)!r}).write_text('ok', encoding='utf-8')\n"
            "print('hook done', flush=True)\n",
            encoding="utf-8",
        )
        self.write_config(on_limit=f'"{sys.executable}" "{script}"')
        runner = self.runner()
        started = time.time()
        self.assertEqual(runner.run(), 0)
        # Exit detection waits on the hook process (output in files), not on pipe EOF:
        # success comes back long before the 20 s helper would have ended.
        self.assertLess(time.time() - started, 10)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "success")
        self.assertEqual(status["attempts"][0]["on_limit"]["output"], "hook done")
        self.assertIn("hook done", (runner.folder / "on-limit.stdout.log").read_text(encoding="utf-8"))

    def test_on_limit_retries_used_survives_a_runner_restart(self):
        script = self.hook_script()
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', retries=2)
        runner = self.runner()
        runner.on_limit_retries_used = 2
        runner.status(state="running")
        self.assertEqual(self.status(runner)["on_limit_retries_used"], 2)
        restarted = Runner(runner.job_id)
        self.assertEqual(restarted.on_limit_retries_used, 2)
        self.assertEqual(restarted.run(), 1)
        status = self.status(restarted)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(len(status["attempts"]), 1)
        self.assertEqual(self.hook_runs(), 0)

    def test_hook_output_over_the_cap_ends_the_job_at_its_limit(self):
        script = self.root / "hook-spew.py"
        script.write_text(
            "import time\n"
            "print('x' * 2_000_000, flush=True)\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', timeout=30)
        runner = self.runner()
        started = time.time()
        with patch("cli_subagents.runner.ON_LIMIT_OUTPUT_CAP_BYTES", 64 * 1024):
            self.assertEqual(runner.run(), 1)
        self.assertLess(time.time() - started, 20)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(len(status["attempts"]), 1)
        warnings = "\n".join(status["warnings"])
        self.assertIn("output exceeded the cap", warnings)
        self.assertIn("65536", warnings)
        self.assertIn("cap", status["attempts"][0]["on_limit"]["detail"])

    def test_hook_last_output_line_comes_from_the_tail(self):
        script = self.root / "hook-spew-tail.py"
        script.write_text(
            "from pathlib import Path\n"
            "for _ in range(300):\n"
            "    print('y' * 1000, flush=True)\n"
            "print('final line', flush=True)\n"
            f"Path({str(self.marker)!r}).write_text('ok', encoding='utf-8')\n",
            encoding="utf-8",
        )
        self.write_config(on_limit=f'"{sys.executable}" "{script}"')
        runner = self.runner()
        self.assertEqual(runner.run(), 0)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "success")
        self.assertEqual(status["attempts"][0]["on_limit"]["output"], "final line")

    def test_three_jobs_two_genuine_runs_third_resumes_from_the_stamp(self):
        script = self.root / "hook-twice.py"
        script.write_text(
            "import sys, time\n"
            "from pathlib import Path\n"
            f"count = Path({str(self.hook_count)!r})\n"
            "runs = len(count.read_text(encoding='utf-8').splitlines()) if count.exists() else 0\n"
            "count.open('a', encoding='utf-8').write('x\\n')\n"
            "if runs == 0:\n"
            "    print('first run fails', flush=True)\n"
            "    sys.exit(7)\n"
            "time.sleep(2)\n"
            f"Path({str(self.marker)!r}).write_text('ok', encoding='utf-8')\n"
            "print('second run ok', flush=True)\n",
            encoding="utf-8",
        )
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', timeout=10, slots=3)
        runners = [self.runner() for _ in range(3)]
        results = {}

        def run(runner):
            results[runner.job_id] = runner.run()

        threads = [threading.Thread(target=run, args=(runner,)) for runner in runners]
        started = time.time()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertLess(time.time() - started, 60)
        outcomes = [self.status(runner)["outcome"] for runner in runners]
        # The job whose own hook run exited 7 ends at its limit, as a failed hook should;
        # the job that ran the successful second run and the waiter that resumed from the
        # success stamp both succeed, and no third run happens.
        self.assertEqual(sorted(outcomes), ["success", "success", "usage_limit"])
        self.assertEqual(self.hook_runs(), 2)
        skipped = [
            attempt["on_limit"] for runner in runners for attempt in self.status(runner)["attempts"]
            if attempt.get("on_limit", {}).get("skipped")
        ]
        self.assertEqual(len(skipped), 1, [self.status(runner)["attempts"] for runner in runners])

    def test_without_on_limit_the_job_ends_usage_limit(self):
        self.write_config()
        runner = self.runner()
        self.assertEqual(runner.run(), 1)
        status = self.status(runner)
        self.assertEqual(status["outcome"], "usage_limit")
        self.assertEqual(len(status["attempts"]), 1)
        self.assertEqual(self.hook_runs(), 0)

    def test_dedupe_second_job_whose_attempt_started_before_the_success(self):
        script = self.hook_script()
        self.write_config(on_limit=f'"{sys.executable}" "{script}"')
        runner = self.runner()
        account = runner.runtime_config.find("a1")
        result = AttemptResult(USAGE_LIMIT, message="limited", resets_at=time.time() + 3600)
        runner.attempts.append({"account": "a1", "started_at": time.time() - 30})
        ok, info = runner._run_on_limit_hook(account, result)
        self.assertTrue(ok)
        self.assertEqual(info["exit_code"], 0)
        self.assertEqual(self.hook_runs(), 1)
        [env_record] = [json.loads(line) for line in self.hook_env.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(int(float(env_record["CSA_LIMIT_RESETS_AT"])), int(result.resets_at))
        # A second job whose limited attempt started before that success reuses it.
        runner.attempts[-1] = {"account": "a1", "started_at": time.time() - 5}
        ok, info = runner._run_on_limit_hook(account, result)
        self.assertTrue(ok)
        self.assertTrue(info["skipped"])
        self.assertEqual(self.hook_runs(), 1)

    def test_two_jobs_limited_together_run_the_hook_once(self):
        script = self.hook_script(sleep=3)
        self.write_config(on_limit=f'"{sys.executable}" "{script}"', slots=2)
        runners = [self.runner(), self.runner()]
        results = {}

        def run(runner):
            results[runner.job_id] = runner.run()

        threads = [threading.Thread(target=run, args=(runner,)) for runner in runners]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        for runner in runners:
            self.assertEqual(results[runner.job_id], 0)
            self.assertEqual(self.status(runner)["outcome"], "success")
        self.assertEqual(self.hook_runs(), 1)


if __name__ == "__main__":
    unittest.main()
