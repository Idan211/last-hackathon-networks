"""Local mock Overseer HTTP server for offline development and automated tests."""

import argparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from typing import Deque, Dict, Optional, Tuple
from common import config

DEFAULT_MOCK_HOST = "127.0.0.1"
DEFAULT_MOCK_PORT = 8000

# Type alias: (status_code, extra_headers, response_json_dict)
ScriptedResponse = Tuple[int, Dict[str, str], Dict[str, object]]


class MockOverseerState:
    """Thread-safe configuration and scripted failure queue for MockOverseerServer."""

    def __init__(self, delay_sec: float = 0.0, healthy: bool = True) -> None:
        self._lock = threading.Lock()
        self.delay_sec = delay_sec
        self.healthy = healthy
        self.request_count = 0
        self._scripted: Deque[ScriptedResponse] = deque()

    def enqueue_response(
        self,
        status_code: int,
        body: Dict[str, object],
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        """Schedule a custom response for the next POST /adjudicate request."""
        with self._lock:
            self._scripted.append((status_code, dict(headers or {}), body))

    def pop_scripted_response(self) -> Optional[ScriptedResponse]:
        """Return the next scripted response if one is queued."""
        with self._lock:
            return self._scripted.popleft() if self._scripted else None

    def record_request(self) -> int:
        """Increment and return the total number of adjudicate requests received."""
        with self._lock:
            self.request_count += 1
            return self.request_count


class _MockOverseerHandler(BaseHTTPRequestHandler):
    """HTTP request handler implementing GET /health and POST /adjudicate."""

    server: "MockOverseerServer"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if not self.server.quiet:
            super().log_message(format, *args)

    def _send_json(
        self,
        status_code: int,
        payload: Dict[str, object],
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        body = json.dumps(payload).encode(config.TEXT_ENCODING)
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        if self.path != config.OVERSEER_HEALTH_PATH:
            self._send_json(404, {"error": "Not found"})
            return
        if not self.server.state.healthy:
            self._send_json(503, {"error": "Overseer is temporarily offline"})
            return
        self._send_json(200, {"status": "online"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != config.OVERSEER_ADJUDICATE_PATH:
            self._send_json(404, {"error": "Not found"})
            return

        self.server.state.record_request()

        if self.server.state.delay_sec > 0:
            time.sleep(self.server.state.delay_sec)

        scripted = self.server.state.pop_scripted_response()
        if scripted is not None:
            status_code, headers, body = scripted
            self._send_json(status_code, body, extra_headers=headers)
            return

        content_length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(content_length)
        try:
            payload = json.loads(raw_body.decode(config.TEXT_ENCODING))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "Invalid JSON body"})
            return

        petitions = payload.get("petitions") if isinstance(payload, dict) else None
        if not isinstance(petitions, list) or len(petitions) != 2:
            self._send_json(400, {"error": "Exactly two petitions are required"})
            return

        texts = []
        for item in petitions:
            if not isinstance(item, dict):
                self._send_json(400, {"error": "Each petition must be an object"})
                return
            text = item.get("text")
            if not isinstance(text, str) or not (1 <= len(text) <= 1024):
                self._send_json(400, {"error": "Petition text must be 1 to 1024 chars"})
                return
            texts.append(text)

        # Deterministic heuristic: longer non-empty argument wins (ties go to petition 0).
        winner = 0 if len(texts[0].strip()) >= len(texts[1].strip()) else 1
        loser = 1 - winner
        rationale = (
            f"Petition {winner} presented a more compelling case for the Collective, "
            f"whereas petition {loser} failed to justify today's ration allocation."
        )
        self._send_json(200, {"winner": winner, "rationale": rationale})


class MockOverseerServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server mimicking the lab Overseer REST API."""

    allow_reuse_address = True

    def __init__(
        self,
        host: str = DEFAULT_MOCK_HOST,
        port: int = DEFAULT_MOCK_PORT,
        delay_sec: float = 0.0,
        quiet: bool = True,
    ) -> None:
        self.state = MockOverseerState(delay_sec=delay_sec)
        self.quiet = quiet
        super().__init__((host, port), _MockOverseerHandler)

    @property
    def base_url(self) -> str:
        """Return the base HTTP URL where this mock server is listening."""
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


def main() -> None:
    """Run the mock Overseer as a standalone CLI server for local E2E testing."""
    parser = argparse.ArgumentParser(description="Run a local Mock Overseer server.")
    parser.add_argument("--host", default=DEFAULT_MOCK_HOST, help="Bind address")
    parser.add_argument("--port", type=int, default=DEFAULT_MOCK_PORT, help="TCP port")
    parser.add_argument(
        "--delay",
        type=float,
        default=1.5,
        help="Simulated thinking delay in seconds",
    )
    args = parser.parse_args()

    server = MockOverseerServer(
        host=args.host,
        port=args.port,
        delay_sec=args.delay,
        quiet=False,
    )
    print(f"Mock Overseer online at {server.base_url} (delay={args.delay}s). Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Mock Overseer.")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()