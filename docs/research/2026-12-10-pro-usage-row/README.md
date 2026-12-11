# Every subscription seat's real usage (2026-12-10)

Commit `aa9ecb2` ("Read /usage for every subscription seat, not only the CLI seat") on branch
`pro-usage-row`, from `6b8199b` (0.2.75). Measured 2026-12-10 on this machine against the real
config at `~/.cli-subagents` (accounts: primary, api-key, deepseek, ember, personal).
`claude -p /usage` is local and free; no model jobs were started. Outputs checked: account rows
carry only plan/state/window figures, no secrets.

## Commands

Before (code at 0.2.75) and after (code at the commit above), same machine and config:

```bash
env -u CLAUDE_CONFIG_DIR -u CLI_SUBAGENTS_CLAUDE_COMMAND PYTHONPATH=src \
  csa usage --json --refresh
```

## Result (Claude accounts)

Before:

| account | source | checked_at | windows |
|---|---|---|---|
| primary | claude /usage | 1796921046 | 5h 17.0% left, week 91.0% left, Fable week 100% left |
| api-key | None | None | no windows |
| deepseek | None | None | no windows |
| ember | None | None | no windows |
| personal | claude rate-limit event | None | 5h None% left, week 62.0% left |

After:

| account | source | checked_at | windows |
|---|---|---|---|
| primary | claude /usage | 1796921338 | 5h 14.0% left, week 91.0% left, Fable week 100% left |
| api-key | None | None | no windows |
| deepseek | None | None | no windows |
| ember | None | None | no windows |
| personal | claude /usage | 1796921339 | 5h 100% left, week 62.0% left |

The `personal` seat (Pro) goes from `claude rate-limit event` guesses (5h unknown, week 62% left)
to a real reading with both windows and the same `checked_at`/`check_failed` fields as the CLI
seat. `api-key`, `deepseek` and `ember` stay unread, as before. The personal seat's plan reads
as none in both runs: its login tiers (`default_claude_ai`) name no plan csa maps, so the pane
names that seat `personal`; a seat whose plan is known is named by it (Pro, Max, ...).

## Tests

