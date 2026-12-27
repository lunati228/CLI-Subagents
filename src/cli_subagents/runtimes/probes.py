"""Version and login probes shared by Claude Code and Codex."""

from __future__ import annotations

from abc import ABC, abstractmethod
import subprocess
from typing import Any

from cli_subagents.config import Account, RuntimeConfig
from cli_subagents.fsutil import no_window_kwargs
from cli_subagents.runtimes.base import cached_probe, clean_environment, env_fingerprint


class RuntimeProbes(ABC):
    """Version and login checks for CLIs with separate stdout and stderr."""

    name: str

    @abstractmethod
    def find_binary(self, config: RuntimeConfig) -> list[str] | None:
        ...

    @abstractmethod
    def account_env(self, config: RuntimeConfig, account: Account) -> dict[str, str]:
        ...

    @abstractmethod
    def _auth_status_probe(self, config: RuntimeConfig, account: Account) -> dict[str, Any]:
        ...

    def _run_quiet_streams(
        self, config: RuntimeConfig, args: list[str], env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        """Run quietly, keeping stdout and stderr separate (RT-32)."""

        command = self.find_binary(config)
        if not command:
            return 127, f"{self.name} binary not found", ""
        try:
            completed = subprocess.run(
                [*command, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=60, env=env, stdin=subprocess.DEVNULL, **no_window_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 1, f"{type(exc).__name__}: {exc}", ""
        return completed.returncode, completed.stdout or "", completed.stderr or ""

    def version(self, config: RuntimeConfig) -> str | None:
        def probe(env: dict[str, str]) -> str | None:
            code, stdout, stderr = self._run_quiet_streams(config, ["--version"], env)
            output = (stdout + stderr).strip()
            return output.splitlines()[0] if code == 0 and output else None

        try:
            command = self.find_binary(config)
            env = clean_environment()
            key = (self.name, "version", tuple(command), env_fingerprint(env)) if command else None
        except Exception:
            key = None  # An unkeyable config still gets an uncached probe.
        if key is None:
            return probe(clean_environment())
        return cached_probe(key, lambda: probe(env), cacheable=lambda value: value is not None)

    def auth_status(self, config: RuntimeConfig, account: Account) -> dict[str, Any]:
        """Check one account's login without making a model request."""

        try:
            command = self.find_binary(config)
            env = self.account_env(config, account)
            # Default homes can be implicit in the environment. Primary status also
            # selects Codex's login arguments, so both belong in the cache key.
            key = ((self.name, "auth", tuple(command), env_fingerprint(env),
                    str(account.home), account.is_primary) if command else None)
        except Exception:
            key = None
        if key is None:
            return self._auth_status_probe(config, account)
        return cached_probe(key, lambda: self._auth_status_probe(config, account),
                            cacheable=lambda value: bool(value.get("loggedIn")))
