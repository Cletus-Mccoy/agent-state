"""Harvest allowlisted agent files into one git repo per agent."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .config import Agent, Config
from .gitrepo import Repo
from .patterns import matches
from .scan import is_binary, scan_text

# Refuse to delete a large share of the tracked set in one run: a missing mount or
# a wiped data dir looks exactly like "the agent deleted everything".
MASS_DELETE_MIN_FILES = 5
MASS_DELETE_RATIO = 0.5


@dataclass
class Result:
    agent: str
    accepted: int = 0
    committed: str | None = None
    changes: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    blocked: list[dict] = field(default_factory=list)
    needs_review: list[str] = field(default_factory=list)
    pushed: bool = False
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "agent": self.agent,
            "accepted": self.accepted,
            "commit": self.committed,
            "changes": [{"status": s, "path": p} for s, p in self.changes],
            "skipped": self.skipped,
            "blocked": self.blocked,
            "needs_review": self.needs_review,
            "pushed": self.pushed,
            "error": self.error,
        }


def collect(agent: Agent, result: Result) -> dict[str, bytes]:
    """Return {relative posix path: content} for files that pass every gate."""
    accepted: dict[str, bytes] = {}
    src = agent.source
    if not src.is_dir():
        raise FileNotFoundError(f"source {src} is not a directory")
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for fn in filenames:
            full = Path(dirpath) / fn
            rel = full.relative_to(src).as_posix()
            if not matches(rel, agent.include) or matches(rel, agent.exclude):
                continue
            if full.is_symlink():
                result.skipped.append({"path": rel, "reason": "symlink"})
                continue
            if full.stat().st_size > agent.max_file_bytes:
                result.skipped.append({"path": rel, "reason": "too-large"})
                continue
            data = full.read_bytes()
            if is_binary(data):
                result.skipped.append({"path": rel, "reason": "binary"})
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                result.skipped.append({"path": rel, "reason": "non-utf8"})
                continue
            findings = scan_text(text)
            if findings:
                result.blocked.append({"path": rel, "findings": [{"rule": f.rule, "line": f.line} for f in findings]})
                continue
            accepted[rel] = data
    return accepted


def _tracked(repo_dir: Path) -> set[str]:
    out = set()
    for dirpath, dirnames, filenames in os.walk(repo_dir):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for fn in filenames:
            out.add((Path(dirpath) / fn).relative_to(repo_dir).as_posix())
    return out


def _prune_empty_dirs(root: Path) -> None:
    for dirpath, dirnames, _ in os.walk(root, topdown=False):
        if ".git" in Path(dirpath).relative_to(root).parts:
            continue
        p = Path(dirpath)
        if p != root and not any(p.iterdir()):
            p.rmdir()


def harvest_agent(cfg: Config, agent: Agent, dry_run: bool = False, force_delete: bool = False) -> Result:
    result = Result(agent.name)
    try:
        accepted = collect(agent, result)
    except FileNotFoundError as e:
        result.error = str(e)
        return result
    result.accepted = len(accepted)

    repo_dir = cfg.store / agent.name
    repo = Repo(repo_dir, agent.branch, cfg.git_name, cfg.git_email)
    existing = _tracked(repo_dir) if repo_dir.exists() else set()

    removed = existing - set(accepted)
    if (
        not force_delete
        and len(existing) >= MASS_DELETE_MIN_FILES
        and len(removed) > MASS_DELETE_RATIO * len(existing)
    ):
        result.error = (
            f"refusing to remove {len(removed)} of {len(existing)} tracked files "
            "(source missing or wiped?); rerun with --force-delete if intended"
        )
        return result

    if dry_run:
        for rel in sorted(accepted):
            if rel not in existing:
                result.changes.append(("A", rel))
            elif (repo_dir / rel).read_bytes() != accepted[rel]:
                result.changes.append(("M", rel))
        result.changes += [("D", rel) for rel in sorted(removed)]
    else:
        repo.ensure()
        for rel in removed:
            (repo_dir / rel).unlink()
        for rel, data in accepted.items():
            dest = repo_dir / rel
            if not dest.exists() or dest.read_bytes() != data:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        _prune_empty_dirs(repo_dir)
        changes = repo.commit_all(lambda ch: _message(agent.name, ch))
        if changes:
            result.changes = changes
            result.committed = repo.head()
        if agent.remote and result.committed:
            try:
                repo.push(agent.remote)
                result.pushed = True
            except Exception as e:  # noqa: BLE001 - report, don't fail the harvest
                result.error = f"commit ok, push failed: {e}"

    result.needs_review = [p for _, p in result.changes if matches(p, agent.review)]
    return result


def _message(name: str, changes: list[tuple[str, str]]) -> str:
    counts: dict[str, int] = {}
    for s, _ in changes:
        counts[s] = counts.get(s, 0) + 1
    head = ", ".join(f"{n} {label}" for s, label in (("A", "added"), ("M", "modified"), ("D", "deleted")) if (n := counts.get(s)))
    body = "\n".join(f"{s} {p}" for s, p in changes)
    return f"harvest {name}: {head}\n\n{body}"