- Python, one module at a time (`cd tests && PYTHONPATH=../src python -m unittest <module>`):
  `test_claude_usage` 7 tests OK (2 new: subscription seats read and API accounts skipped;
  one seat's model-turn back-off does not block another), `test_usage_render` 1 OK,
  `test_json_feeds` 18 OK.
- Pane: `claude plugin test .` at the repo root, 59 pass (1 new usageView test).

## Raw output before

```json
{
 "accounts": [
  {
   "account": "primary",
   "check_failed": false,
   "checked_at": 1796921046,
   "cooldown_until": null,
   "label": "CLI seat",
   "max_jobs": 4,
   "plan": "max-5x",
   "provider": "claude",
   "running_jobs": 4,
   "runtime": "claude",
   "source": "claude /usage",
   "state": "full",
   "updated_at": 1796921046,
   "windows": [
    {
     "group": null,
     "left_percent": 17.0,
     "name": "5h",
     "resets_at": 1796926740
    },
    {
     "group": null,
     "left_percent": 91.0,
     "name": "week",
     "resets_at": 1797512340
    },
    {
     "group": "Fable",
     "left_percent": 100,
     "name": "week",
     "resets_at": 1797512340
    }
   ]
  },
  {
   "account": "api-key",
   "cooldown_until": null,
   "label": "api-key",
   "max_jobs": 8,
   "plan": null,
   "provider": "claude",
   "running_jobs": 0,
   "runtime": "claude",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  },
  {
   "account": "deepseek",
   "cooldown_until": null,
   "label": "deepseek",
   "max_jobs": 12,
   "plan": null,
   "provider": "claude",
   "running_jobs": 1,
   "runtime": "claude",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  },
  {
   "account": "ember",
   "cooldown_until": null,
   "label": "ember",
   "max_jobs": 6,
   "plan": null,
   "provider": "claude",
   "running_jobs": 3,
   "runtime": "claude",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  },
  {
   "account": "personal",
   "cooldown_until": null,
   "label": "personal",
   "max_jobs": 1,
   "plan": null,
   "provider": "claude",
   "running_jobs": 0,
   "runtime": "claude",
   "source": "claude rate-limit event",
   "state": "ok",
   "updated_at": 1796915950,
   "windows": [
    {
     "group": null,
     "left_percent": null,
     "name": "5h",
     "reset_passed": true,
     "resets_at": 1796919000
    },
    {
     "group": null,
     "left_percent": 62.0,
     "name": "week",
     "resets_at": 1796997600
    }
   ]
  },
  {
   "account": "primary",
   "cooldown_until": null,
   "label": "Main",
   "max_jobs": 8,
   "plan": "pro",
   "provider": "codex",
   "running_jobs": 0,
   "runtime": "codex",
   "source": "codex rollout",
   "state": "ok",
   "updated_at": 1796848159,
   "windows": [
    {
     "group": null,
     "left_percent": 8.0,
     "name": "week",
     "resets_at": 1797170528
    }
   ]
  },
  {
   "account": "codex-2",
   "cooldown_until": null,
   "label": "codex-2",
   "max_jobs": 1,
   "plan": "free",
   "provider": "codex",
   "running_jobs": 0,
   "runtime": "codex",
   "source": "codex rollout",
   "state": "ok",
   "updated_at": 1795797948,
   "windows": [
    {
     "group": null,
     "left_percent": 2.0,
     "name": "5h",
     "resets_at": 1797557754
    }
   ]
  },
  {
   "account": "primary",
   "cooldown_until": 1797097232,
   "label": "Main",
   "max_jobs": 4,
   "plan": null,
   "provider": "antigravity",
   "running_jobs": 0,
   "runtime": "antigravity",
   "source": "agy usage",
   "state": "cooldown",
   "updated_at": 1796921042,
   "windows": [
    {
     "group": "Gemini Models",
     "left_percent": 43.3622062206,
     "name": "week",
     "resets_at": 1797168610
    },
    {
     "group": "Gemini Models",
     "left_percent": 0,
     "name": "5h",
     "resets_at": 1796927819
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 0,
     "name": "week",
     "resets_at": 1797097233
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 100,
     "name": "5h",
     "resets_at": null
    }
   ]
  },
  {
   "account": "gemini-2",
   "cooldown_until": 1797097232,
   "label": "gemini-2",
   "max_jobs": 3,
   "plan": null,
   "provider": "antigravity",
   "running_jobs": 0,
   "runtime": "antigravity",
   "source": "agy usage",
   "state": "cooldown",
   "updated_at": 1796921041,
   "windows": [
    {
     "group": "Gemini Models",
     "left_percent": 63.1304442883,
     "name": "week",
     "resets_at": 1797118295
    },
    {
     "group": "Gemini Models",
     "left_percent": 0,
     "name": "5h",
     "resets_at": 1796927794
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 25.0,
     "name": "week",
     "resets_at": 1797097233
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 100,
     "name": "5h",
     "resets_at": null
    }
   ]
  },
  {
   "account": "primary",
   "cooldown_until": null,
   "label": "OpenCode free",
   "max_jobs": 1,
   "plan": null,
   "provider": "opencode",
   "running_jobs": 0,
   "runtime": "opencode",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  }
 ],
 "generated_at": 1796921046,
 "spend": [
  {
   "account": "api-key",
   "cap_usd": "<redacted>",
   "label": "api-key \u00b7 7 days",
   "over_cap": false,
   "period": "7d",
   "used_usd": 0.0
  },
  {
   "account": "api-key",
   "cap_usd": "<redacted>",
   "label": "api-key \u00b7 all time",
   "over_cap": false,
   "period": "36500d",
   "used_usd": "<redacted>"
  },
  {
   "account": "deepseek",
   "cap_usd": "<redacted>",
   "label": "DeepSeek (OpenRouter) \u00b7 this month",
   "over_cap": false,
   "period": "month",
   "source": "openrouter",
   "used_usd": "<redacted>"
  },
  {
   "account": "deepseek",
   "cap_usd": "<redacted>",
   "label": "DeepSeek (OpenRouter) \u00b7 this week",
   "over_cap": false,
   "period": "week",
   "source": "openrouter",
   "used_usd": "<redacted>"
  },
  {
   "account": "ember",
   "cap_usd": "<redacted>",
   "label": "ember \u00b7 this month",
   "over_cap": false,
   "period": "month",
   "source": "openrouter",
   "used_usd": "<redacted>"
  },
  {
   "account": "ember",
   "cap_usd": "<redacted>",
   "label": "ember \u00b7 this week",
   "over_cap": false,
   "period": "week",
   "source": "openrouter",
   "used_usd": "<redacted>"
  }
 ]
}
```

## Raw output after

```json
{
 "accounts": [
  {
   "account": "primary",
   "check_failed": false,
   "checked_at": 1796921338,
   "cooldown_until": null,
   "label": "CLI seat",
   "max_jobs": 4,
   "plan": "max-5x",
   "provider": "claude",
   "running_jobs": 4,
   "runtime": "claude",
   "source": "claude /usage",
   "state": "full",
   "updated_at": 1796921338,
   "windows": [
    {
     "group": null,
     "left_percent": 14.0,
     "name": "5h",
     "resets_at": 1796926740
    },
    {
     "group": null,
     "left_percent": 91.0,
     "name": "week",
     "resets_at": 1797512340
    },
    {
     "group": "Fable",
     "left_percent": 100,
     "name": "week",
     "resets_at": 1797512340
    }
   ]
  },
  {
   "account": "api-key",
   "cooldown_until": null,
   "label": "api-key",
   "max_jobs": 8,
   "plan": null,
   "provider": "claude",
   "running_jobs": 0,
   "runtime": "claude",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  },
  {
   "account": "deepseek",
   "cooldown_until": null,
   "label": "deepseek",
   "max_jobs": 12,
   "plan": null,
   "provider": "claude",
   "running_jobs": 0,
   "runtime": "claude",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  },
  {
   "account": "ember",
   "cooldown_until": null,
   "label": "ember",
   "max_jobs": 6,
   "plan": null,
   "provider": "claude",
   "running_jobs": 12,
   "runtime": "claude",
   "source": null,
   "state": "full",
   "updated_at": null,
   "windows": []
  },
  {
   "account": "personal",
   "check_failed": false,
   "checked_at": 1796921339,
   "cooldown_until": null,
   "label": "personal",
   "max_jobs": 1,
   "plan": null,
   "provider": "claude",
   "running_jobs": 0,
   "runtime": "claude",
   "source": "claude /usage",
   "state": "ok",
   "updated_at": 1796921339,
   "windows": [
    {
     "group": null,
     "left_percent": 100,
     "name": "5h",
     "resets_at": null
    },
    {
     "group": null,
     "left_percent": 62.0,
     "name": "week",
     "resets_at": 1796997600
    }
   ]
  },
  {
   "account": "primary",
   "cooldown_until": null,
   "label": "Main",
   "max_jobs": 8,
   "plan": "pro",
   "provider": "codex",
   "running_jobs": 0,
   "runtime": "codex",
   "source": "codex rollout",
   "state": "ok",
   "updated_at": 1796848159,
   "windows": [
    {
     "group": null,
     "left_percent": 8.0,
     "name": "week",
     "resets_at": 1797170528
    }
   ]
  },
  {
   "account": "codex-2",
   "cooldown_until": null,
   "label": "codex-2",
   "max_jobs": 1,
   "plan": "free",
   "provider": "codex",
   "running_jobs": 0,
   "runtime": "codex",
   "source": "codex rollout",
   "state": "ok",
   "updated_at": 1795797948,
   "windows": [
    {
     "group": null,
     "left_percent": 2.0,
     "name": "5h",
     "resets_at": 1797557754
    }
   ]
  },
  {
   "account": "primary",
   "cooldown_until": 1797097232,
   "label": "Main",
   "max_jobs": 4,
   "plan": null,
   "provider": "antigravity",
   "running_jobs": 0,
   "runtime": "antigravity",
   "source": "agy usage",
   "state": "cooldown",
   "updated_at": 1796921333,
   "windows": [
    {
     "group": "Gemini Models",
     "left_percent": 44.2132800817,
     "name": "week",
     "resets_at": 1797168610
    },
    {
     "group": "Gemini Models",
     "left_percent": 0,
     "name": "5h",
     "resets_at": 1796927819
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 0,
     "name": "week",
     "resets_at": 1797097233
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 100,
     "name": "5h",
     "resets_at": null
    }
   ]
  },
  {
   "account": "gemini-2",
   "cooldown_until": 1797097232,
   "label": "gemini-2",
   "max_jobs": 3,
   "plan": null,
   "provider": "antigravity",
   "running_jobs": 0,
   "runtime": "antigravity",
   "source": "agy usage",
   "state": "cooldown",
   "updated_at": 1796921334,
   "windows": [
    {
     "group": "Gemini Models",
     "left_percent": 64.0622198582,
     "name": "week",
     "resets_at": 1797118295
    },
    {
     "group": "Gemini Models",
     "left_percent": 0.3827066626,
     "name": "5h",
     "resets_at": 1796927794
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 25.0,
     "name": "week",
     "resets_at": 1797097233
    },
    {
     "group": "Claude and GPT models",
     "left_percent": 100,
     "name": "5h",
     "resets_at": null
    }
   ]
  },
  {
   "account": "primary",
   "cooldown_until": null,
   "label": "OpenCode free",
   "max_jobs": 1,
   "plan": null,
   "provider": "opencode",
   "running_jobs": 0,
   "runtime": "opencode",
   "source": null,
   "state": "ok",
   "updated_at": null,
   "windows": []
  }
 ],
 "generated_at": 1796921339,
 "spend": [
  {
   "account": "api-key",
   "cap_usd": "<redacted>",
   "label": "api-key \u00b7 7 days",
   "over_cap": false,
   "period": "7d",
   "used_usd": 0.0
  },
  {
   "account": "api-key",
   "cap_usd": "<redacted>",
   "label": "api-key \u00b7 all time",
   "over_cap": false,
   "period": "36500d",
   "used_usd": "<redacted>"
  },
  {
   "account": "deepseek",
   "cap_usd": "<redacted>",
   "label": "DeepSeek (OpenRouter) \u00b7 this month",
   "over_cap": false,
   "period": "month",
   "source": "openrouter",
   "used_usd": "<redacted>"
  },
  {
   "account": "deepseek",
   "cap_usd": "<redacted>",
   "label": "DeepSeek (OpenRouter) \u00b7 this week",
   "over_cap": false,
   "period": "week",
   "source": "openrouter",
   "used_usd": "<redacted>"
  },
  {
   "account": "ember",
   "cap_usd": "<redacted>",
   "label": "ember \u00b7 this month",
   "over_cap": false,
   "period": "month",
   "source": "openrouter",
   "used_usd": "<redacted>"
  },
  {
   "account": "ember",
   "cap_usd": "<redacted>",
   "label": "ember \u00b7 this week",
   "over_cap": false,
   "period": "week",
   "source": "openrouter",
   "used_usd": "<redacted>"
  }
 ]
}
```
