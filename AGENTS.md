# Development preferences

- Use existing libraries and investigate existing functionality before adding custom code.
- Keep the architecture simple; avoid unnecessary dependencies and speculative optimization.
- Work step by step rather than implementing everything at once.
- Run tests after code changes and report actual results, assumptions, errors, and limitations honestly.
- Keep terminal and CLI output in English ASCII; explain important technical decisions in Persian.
- Do not push to Git or modify unrelated files.
- Never create a Git commit without explicit permission from the user in the conversation; the user prefers fewer, larger (major) commits over small incremental ones.
- Never send confidential source data or credentials to AI services.
- Do not commit credentials, session files, logs, or temporary artifacts; commit only meaningful completed work.
- Run Python with the project's .venv or uv. Preserve original Unicode message content in storage.
- Keep the product focused on collecting and analyzing signals; do not introduce automated trading, customer exchange access, or broker features.
- Keep live observations and retrieved history separate; historical data must not overwrite live observations or be treated as a fresh signal.
- Use the existing local PostgreSQL setup; do not introduce Docker or rerun db-init without a demonstrated need.
- Do not print or disclose credentials, phone numbers, database URLs, session contents, or confidential source data.
- Protect the Telegram account: respect FloodWait and restrictions, avoid unnecessary joins and requests, and never automate messages, forwarding, reactions, or trading.
- Check for a running listener before starting one; never use the same Telegram session concurrently or interrupt an existing test without authorization.
- Do not change the proxy without a demonstrated reason or use proxy rotation to evade restrictions.
- Keep periodic history polling disabled unless evidence justifies changing it; preserve native-first update recovery.
- Before increasing the source list beyond the currently authorized sources, reassess account safety and obtain appropriate authorization.
- Distinguish public availability from permission for automated collection and commercial redistribution.
- Distinguish unit, integration, and real-world test results, including unobserved events and inconclusive outcomes.
- Treat every tradable market as valid, including crypto, forex, metals, and commodities; do not skip a signal only because its symbol is not a cryptocurrency.

## Parser change precautions

- Save a baseline first: store the current `parse_signal()` output for all saved samples of existing and new channels before changing parser code.
- Add narrow, conditional rules: a new rule must trigger only on its own marker or signature (such as `SET TP2` or `Tp.`) so it cannot alter unrelated formats.
- Run a regression comparison after each change: re-parse every saved sample and compare output line by line against the baseline; if any previously correct signal changes or breaks, fix or reject the change.
- Run the project's automated tests and add a separate test for each new format alongside regression tests for old formats.
- If a real conflict appears, tighten the new rule to the exact signature of the new format instead of changing shared parser behavior.
- Only add or extend working behavior; previously correct outputs must remain unchanged unless the owner explicitly asks to change them.
