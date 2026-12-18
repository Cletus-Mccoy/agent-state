"""Read-mostly web UI and JSON API. Stdlib only."""
from __future__ import annotations

import base64
import hmac
import html
import json
import re
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from .service import Service, summarize

SHA = re.compile(r"^[0-9a-f]{7,40}$")

CSS = """
:root{--bg:#fff;--fg:#1c1e21;--mut:#6b7280;--card:#f5f6f8;--line:#e2e5ea;--ok:#15803d;--warn:#b45309;--bad:#b91c1c;--add:#e6f6ea;--del:#fdeaea;--acc:#2563eb}
@media(prefers-color-scheme:dark){:root{--bg:#111418;--fg:#e6e8eb;--mut:#9aa3af;--card:#1a1f26;--line:#2a313b;--ok:#4ade80;--warn:#fbbf24;--bad:#f87171;--add:#12301c;--del:#3a1717;--acc:#7aa7ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:980px;margin:0 auto;padding:16px}a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
h1{font-size:20px;margin:8px 0 4px}h2{font-size:16px;margin:24px 0 8px}.mut{color:var(--mut)}
.top{display:flex;gap:12px;align-items:center;justify-content:space-between;flex-wrap:wrap}
button{font:inherit;padding:6px 14px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
button:disabled{opacity:.5}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;text-transform:uppercase;color:var(--mut)}
.b{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;border:1px solid var(--line);margin-right:4px}
.ok{color:var(--ok)}.warn{color:var(--warn)}.bad{color:var(--bad)}
pre{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:10px;overflow:auto;font:12px/1.45 ui-monospace,monospace}
pre .a{background:var(--add);display:block}pre .d{background:var(--del);display:block}pre .h{color:var(--acc);display:block}
.scroll{overflow-x:auto}
"""

JS = """
async function harvest(btn,agent){btn.disabled=true;btn.textContent='Running...';
try{const r=await fetch('/api/harvest'+(agent?'?agent='+encodeURIComponent(agent):''),{method:'POST',headers:{'X-Requested-With':'agent-state'}});
if(r.status===409){alert('A harvest is already running');}}catch(e){alert('Request failed');}
location.reload();}
"""


def e(x) -> str:
    return html.escape(str(x), quote=True)


def ago(iso: str | None) -> str:
    if not iso:
        return "never"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return e(iso)
    secs = int((datetime.now(dt.tzinfo) - dt).total_seconds())
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= n:
            return f"{secs // n}{unit} ago"
    return "just now"


FAVICON = """<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>
<rect width='64' height='64' rx='12' fill='#1a1f26'/>
<g fill='#4ade80'><circle cx='32' cy='14' r='7'/><circle cx='14' cy='48' r='7'/><circle cx='50' cy='48' r='7'/></g>
<g stroke='#4ade80' stroke-width='3' stroke-linecap='round'>
<line x1='32' y1='14' x2='14' y2='48'/><line x1='32' y1='14' x2='50' y2='48'/><line x1='14' y1='48' x2='50' y2='48'/>
</g>
</svg>"""


def page(title: str, body: str) -> bytes:
    return (
        f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{e(title)}</title><link rel=icon type=image/svg+xml href=/favicon.svg><style>{CSS}</style></head><body><main>{body}</main><script>{JS}</script></body></html>"
    ).encode()


def badges(r: dict | None) -> str:
    if not r:
        return '<span class="b mut">no run yet</span>'
    out = []
    if r["error"]:
        out.append(f'<span class="b bad" title="{e(r["error"])}">error</span>')
    if r["blocked"]:
        out.append(f'<span class="b bad">{len(r["blocked"])} withheld</span>')
    if r["needs_review"]:
        out.append(f'<span class="b warn">{len(r["needs_review"])} review</span>')
    if r["changes"]:
        out.append(f'<span class="b">{len(r["changes"])} changed</span>')
    return "".join(out) or '<span class="b ok">unchanged</span>'


