"""Long-running service: scheduled harvests, run history, notifications."""
from __future__ import annotations

import json
import os
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from .config import Config, Schedule
from .gitrepo import Repo
from .harvest import Result, harvest_agent

MAX_RUNS = 100


def next_run(now: datetime, sch: Schedule) -> datetime | None:
    """Next scheduled time, or None when no schedule is configured. `now` is naive local time."""
    if sch.daily_at:
        h, m = (int(x) for x in sch.daily_at.split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        return t if t > now else t + timedelta(days=1)
    if sch.every_minutes:
        return now + timedelta(minutes=sch.every_minutes)
    return None


def summarize(record: dict) -> dict:
    res = record["results"]
    return {
        "changed": sum(len(r["changes"]) for r in res),
        "blocked": sum(len(r["blocked"]) for r in res),
        "review": sum(len(r["needs_review"]) for r in res),
        "errors": sum(1 for r in res if r["error"]),
    }


class Service:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.state_dir = cfg.store / ".state"
        self.runs_file = self.state_dir / "runs.json"
        self.stop = threading.Event()
        self.next_at: datetime | None = None

    # -- state ---------------------------------------------------------
    def runs(self) -> list[dict]:
        try:
            return json.loads(self.runs_file.read_text())
        except (OSError, ValueError):
            return []

    def _save(self, runs: list[dict]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.runs_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(runs[-MAX_RUNS:]))
        os.replace(tmp, self.runs_file)

    def repo(self, name: str) -> Repo:
        a = self.cfg.agents[name]
        return Repo(self.cfg.store / name, a.branch, self.cfg.git_name, self.cfg.git_email)

    def last_result(self, name: str) -> dict | None:
        for run in reversed(self.runs()):
            for r in run["results"]:
                if r["agent"] == name:
                    return {**r, "run_time": run["time"], "trigger": run["trigger"]}
        return None

    # -- running -------------------------------------------------------
    def run(self, names: list[str] | None = None, trigger: str = "manual") -> dict | None:
        """Run a harvest. Returns None when one is already running."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            results: list[Result] = []
            for name in names or list(self.cfg.agents):
                try:
                    results.append(harvest_agent(self.cfg, self.cfg.agents[name]))
                except Exception as e:  # noqa: BLE001 - one agent must not stop the others
                    r = Result(name)
                    r.error = f"{type(e).__name__}: {e}"
                    results.append(r)
            record = {
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "trigger": trigger,
                "results": [r.as_dict() for r in results],
            }
            self._save(self.runs() + [record])
            self.notify(record)
            return record
        finally:
            self.lock.release()

    def needs_first_run(self) -> list[str]:
        return [n for n in self.cfg.agents if not self.repo(n).head()]

    # -- notifications -------------------------------------------------
    def notify(self, record: dict) -> None:
        nt = self.cfg.notify
        if not nt.gotify_url or not nt.gotify_token_file:
            return
        s = summarize(record)
        reasons = [
            (k, v) for k, v in (("error", s["errors"]), ("blocked", s["blocked"]), ("review", s["review"])) if v and k in nt.on
        ]
        if not reasons:
            return
        lines = []
        for r in record["results"]:
            bits = []
            if r["error"]:
                bits.append("error: " + r["error"])
            if r["blocked"]:
                bits.append(f"{len(r['blocked'])} file(s) withheld for secrets")
            if r["needs_review"]:
                bits.append("review: " + ", ".join(r["needs_review"]))
            if bits:
                lines.append(f"{r['agent']}: " + "; ".join(bits))
        try:
            token = nt.gotify_token_file.read_text().strip()
            body = urllib.parse.urlencode(
                {"title": "agent-state: " + ", ".join(f"{v} {k}" for k, v in reasons), "message": "\n".join(lines), "priority": 5 if s["errors"] or s["blocked"] else 3}
            ).encode()
            req = urllib.request.Request(f"{nt.gotify_url.rstrip('/')}/message?token={urllib.parse.quote(token)}", data=body)
            urllib.request.urlopen(req, timeout=10).read()
        except Exception as e:  # noqa: BLE001 - alerting must never break a harvest
            print(f"notify failed: {type(e).__name__}", flush=True)

    # -- scheduler -----------------------------------------------------
    def schedule_loop(self) -> None:
        first = self.needs_first_run()
        if first:
            self.run(first, trigger="startup")
        while not self.stop.is_set():
            self.next_at = next_run(datetime.now(), self.cfg.schedule)
            if self.next_at is None:
                self.stop.wait()
                return
            wait = (self.next_at - datetime.now()).total_seconds()
            if self.stop.wait(max(wait, 0)):
                return
            self.run(trigger="schedule")

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.schedule_loop, daemon=True, name="scheduler")
        t.start()
        return t

    # -- metrics -------------------------------------------------------
    def metrics(self) -> str:
        out = [
            "# TYPE agent_state_files gauge",
            "# TYPE agent_state_last_harvest_timestamp_seconds gauge",
            "# TYPE agent_state_withheld_files gauge",
            "# TYPE agent_state_last_harvest_error gauge",
        ]
        for name in self.cfg.agents:
            repo = self.repo(name)
            files = len(repo.list_files("HEAD")) if repo.head() else 0
            last = self.last_result(name)
            ts = datetime.fromisoformat(last["run_time"]).timestamp() if last else 0
            out += [
                f'agent_state_files{{agent="{name}"}} {files}',
                f'agent_state_last_harvest_timestamp_seconds{{agent="{name}"}} {int(ts)}',
                f'agent_state_withheld_files{{agent="{name}"}} {len(last["blocked"]) if last else 0}',
                f'agent_state_last_harvest_error{{agent="{name}"}} {1 if last and last["error"] else 0}',
            ]
        return "\n".join(out) + "\n"
