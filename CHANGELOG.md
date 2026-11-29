# Changelog

## 0.2.53

- Antigravity can copy a conversation to another account on resume or quota failover. A resume prefers the
  previous account and waits if its slot may free up before the prompt cache expires. The default windows
  are 60 minutes for Gemini and 5 minutes for Opus. Transfers refuse linked paths and preserve newer copies.
  See
  [docs/research/2026-11-28-agy-cross-account-resume](docs/research/2026-11-28-agy-cross-account-resume/README.md).
- Antigravity recognises terminal third-party quota errors in result responses and parses relative resets
  such as `Resets in 147h42m` for cooldowns, including configured model pools.
- A stopped Antigravity job accepts an explicit `model=NAME` in a resume relay. If the copy or resume fails,
  csa retains the original resume point and model.