def dashboard(svc: Service) -> bytes:
    rows = []
    for name, a in svc.cfg.agents.items():
        repo = svc.repo(name)
        has = bool(repo.head())
        last = svc.last_result(name)
        files = len(repo.list_files("HEAD")) if has else 0
        src = '<span class="ok">ok</span>' if a.source.is_dir() else '<span class="bad">missing</span>'
        rows.append(
            f"<tr><td><a href='/agent/{e(name)}'>{e(name)}</a></td><td>{src}</td>"
            f"<td>{ago(last['run_time']) if last else 'never'}</td><td>{files}</td><td>{badges(last)}</td></tr>"
        )
    runs = []
    for run in reversed(svc.runs()[-15:]):
        s = summarize(run)
        runs.append(
            f"<tr><td>{e(run['time'])}</td><td>{e(run['trigger'])}</td><td>{s['changed']}</td>"
            f"<td class='{'bad' if s['blocked'] else ''}'>{s['blocked']}</td><td>{s['review']}</td>"
            f"<td class='{'bad' if s['errors'] else ''}'>{s['errors']}</td></tr>"
        )
    nxt = svc.next_at.strftime("%Y-%m-%d %H:%M") if svc.next_at else "not scheduled"
    body = (
        f"<div class=top><div><h1>agent-state</h1><div class=mut>Next scheduled harvest: {e(nxt)}</div></div>"
        f"<button onclick='harvest(this)'>Harvest now</button></div>"
        f"<h2>Agents</h2><div class=scroll><table><tr><th>Agent<th>Source<th>Last harvest<th>Files<th>Last run</tr>{''.join(rows)}</table></div>"
        f"<h2>Recent runs</h2><div class=scroll><table><tr><th>Time (UTC)<th>Trigger<th>Changed<th>Withheld<th>Review<th>Errors</tr>"
        f"{''.join(runs) or '<tr><td colspan=6 class=mut>No runs yet</td></tr>'}</table></div>"
    )
    return page("agent-state", body)


def agent_page(svc: Service, name: str) -> bytes:
    a = svc.cfg.agents[name]
    repo = svc.repo(name)
    last = svc.last_result(name)
    parts = [
        f"<div class=top><div><h1>{e(name)}</h1><div class=mut>source {e(a.source)} · branch {e(a.branch)}"
        f"{' · pushes to a remote' if a.remote else ''}</div></div>"
        f"<button onclick=\"harvest(this,'{e(name)}')\">Harvest now</button></div><p><a href='/'>&larr; all agents</a></p>"
    ]
    if last:
        parts.append(f"<h2>Last run</h2><p>{ago(last['run_time'])} ({e(last['trigger'])}) {badges(last)}</p>")
        if last["error"]:
            parts.append(f"<p class=bad>{e(last['error'])}</p>")
        if last["blocked"]:
            items = "".join(
                f"<li>{e(b['path'])}: " + ", ".join(f"{e(f['rule'])} (line {f['line']})" for f in b["findings"]) + "</li>"
                for b in last["blocked"]
            )
            parts.append(f"<h2>Withheld for secrets</h2><p class=mut>Values are never stored or shown.</p><ul>{items}</ul>")
        if last["needs_review"]:
            parts.append("<h2>Needs review</h2><ul>" + "".join(f"<li>{e(p)}</li>" for p in last["needs_review"]) + "</ul>")
        if last["skipped"]:
            parts.append(
                "<h2>Skipped</h2><ul>"
                + "".join(f"<li>{e(s['path'])} <span class=mut>({e(s['reason'])})</span></li>" for s in last["skipped"][:50])
                + "</ul>"
            )
    commits = repo.log(50)
    rows = "".join(
        f"<tr><td><a href='/agent/{e(name)}/commit/{e(c['sha'][:12])}'>{e(c['sha'][:7])}</a></td><td>{e(c['time'])}</td><td>{e(c['subject'])}</td></tr>"
        for c in commits
    )
    parts.append(
        f"<h2>History</h2><div class=scroll><table><tr><th>Commit<th>Time<th>Summary</tr>"
        f"{rows or '<tr><td colspan=3 class=mut>No commits yet</td></tr>'}</table></div>"
    )
    files = repo.list_files("HEAD") if repo.head() else []
    if files:
        parts.append(f"<h2>Tracked files ({len(files)})</h2><pre>" + e("\n".join(files)) + "</pre>")
    return page(name, "".join(parts))


