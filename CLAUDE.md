# Working on this repo

- The live system is Home Assistant. Edit there and run ./save.sh, or edit
  here and run ./ship.sh. Never both for the same change.
- Never commit secrets.yaml, tokens, API keys or PROJECT_HANDOFF*.md.
- AppDaemon config takes credentials via !secret only.
- One folder per subsystem: appdaemon/apps/<subsystem>/ holds its code and
  its own .yaml config; homeassistant/packages/<subsystem>.yaml holds its
  helpers, scripts and automations; docs/<subsystem>.md explains it.
- Commit messages follow Conventional Commits:
    feat(lighting): add Afterglow mode
    fix(hearth): stop ricepaper lamp turning on
    docs(tv): explain the welcome screen
  Types: feat, fix, docs, refactor, chore. Scope = subsystem or app.
  Title under 70 characters; details go in the body.
- One logical change per commit.
