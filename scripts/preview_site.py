"""Preview the website at http://localhost:8090, always showing the latest files.

`python3 -m http.server` lets the browser keep old styles, so changes seem not to appear.
"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE = Path(__file__).parents[1] / "site"
PORT = 8090


class NoCache(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


if __name__ == "__main__":
    print(f"Website preview: http://localhost:{PORT} (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), partial(NoCache, directory=SITE)).serve_forever()