def commit_page(svc: Service, name: str, sha: str) -> bytes:
    text = svc.repo(name).show(sha)
    lines = []
    for ln in text.splitlines():
        cls = "a" if ln.startswith("+") and not ln.startswith("+++") else "d" if ln.startswith("-") and not ln.startswith("---") else "h" if ln.startswith("@@") else ""
        lines.append(f"<span class='{cls}'>{e(ln)}</span>" if cls else e(ln))
    body = f"<p><a href='/agent/{e(name)}'>&larr; {e(name)}</a></p><h1>{e(sha[:12])}</h1><pre>" + "\n".join(lines) + "</pre>"
    return page(f"{name} {sha[:7]}", body)


def make_handler(svc: Service):
    password = None
    if svc.cfg.ui_password_file:
        password = svc.cfg.ui_password_file.read_text().strip()

    class H(BaseHTTPRequestHandler):
        server_version = "agent-state"

        def log_message(self, fmt, *args):  # quiet; the access log would hold agent names only, but stay lean
            pass

        def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8", extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            # img-src 'self' is for the favicon only; nothing else on a page loads an image.
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self'")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _authed(self) -> bool:
            if password is None:
                return True
            h = self.headers.get("Authorization", "")
            if h.startswith("Basic "):
                try:
                    given = base64.b64decode(h[6:]).decode().partition(":")[2]
                except Exception:  # noqa: BLE001
                    return False
                return hmac.compare_digest(given.encode(), password.encode())
            return False

        def _guard(self) -> bool:
            if self._authed():
                return True
            self._send(401, b"authentication required", "text/plain", {"WWW-Authenticate": 'Basic realm="agent-state"'})
            return False

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self._json({"ok": True})
            if path in ("/favicon.svg", "/favicon.ico"):
                return self._send(200, FAVICON.encode(), "image/svg+xml")
            if not self._guard():
                return
            try:
                if path == "/":
                    return self._send(200, dashboard(svc))
                if path == "/metrics":
                    return self._send(200, svc.metrics().encode(), "text/plain; version=0.0.4")
                if path == "/api/status":
                    return self._json(
                        {
                            "next_run": svc.next_at.isoformat() if svc.next_at else None,
                            "agents": {n: svc.last_result(n) for n in svc.cfg.agents},
                        }
                    )
                if path == "/api/runs":
                    return self._json(svc.runs())
                m = re.fullmatch(r"/agent/([^/]+)", path)
                if m and unquote(m[1]) in svc.cfg.agents:
                    return self._send(200, agent_page(svc, unquote(m[1])))
                m = re.fullmatch(r"/agent/([^/]+)/commit/([^/]+)", path)
                if m and unquote(m[1]) in svc.cfg.agents and SHA.match(m[2]):
                    return self._send(200, commit_page(svc, unquote(m[1]), m[2]))
            except Exception as ex:  # noqa: BLE001
                return self._send(500, f"error: {type(ex).__name__}".encode(), "text/plain")
            self._send(404, b"not found", "text/plain")

        def do_POST(self):  # noqa: N802
            if not self._guard():
                return
            # Custom header: a cross-site form post cannot set it, a same-origin fetch can.
            if self.headers.get("X-Requested-With") != "agent-state":
                return self._send(403, b"missing X-Requested-With", "text/plain")
            path, _, query = self.path.partition("?")
            if path != "/api/harvest":
                return self._send(404, b"not found", "text/plain")
            names = None
            if query.startswith("agent="):
                n = unquote(query[6:])
                if n not in svc.cfg.agents:
                    return self._send(404, b"unknown agent", "text/plain")
                names = [n]
            record = svc.run(names, trigger="manual")
            if record is None:
                return self._json({"error": "harvest already running"}, 409)
            self._json({"summary": summarize(record), "time": record["time"]})

    return H


def serve(svc: Service, host: str, port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(svc))
