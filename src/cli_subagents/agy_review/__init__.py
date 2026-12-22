"""agy_review: an automatic reviewer for unattended Antigravity CLI (`agy`) runs.

Headless agy can't ask anyone for permission, so actions that need a yes are
refused and the run often ends with an empty answer. This package is a
PreToolUse hook that answers instead: fixed rules approve the routine actions and
deny the forbidden ones, and a chain of tool-less model calls (Claude, agy or
Codex, the next only when one gives no verdict) judges the rest against a
written policy. It fails closed.

The package has no dependencies outside the standard library and no imports from
the rest of CLI Subagents, so it can be published on its own later.

    context.py   the per-job context file (what the job may touch)
    rules.py     fixed rules per tool
    paths.py     path rules (workspace, secrets, write protection)
    commands.py  shell command rules (read-only parser, hard denials)
    reviewer.py  the reviewer call and its strict JSON answer
    store.py     decision cache and decision log
    parent.py    what the parent session told the agent (its messages and answers)
    hook.py      the hook itself (stdin -> decision on stdout)
    install.py   hooks.json and settings.json helpers, the hook command line
    policy.md    the reviewer's policy
"""

__version__ = "0.1.0"

# Re-exported lazily (PEP 562): the review hook imports this package as a cold
# subprocess for every tool call, so importing the package must not load the
# reviewer or install machinery when the fixed rules settle a call.
_LAZY = {
    "write_context": ("context", "write_context"),
    "HOOK_SET": ("install", "HOOK_SET"),
    "entry_script": ("install", "entry_script"),
    "gated_settings": ("install", "gated_settings"),
    "hook_command": ("install", "hook_command"),
    "merged_hooks": ("install", "merged_hooks"),
    "CONTEXT_ENV": ("reviewer", "CONTEXT_ENV"),
    "ROLE_ENV": ("reviewer", "ROLE_ENV"),
}

# The names this package exported before the lazy move, so `import *` (which
# only sees __dict__ without __all__) keeps yielding the same names.
__all__ = list(_LAZY)


def __getattr__(name):
    import importlib
    import importlib.util

    target = _LAZY.get(name)
    if target is not None:
        module, attr = target
        value = getattr(importlib.import_module(f".{module}", __name__), attr)
        globals()[name] = value
        return value
    # Only a name with no submodule behind it is a missing attribute. An
    # existing submodule whose import fails must surface its real ImportError,
    # so check existence first instead of catching ImportError from the import.
    if importlib.util.find_spec(f".{name}", __name__) is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return importlib.import_module(f".{name}", __name__)


def __dir__():
    return sorted({*globals(), *_LAZY})
