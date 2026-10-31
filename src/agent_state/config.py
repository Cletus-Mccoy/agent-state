"""Load and validate the agents config."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_MAX_FILE_BYTES = 256 * 1024
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ConfigError(ValueError):
    pass


@dataclass
class Agent:
    name: str
    source: Path
    include: list[str]
    exclude: list[str] = field(default_factory=list)
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    branch: str = "live"
    remote: str | None = None
    # Paths that need a human to look at the diff (reported, never blocking).
    review: list[str] = field(default_factory=list)


@dataclass
class Config:
    store: Path
    git_name: str
    git_email: str
    agents: dict[str, Agent]


def load(path: str | Path) -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    if not isinstance(raw, dict) or "agents" not in raw or "store" not in raw:
        raise ConfigError("config needs top-level 'store' and 'agents'")
    agents: dict[str, Agent] = {}
    for name, spec in (raw["agents"] or {}).items():
        if not _NAME.match(str(name)):
            raise ConfigError(f"agent name {name!r} is not a safe directory name")
        if not isinstance(spec, dict) or "source" not in spec or not spec.get("include"):
            raise ConfigError(f"agent {name!r} needs 'source' and a non-empty 'include'")
        for pat in list(spec["include"]) + list(spec.get("exclude", [])):
            if pat.startswith("/") or ".." in Path(pat).parts:
                raise ConfigError(f"agent {name!r}: pattern {pat!r} must be relative and stay inside source")
        agents[name] = Agent(
            name=name,
            source=Path(spec["source"]),
            include=list(spec["include"]),
            exclude=list(spec.get("exclude", [])),
            max_file_bytes=int(spec.get("max_file_bytes", DEFAULT_MAX_FILE_BYTES)),
            branch=str(spec.get("branch", "live")),
            remote=spec.get("remote"),
            review=list(spec.get("review", [])),
        )
    git = raw.get("git") or {}
    return Config(
        store=Path(raw["store"]),
        git_name=git.get("name", "agent-state"),
        git_email=git.get("email", "agent-state@localhost"),
        agents=agents,
    )
