"""A one-page settings screen: three sliders per radar, save, preview. Local only (127.0.0.1)."""

from __future__ import annotations

import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .control import Radar

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Music Radar</title><style>
:root{color-scheme:light dark}body{font:16px/1.5 system-ui,sans-serif;max-width:620px;margin:40px auto;padding:0 20px}
label{display:block;margin:18px 0 4px;font-weight:600}.ends{display:flex;justify-content:space-between;font-size:.85rem;opacity:.7}
input[type=range]{width:100%}select,button{font:inherit;padding:8px 12px;border-radius:8px}button{margin:20px 8px 0 0;cursor:pointer}
#out{margin-top:20px;font-size:.92rem}#out li{margin:6px 0}#out small{display:block;opacity:.7}a{color:inherit}
</style></head><body><h1>Music Radar</h1>
<label for="radar">Radar</label><select id="radar"></select> <a id="pl" target="_blank" rel="noopener">Open in Spotify</a>
<label for="discovery">Discovery</label><input id="discovery" type="range" min="0" max="100"><div class="ends"><span>artists I know</span><span>new names</span></div>
<label for="variety">Variety</label><input id="variety" type="range" min="0" max="100"><div class="ends"><span>the consensus picks</span><span>every outlet and genre</span></div>
<label for="freshness">Freshness</label><input id="freshness" type="range" min="0" max="100"><div class="ends"><span>deep cuts</span><span>just released</span></div>
<p id="ok" hidden><label><input type="checkbox" id="approve"> Create this playlist in Spotify on the next run</label></p>
<button id="save">Save</button><button id="preview">Preview</button><div id="out" role="status" aria-live="polite"></div>
<script>
const radars = __RADARS__, $ = id => document.getElementById(id), dials = ["discovery","variety","freshness"];
const post = (path, body) => fetch(path, {method:"POST", headers:{"Content-Type":"application/json","X-Radar":"1"}, body:JSON.stringify(body)}).then(r => r.json());
for (const [k, r] of Object.entries(radars)) $("radar").add(new Option(r.name, k));
function load(){ if (typeof moved !== "undefined") moved.clear(); const r = radars[$("radar").value]; dials.forEach(d => $(d).value = r.dials[d]);
  $("pl").hidden = !r.playlist; if (r.playlist) $("pl").href = r.playlist; $("out").textContent = "";
  $("ok").hidden = !!r.playlist; $("approve").checked = !!r.approved; }
$("approve").onchange = async () => { const k = $("radar").value, on = $("approve").checked;
  const res = await post("/approve", {radar:k, approved:on}); if (res.error) { $("out").textContent = res.error; return; }
  radars[k].approved = on; $("out").textContent = on ? "Approved. The playlist is made on the next run." : "Not approved."; };
$("radar").onchange = load; load();
const moved = new Set(); dials.forEach(d => $(d).oninput = () => moved.add(d));
$("save").onclick = async () => { const body = {radar:$("radar").value}; moved.forEach(d => body[d] = +$(d).value);
  if (moved.size === 0) { $("out").textContent = "Nothing changed."; return; } moved.clear();
  const res = await post("/dials", body); if (res.error) { $("out").textContent = res.error; return; }
  radars[body.radar].dials = res.dials; $("out").textContent = "Saved. The next run uses these settings."; };
$("preview").onclick = async () => { $("out").textContent = "Building preview..."; const res = await post("/preview", {radar:$("radar").value});
  if (res.error) { $("out").textContent = res.error; return; }
  const ol = document.createElement("ol");
  for (const t of res.tracks) { const li = document.createElement("li"); const a = document.createElement("a");
    a.textContent = t.artist + " - " + (t.track || t.title); if (t.url) a.href = t.url; li.append(a);
    const s = document.createElement("small"); s.textContent = t.why; li.append(s); ol.append(li); }
  $("out").replaceChildren(ol); };
</script></body></html>"""


def make_handler(radar: Radar):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _local(self) -> bool:
            # Blocks DNS rebinding: a hostile page resolving its name to 127.0.0.1 still sends its own Host.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def do_GET(self):  # noqa: N802
            if not self._local():
                return self._send(403, b"forbidden", "text/plain")
            if self.path not in ("/", "/index.html"):
                return self._send(404, b"not found", "text/plain")
            data = json.dumps(radar.radars()).replace("</", "<\\/")  # keeps names from closing the script tag
            self._send(200, PAGE.replace("__RADARS__", data).encode(), "text/html; charset=utf-8")

        def do_POST(self):  # noqa: N802
            # A custom header forces a CORS preflight we never answer, so other websites can't drive this.
            if self.headers.get("X-Radar") != "1" or not self._local():
                return self._send(403, b'{"error":"forbidden"}', "application/json")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
                name = body.pop("radar")
                if self.path == "/dials":
                    result = radar.set_dials(name, **{k: body.get(k) for k in ("discovery", "variety", "freshness")})
                elif self.path == "/approve":
                    result = {"message": radar.approve(name, bool(body.get("approved", True)))}
                elif self.path == "/preview":
                    result = radar.preview(name)
                else:
                    return self._send(404, b'{"error":"not found"}', "application/json")
                self._send(200, json.dumps(result, default=str).encode(), "application/json")
            except Exception as exc:  # report to the page instead of dropping the connection
                self._send(400, json.dumps({"error": str(exc)}).encode(), "application/json")

        def log_message(self, *args):
            pass

    return Handler


def serve(port: int = 8765, open_browser: bool = True) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Radar()))
    url = f"http://127.0.0.1:{port}/"
    print(f"Music Radar settings at {url} (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
