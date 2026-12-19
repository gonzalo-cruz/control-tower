"""Minimal stdlib health server used until the FastAPI app exists."""

from http.server import BaseHTTPRequestHandler, HTTPServer


class HealthHandler(BaseHTTPRequestHandler):
    """Respond 200 OK to every GET request for container liveness."""

    def do_GET(self) -> None:
        """Return a small JSON health payload."""
        body = b'{"status":"ok","service":"api-stub"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        """Silence per-request access logs."""
        return


if __name__ == "__main__":
    # Bind all interfaces: this stub runs inside a container behind a port map.
    HTTPServer(("0.0.0.0", 8000), HealthHandler).serve_forever()  # noqa: S104
