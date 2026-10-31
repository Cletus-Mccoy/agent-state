"""Thin git wrapper. The store repos belong to this tool, so `add -A` inside them is safe."""
from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


class Repo:
    def __init__(self, path: Path, branch: str, name: str, email: str):
        self.path, self.branch, self.name, self.email = path, branch, name, email

    def _git(self, *args: str, check: bool = True, input: bytes | None = None) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            ["git", "-C", str(self.path), "-c", f"user.name={self.name}", "-c", f"user.email={self.email}", *args],
            capture_output=True,
            input=input,
        )
        if check and proc.returncode != 0:
            raise GitError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}")
        return proc

    def ensure(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        if not (self.path / ".git").exists():
            subprocess.run(["git", "init", "-q", "-b", self.branch, str(self.path)], check=True)
        else:
            self._git("checkout", "-q", "-B", self.branch, check=False)

    def commit_all(self, message_fn) -> list[tuple[str, str]]:
        """Stage everything, commit if anything changed. Returns [(status, path)]."""
        self._git("add", "-A")
        if self._git("diff", "--cached", "--quiet", check=False).returncode == 0:
            return []
        raw = self._git("diff", "--cached", "--no-renames", "--name-status", "-z").stdout.decode().split("\0")
        raw = [x for x in raw if x]
        changes = [(status[0], path) for status, path in zip(raw[0::2], raw[1::2])]
        self._git("commit", "-q", "-m", message_fn(changes))
        return changes

    def push(self, remote_url: str) -> None:
        self._git("push", "-q", remote_url, f"{self.branch}:{self.branch}")

    def head(self) -> str | None:
        p = self._git("rev-parse", "--short", "HEAD", check=False)
        return p.stdout.decode().strip() if p.returncode == 0 else None

    def last_commit_time(self) -> str | None:
        p = self._git("log", "-1", "--format=%cI", check=False)
        return p.stdout.decode().strip() or None if p.returncode == 0 else None

    def list_files(self, ref: str) -> list[str]:
        return [x for x in self._git("ls-tree", "-r", "-z", "--name-only", ref).stdout.decode().split("\0") if x]

    def read(self, ref: str, path: str) -> bytes:
        return self._git("show", f"{ref}:{path}").stdout

    def log(self, limit: int = 50) -> list[dict]:
        p = self._git("log", f"-n{limit}", "--format=%H%x1f%cI%x1f%s", check=False)
        if p.returncode != 0:
            return []
        rows = []
        for line in p.stdout.decode().splitlines():
            sha, when, subject = line.split("\x1f", 2)
            rows.append({"sha": sha, "time": when, "subject": subject})
        return rows

    def show(self, sha: str, max_bytes: int = 200_000) -> str:
        out = self._git("show", "--no-renames", "--format=%H%n%cI%n%s%n", "--stat", "--patch", sha).stdout
        text = out[:max_bytes].decode(errors="replace")
        return text + ("\n... truncated ...\n" if len(out) > max_bytes else "")
