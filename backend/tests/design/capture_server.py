from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer

PAGES = {
    "/": "<main data-testid='ready'>Ready</main>",
    "/abort": (
        "<main data-testid='ready'>Loading</main>"
        "<script>fetch('/offline').catch(() => "
        "document.querySelector('[data-testid=ready]').textContent = 'Offline')</script>"
    ),
    "/form": (
        "<form action='/submitted'><label>Name<input aria-label='Name'></label>"
        "<button type='button' onclick='this.nextElementSibling.hidden=false'>Save</button>"
        "<p data-testid='status' hidden>Saved</p></form>"
    ),
    "/hang": ("<main data-testid='ready'>Loading</main><script>fetch('/slow')</script>"),
    "/json": (
        "<main data-testid='ready'>Loading</main>"
        "<script>fetch('/answer').then(r => r.json().then(data => "
        "document.querySelector('[data-testid=ready]').textContent = data.answer || data.error))"
        ".catch(() => document.querySelector('[data-testid=ready]').textContent = 'Answer error')"
        "</script>"
    ),
    "/login-redirect": "<main data-testid='ready'>Ready</main>",
    "/never": "<main data-testid='not-ready'>Never ready</main>",
    "/random": (
        "<main data-testid='ready'><p data-testid='date'></p>"
        "<p data-testid='random'></p><p data-testid='kind'></p></main>"
        "<script>const value = Math.random();"
        "document.querySelector('[data-testid=random]').textContent = value;"
        "document.querySelector('[data-testid=kind]').textContent = typeof value;"
        "document.querySelector('[data-testid=date]').textContent = "
        "new Date().toISOString().slice(0, 10)</script>"
    ),
    "/submitted": "<main data-testid='submitted'>Submitted</main>",
    "/unstable": (
        "<main data-testid='ready'>Stable</main>"
        "<script>let tick = 0; requestAnimationFrame(function change() { "
        "document.querySelector('[data-testid=ready]').textContent = String(++tick); "
        "requestAnimationFrame(change); });</script>"
    ),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.split("?")[0] == "/login-redirect":
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        body = PAGES.get(self.path.split("?")[0], "<main data-testid='ready'>Ready</main>")
        self.send_response(500 if self.path.split("?")[0] == "/error" else 200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(
            (
                "<html><body>" + body + "<script>console.error('diagnostic message');"
                "fetch('http://outside.invalid/probe?private=1').catch(()=>{});"
                "</script></body></html>"
            ).encode()
        )

    def do_POST(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"answer":"posted"}')

    def log_message(self, format: str, *_args: object):
        pass


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
