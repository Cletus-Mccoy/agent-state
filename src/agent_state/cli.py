from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, load
from .gitrepo import GitError, Repo
from .harvest import harvest_agent


def _select(cfg, names):
    if not names:
        return list(cfg.agents.values())
    missing = [n for n in names if n not in cfg.agents]
    if missing:
        raise ConfigError(f"unknown agent(s): {', '.join(missing)}")
    return [cfg.agents[n] for n in names]


def cmd_harvest(args, cfg) -> int:
    results = [harvest_agent(cfg, a, args.dry_run, args.force_delete) for a in _select(cfg, args.agent)]
    print(json.dumps([r.as_dict() for r in results], indent=2))
    if any(r.error for r in results):
        return 1
    if any(r.blocked for r in results):
        return 2  # secrets found: files were withheld, everything else was harvested
    return 0


def cmd_status(args, cfg) -> int:
    rows = []
    for a in _select(cfg, args.agent):
        repo_dir = cfg.store / a.name
        repo = Repo(repo_dir, a.branch, cfg.git_name, cfg.git_email)
        has = (repo_dir / ".git").exists()
        rows.append(
            {
                "agent": a.name,
                "source_exists": a.source.is_dir(),
                "commit": repo.head() if has else None,
                "last_harvest": repo.last_commit_time() if has else None,
                "files": len(repo.list_files("HEAD")) if has and repo.head() else 0,
            }
        )
    print(json.dumps(rows, indent=2))
    return 0


def cmd_restore(args, cfg) -> int:
    agent = cfg.agents.get(args.agent)
    if agent is None:
        raise ConfigError(f"unknown agent: {args.agent}")
    repo = Repo(cfg.store / agent.name, agent.branch, cfg.git_name, cfg.git_email)
    dest = Path(args.dest)
    files = repo.list_files(args.ref or agent.branch)
    clashes = [f for f in files if (dest / f).exists()]
    if clashes and not args.force:
        print(f"refusing to overwrite {len(clashes)} existing file(s), e.g. {clashes[0]}; use --force", file=sys.stderr)
        return 1
    for f in files:
        target = dest / f
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(repo.read(args.ref or agent.branch, f))
    print(json.dumps({"agent": agent.name, "restored": len(files), "dest": str(dest)}))
    return 0


def cmd_serve(args, cfg) -> int:
    import signal
    import threading

    from .service import Service
    from .web import serve

    svc = Service(cfg)
    svc.start()
    srv = serve(svc, args.host, args.port)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown).start())
    print(f"agent-state listening on {args.host}:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    svc.stop.set()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="agent-state", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("-c", "--config", default="agent-state.yml")
    sub = p.add_subparsers(dest="cmd", required=True)

    h = sub.add_parser("harvest", help="copy allowlisted files into the store and commit")
    h.add_argument("agent", nargs="*")
    h.add_argument("--dry-run", action="store_true")
    h.add_argument("--force-delete", action="store_true", help="allow removing most tracked files")
    h.set_defaults(fn=cmd_harvest)

    s = sub.add_parser("status", help="last harvest per agent")
    s.add_argument("agent", nargs="*")
    s.set_defaults(fn=cmd_status)

    r = sub.add_parser("restore", help="write tracked files from the store to a directory")
    r.add_argument("agent")
    r.add_argument("dest")
    r.add_argument("--ref", help="commit or branch (default: the agent's branch)")
    r.add_argument("--force", action="store_true", help="overwrite existing files")
    r.set_defaults(fn=cmd_restore)

    v = sub.add_parser("serve", help="run the scheduler, web UI and API")
    v.add_argument("--host", default="0.0.0.0")
    v.add_argument("--port", type=int, default=8080)
    v.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    try:
        return args.fn(args, load(args.config))
    except (ConfigError, GitError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
