# Working on this repo

- Code lives here; the live copies on Home Assistant are overwritten by ./ship.sh.
- Never commit secrets.yaml, tokens, API keys or PROJECT_HANDOFF*.md.
- apps.yaml takes credentials via !secret only.
- After a change works, run ./ship.sh "<imperative message under 70 chars>".
- One logical change per commit.
