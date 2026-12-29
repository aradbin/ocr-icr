"""Offline transcription page for one annotator (or adjudicator), served on localhost only.

- Binds to 127.0.0.1; rejects requests whose Host header is not localhost (DNS-rebinding defence)
  and POSTs without the ``X-Labeling`` header (cross-site request defence).
- Serves only the crops assigned to this annotator, or under adjudication the disputed ones.
- Appends every label to ``labels/<annotator>.jsonl`` and every crop view to
  ``audit/<annotator>.jsonl``. Both are append-only; the latest label for a task wins.
- The page loads no external resources.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import ValidationError

from labeling.labels import disputed_tasks, read_events
from labeling.models import GUIDE_VERSION, Bundle, LabelEvent, Marker, Task

MAX_BODY = 64 * 1024


class Session:
    """State of one labeling session (one annotator, one bundle)."""

    def __init__(self, bundle_dir: Path, annotator: str, adjudicate: bool = False) -> None:
        self.dir = bundle_dir
        self.bundle = Bundle.model_validate_json((bundle_dir / "bundle.json").read_text("utf-8"))
        self.annotator = annotator
        self.role = "adjudicator" if adjudicate else "annotator"
        self.labels_path = bundle_dir / "labels" / f"{annotator}.jsonl"
        self.audit_path = bundle_dir / "audit" / f"{annotator}.jsonl"
        self.lock = Lock()
        if adjudicate:
            events = read_events(bundle_dir / "labels")
            self.disputes = disputed_tasks(self.bundle, events)
            self.tasks = [t for t in self.bundle.tasks if t.task_id in self.disputes]
        else:
            self.disputes = {}
            self.tasks = [t for t in self.bundle.tasks if annotator in t.assigned_to]
        self.by_id = {t.task_id: t for t in self.tasks}

    def done(self) -> set[str]:
        if not self.labels_path.exists():
            return set()
        return {e.task_id for e in read_events(self.labels_path) if e.role == self.role}

    def next_task(self) -> dict[str, Any]:
        done = self.done()
        remaining = [t for t in self.tasks if t.task_id not in done]
        payload: dict[str, Any] = {
            "annotator": self.annotator,
            "role": self.role,
            "progress": {"done": len(self.tasks) - len(remaining), "total": len(self.tasks)},
            "task": None,
        }
        if remaining:
            task = remaining[0]
            payload["task"] = task.model_dump(
                mode="json", exclude={"assigned_to", "crop_sha256", "has_expected"}
            )
            if self.shows_expected(task):
                payload["expected"] = {"value": self.bundle.expected(task)}
            if self.role == "adjudicator":
                payload["answers"] = [
                    e.model_dump(mode="json", include={"value", "markers"})
                    for e in self.disputes[task.task_id]
                ]
        return payload

    def shows_expected(self, task: Task) -> bool:
        """Whether this person sees the sheet's value: the checking annotator, and the
        adjudicator, who may be deciding exactly that difference. Never a blind annotator."""
        if self.role == "adjudicator":
            return task.has_expected
        return task.shows_expected(self.annotator)

    def _append(self, path: Path, line: str) -> None:
        with self.lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def record_view(self, task: Task) -> None:
        entry = {"event": "view", "task_id": task.task_id, "at": datetime.now(UTC).isoformat()}
        self._append(self.audit_path, json.dumps(entry))

    def record_label(self, body: dict[str, Any]) -> LabelEvent:
        task = self.by_id.get(str(body.get("task_id")))
        if task is None:
            raise PermissionError("task not assigned to this session")
        event = LabelEvent(
            task_id=task.task_id,
            annotator=self.annotator,
            role=self.role,  # type: ignore[arg-type]
            value=body.get("value"),
            markers=tuple(Marker(m) for m in body.get("markers", [])),
            at=datetime.now(UTC),
            duration_ms=int(body.get("duration_ms", 0)),
            guide_version=GUIDE_VERSION,
            expected_shown=self.shows_expected(task),
        )
        self._append(self.labels_path, event.model_dump_json())
        return event


def make_handler(session: Session, port_holder: list[int]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "labeling"

        def log_message(self, format: str, *args: Any) -> None:
            return  # never echo request lines (they contain task ids only, but stay quiet)

        def _host_ok(self) -> bool:
            host = self.headers.get("Host", "")
            return host in {f"127.0.0.1:{port_holder[0]}", f"localhost:{port_holder[0]}"}

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self'; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; connect-src 'self'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: object) -> None:
            self._send(status, json.dumps(payload).encode("utf-8"), "application/json")

        def do_GET(self) -> None:
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
                return
            if self.path == "/":
                self._send(HTTPStatus.OK, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif self.path == "/api/next":
                self._json(HTTPStatus.OK, session.next_task())
            elif self.path.startswith("/crop/"):
                task = session.by_id.get(self.path.removeprefix("/crop/"))
                if task is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "no such task"})
                    return
                session.record_view(task)
                self._send(HTTPStatus.OK, (session.dir / task.crop).read_bytes(), "image/png")
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self) -> None:
            if not self._host_ok() or self.headers.get("X-Labeling") != "1":
                self._json(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
                return
            if self.path != "/api/label":
                self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_BODY:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "too large"})
                return
            try:
                session.record_label(json.loads(self.rfile.read(length) or b"{}"))
            except PermissionError:
                self._json(HTTPStatus.FORBIDDEN, {"error": "task not assigned"})
                return
            except (ValueError, ValidationError):
                self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid label"})
                return
            self._json(HTTPStatus.OK, session.next_task())

    return Handler


def serve(session: Session, port: int = 8765) -> ThreadingHTTPServer:
    """Create (not start) the server on 127.0.0.1. Port 0 picks a free port."""
    holder = [port]
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(session, holder))
    holder[0] = server.server_address[1]
    return server


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Transcribe</title>
<style>
:root{color-scheme:light dark;--bg:#fcfcfb;--panel:#f3f2ef;--ink:#0b0b0b;--muted:#52514e;
--line:#d9d8d3;--accent:#2a78d6}
@media (prefers-color-scheme:dark){:root{--bg:#1a1a19;--panel:#242422;--ink:#f0efec;
--muted:#c3c2b7;--line:#383835;--accent:#3987e5}}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,sans-serif}
main{max-width:1000px;margin:0 auto;padding:20px 16px}
header{display:flex;justify-content:space-between;color:var(--muted);font-size:13px}
.crop{background:#fff;border:1px solid var(--line);border-radius:8px;padding:8px;margin:12px 0;
text-align:center}.crop img{max-width:100%;image-rendering:auto}
h1{font-size:20px;margin:8px 0 2px}.hint{color:var(--muted);font-size:13px}
input[type=text]{width:100%;box-sizing:border-box;font-size:22px;padding:10px;border-radius:6px;
border:1px solid var(--line);background:var(--bg);color:var(--ink)}
.choices button,.markers label{margin:6px 6px 0 0}
button{font:inherit;padding:8px 14px;border-radius:6px;border:1px solid var(--line);
background:var(--panel);color:var(--ink);cursor:pointer}button.primary{background:var(--accent);
color:#fff;border-color:var(--accent)}.markers{margin-top:12px;display:flex;flex-wrap:wrap}
.markers label{display:inline-flex;gap:6px;align-items:center;background:var(--panel);
padding:6px 10px;border-radius:6px;font-size:13px}kbd{font:12px ui-monospace,monospace;
border:1px solid var(--line);border-radius:4px;padding:0 4px}
.answers{background:var(--panel);border-radius:6px;padding:8px 12px;margin-top:8px;font-size:14px}
.sheet{border:1px solid var(--line);border-radius:6px;padding:8px 12px;margin:8px 0;font-size:18px}
.sheet button{margin:8px 6px 0 0;font-size:15px}
.done{padding:60px 0;text-align:center;font-size:18px}
</style></head><body><main>
<header><span id="who"></span><span id="progress"></span></header>
<div id="app"></div>
<p class="hint">Enter = save (empty box = field left blank) · Alt+I illegible · Alt+X struck through ·
Alt+O outside box · Alt+B wrong script · Alt+C bad crop · Alt+U uncertain ·
for ticks, photos and signatures: 1 yes, 0 no · radio: 1-9, 0 none ·
if a sheet value is shown: Alt+S written exactly as on the sheet, Alt+K the same in CAPITALS</p>
</main><script>
const MARKERS=[["illegible","I"],["struck_through","X"],["outside_box","O"],["wrong_script","B"],
["bad_crop","C"],["uncertain","U"]];const BOOL=["checkbox","signature","photo"];
let state=null,started=0;
function esc(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",
'"':"&quot;","'":"&#39;"})[c])}
async function load(r){state=r?await r.json():await (await fetch('/api/next')).json();render()}
function render(){const app=document.getElementById('app');
document.getElementById('who').textContent=state.annotator+' ('+state.role+')';
document.getElementById('progress').textContent=state.progress.done+' / '+state.progress.total;
const t=state.task;if(!t){app.innerHTML='<p class="done">All assigned fields are done. Thank you.</p>';return}
started=performance.now();let input='';
if(BOOL.includes(t.field_type)){input='<div class="choices"><button data-v="true">1 · yes</button>'+
'<button data-v="false">0 · no</button></div>'}
else if(t.field_type==='radio_group'){input='<div class="choices">'+t.options.map((o,i)=>
'<button data-v="'+esc(o.value)+'">'+(i+1)+' · '+esc(o.label)+'</button>').join('')+
'<button data-v="null">0 · none ticked</button></div>'}
else{input='<input type="text" id="value" autocomplete="off" spellcheck="false">'}
const x=state.expected,caps=x&&capitals(x.value);
const sheet=x?'<div class="sheet">The sheet asked for: <b>'+esc(shown(t,x.value))+'</b><br>'+
'<button id="same">Alt+S · written exactly like this</button>'+(caps?'<button id="caps">Alt+K · '+
esc(caps)+'</button>':'')+'</div>':'';
const answers=state.answers?'<div class="answers">Annotators wrote: '+state.answers.map(a=>
'<b>'+esc(a.value===null?'(blank)':a.value)+'</b>'+(a.markers.length?' ['+a.markers.join(', ')+']':''))
.join(' · ')+'</div>':'';
app.innerHTML='<h1>'+esc(t.label)+'</h1><div class="hint">'+esc(t.field_type)+
(t.charset?' · '+esc(t.charset):'')+'</div><div class="crop"><img alt="field crop" src="/crop/'+
encodeURIComponent(t.task_id)+'"></div>'+answers+sheet+input+'<div class="markers">'+
MARKERS.map(([m,k])=>'<label><input type="checkbox" value="'+m+'"> '+m.replace('_',' ')+
' <kbd>Alt+'+k+'</kbd></label>').join('')+'</div>';
app.querySelectorAll('.choices button').forEach(b=>b.onclick=()=>save(JSON.parse(b.dataset.v)));
const same=document.getElementById('same');if(same)same.onclick=()=>save(x.value);
const big=document.getElementById('caps');if(big)big.onclick=()=>save(caps);
const v=document.getElementById('value');if(v){v.focus()}}
function shown(t,v){if(v===null)return '(blank)';if(v===true)return 'yes';if(v===false)return 'no';
const o=t.options.find(o=>o.value===v);return o?o.label:v}
function capitals(v){if(typeof v!=='string'||state.task.field_type!=='text_line')return null;
const u=v.toUpperCase();return u===v?null:u}
async function save(value){const markers=[...document.querySelectorAll('.markers input:checked')]
.map(i=>i.value);const r=await fetch('/api/label',{method:'POST',headers:{'Content-Type':
'application/json','X-Labeling':'1'},body:JSON.stringify({task_id:state.task.task_id,value,
markers,duration_ms:Math.round(performance.now()-started)})});if(r.ok){load(r)}}
document.addEventListener('keydown',e=>{if(!state||!state.task)return;const t=state.task;
if(e.altKey){const x=state.expected,k=e.key.toUpperCase();
if(x&&k==='S'){e.preventDefault();save(x.value);return}
if(x&&k==='K'){const c=capitals(x.value);if(c){e.preventDefault();save(c)}return}
const m=MARKERS.find(([,k])=>k===e.key.toUpperCase());if(m){e.preventDefault();
const box=document.querySelector('.markers input[value="'+m[0]+'"]');box.checked=!box.checked}return}
if(BOOL.includes(t.field_type)){if(e.key==='1')save(true);if(e.key==='0')save(false);return}
if(t.field_type==='radio_group'){const n=parseInt(e.key,10);if(n===0)save(null);
else if(n>0&&n<=t.options.length)save(t.options[n-1].value);return}
if(e.key==='Enter'){const raw=document.getElementById('value').value;
save(raw.trim()===''?null:raw.normalize('NFC'))}});
load();
</script></body></html>
"""
