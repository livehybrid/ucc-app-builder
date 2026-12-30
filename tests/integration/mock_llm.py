#!/usr/bin/env python3
"""A stand-in for an OpenAI-compatible provider (OpenRouter), for the Splunk integration tests.

The app is pointed at it through its own AI Provider setting (base_url). It records every
request's path, Authorization header and model so a test can see which key the app sent,
without trusting anything the app says about itself.

  POST .../chat/completions  -> one assistant message ("mock reply"), or an SSE stream when
                                the body asks for one. A key that contains "REJECTED" gets
                                401 instead, the way a provider refuses a revoked key.
  GET  .../models            -> an empty catalogue
  GET  /__mock/requests      -> the request log (JSON list)
  POST /__mock/reset         -> clear the log

Usage: python3 mock_llm.py <port>
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = []
LOCK = threading.Lock()


def _completion(model, stream):
    base = {"id": "chatcmpl-mock", "created": int(time.time()), "model": model or "mock"}
    if not stream:
        return {**base, "object": "chat.completion",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "mock reply"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}}
    return [
        {**base, "object": "chat.completion.chunk",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": "mock reply"}, "finish_reason": None}]},
        {**base, "object": "chat.completion.chunk",
         "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}},
    ]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # no request lines on stdout
        pass

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self, body):
        with LOCK:
            LOG.append({"method": self.command, "path": self.path,
                        "authorization": self.headers.get("Authorization", ""),
                        "model": (body or {}).get("model"), "stream": bool((body or {}).get("stream")),
                        "at": time.time()})

    def do_GET(self):
        if self.path.startswith("/__mock/requests"):
            with LOCK:
                return self._send(200, list(LOG))
        self._record(None)
        if self.path.rstrip("/").endswith("/models"):
            return self._send(200, {"data": []})
        return self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path.startswith("/__mock/reset"):
            with LOCK:
                LOG.clear()
            return self._send(200, {"ok": True})
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        self._record(body)
        if not self.path.rstrip("/").endswith("/chat/completions"):
            return self._send(404, {"error": {"message": "not found"}})
        if "REJECTED" in self.headers.get("Authorization", ""):
            return self._send(401, {"error": {"message": "Invalid API key", "code": 401}})
        out = _completion(body.get("model"), bool(body.get("stream")))
        if not body.get("stream"):
            return self._send(200, out)
        payload = "".join("data: %s\n\n" % json.dumps(c) for c in out) + "data: [DONE]\n\n"
        data = payload.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
