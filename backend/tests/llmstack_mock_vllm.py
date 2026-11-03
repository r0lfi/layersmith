"""A stand-in for one vLLM OpenAI server, for testing the LLM Inference Stack without a GPU.

It answers like vLLM's API (/health, /v1/models, /v1/chat/completions with
and without streaming, /metrics) and says which model it is in every answer,
so a test can see where the router sent a request:

    python3 llmstack_mock_vllm.py --name coding --port 8000

Standard library only: it runs in any image with Python 3.
"""

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_handler(name: str):
    counters = {"requests": 0}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _json(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/v1/models":
                self._json(200, {"object": "list", "data": [{"id": name, "object": "model", "owned_by": "vllm",
                                                             "max_model_len": 8192}]})
            elif self.path == "/metrics":
                text = (f'vllm:num_requests_running{{model_name="{name}",engine="0"}} 0\n'
                        f'vllm:request_success_total{{model_name="{name}",engine="0"}} {counters["requests"]}\n')
                data = text.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; version=0.0.4")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self._json(404, {"error": {"message": f"not found: {self.path}"}})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            try:
                request = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": {"message": "invalid JSON"}})
            if self.path != "/v1/chat/completions":
                return self._json(404, {"error": {"message": f"not found: {self.path}"}})
            if request.get("model") != name:
                return self._json(404, {"error": {"message": f"The model `{request.get('model')}` does not exist.",
                                                  "type": "NotFoundError", "code": 404}})
            counters["requests"] += 1
            text = f"answer from {name}"
            created = int(time.time())
            if request.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for index, piece in enumerate(["answer ", "from ", name]):
                    chunk = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": created,
                             "model": name, "choices": [{"index": 0, "delta": {"content": piece},
                                                         "finish_reason": None}]}
                    self._chunk(f"data: {json.dumps(chunk)}\n\n")
                done = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": created, "model": name,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                self._chunk(f"data: {json.dumps(done)}\n\n")
                self._chunk("data: [DONE]\n\n")
                self.wfile.write(b"0\r\n\r\n")
                return
            prompt = sum(len(str(m.get("content", "")).split()) for m in request.get("messages", []))
            self._json(200, {"id": "chatcmpl-mock", "object": "chat.completion", "created": created, "model": name,
                             "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                          "finish_reason": "stop"}],
                             "usage": {"prompt_tokens": prompt, "completion_tokens": 3,
                                       "total_tokens": prompt + 3}})

        def _chunk(self, text: str) -> None:
            data = text.encode()
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

    return Handler


def serve(name: str, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(name))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    serve(args.name, args.port).serve_forever()
