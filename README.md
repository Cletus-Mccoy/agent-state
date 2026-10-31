# agent-state

Autonomous agents (Hermes, OpenClaw, Agent Zero, ...) rewrite their own persona, memory and skill files on disk. Deployment tools such as Ansible either overwrite those files or leave them alone, so the live version drifts from anything you can review, diff or restore.

`agent-state` closes that gap: it copies an **allowlisted** set of those files into one git repo per agent, withholds anything that looks like a secret, and can restore them. It never writes back to the agent's directory unless you run `restore`.

## Quick start

```bash
pip install .
cp examples/agent-state.yml agent-state.yml      # edit sources and include patterns
agent-state harvest --dry-run                    # what would be committed
agent-state harvest                              # commit to <store>/<agent>, branch `live`
agent-state status
agent-state restore hermes /srv/hermes/data      # refuses to overwrite without --force
```

Run `harvest` from a timer or cron on the host that holds the files.

## What a harvest does

1. Walks `source`, keeps files matching `include` and not `exclude`.
2. Skips symlinks, files over `max_file_bytes` (default 256 KiB), binary and non-UTF-8 files.
3. Scans each file for secrets (private keys, cloud and VCS tokens, JWTs, `key = value` assignments). A file with a hit is **withheld**: it is reported by rule and line number, never by value, and removed from the tip of the repo. History keeps earlier versions, so rotate a credential that was committed before the scan caught it.
4. Mirrors the accepted files into the agent's repo, commits if anything changed, optionally pushes the `live` branch to `remote`.

Safety rails: a source directory that is missing is an error, not "the agent deleted everything"; a run that would remove more than half of at least five tracked files is refused unless `--force-delete`.

Exit codes: `0` ok, `1` error, `2` harvested but some files were withheld for secrets.

## Config

See [examples/agent-state.yml](examples/agent-state.yml). Patterns support `*` (one path segment) and `**` (any depth). `review` lists paths that are reported as `needs_review` when they change, so a persona edit can be treated differently from a daily memory note.

## Status and roadmap

MVP: CLI with harvest, status and restore; 15 unit tests; stdlib plus PyYAML.

Not built yet:
- A long-running service with an HTTP API and metrics, so deploy tools and workflows can trigger a harvest and read results.
- Notifications on `needs_review` and on withheld files.
- Promotion flow: a reviewed `main` branch that restore prefers over `live`.
- Per-agent adapters shipped as manifests next to each deploy role.
- Optional gitleaks as a second scanner.

## Limits

The secret scan is pattern-based and will miss unusual formats. Treat the allowlist, not the scan, as the primary control. Agent file layouts in the example config come from third-party documentation and have not been checked against a live install.
