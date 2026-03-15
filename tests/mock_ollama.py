"""
tests/mock_ollama.py
─────────────────────
Lightweight fake Ollama server for testing.

Starts a real HTTP server on localhost:11435 that returns instant
valid-enough responses for all 9 pipeline layers.

Usage in conftest: set settings.ollama_host to http://localhost:11435
before running the pipeline. All sync services pick it up automatically.

Response strategy per endpoint:
  POST /api/chat  → returns a minimal valid JSON response based on prompt content
  GET  /api/tags  → returns a fake model list
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer


def _make_response(prompt: str) -> str:
    """
    Return a minimal valid response based on what the prompt is asking for.
    Detects the layer from keywords in the prompt.
    """
    p = prompt.lower()

    # L1 — clause detection: expects {"found": bool, "confidence": float}
    if "does this contract" in p or "clause present" in p or "found" in p and "confidence" in p:
        return json.dumps({"found": True, "confidence": 0.85})

    # L2 — extraction: expects verbatim text
    if "extract" in p and ("verbatim" in p or "exact text" in p or "quote" in p):
        return "The parties agree to the terms set forth herein."

    # L3 — risk scoring: expects {"risk_score": int, "rationale": str}
    if "risk" in p and ("score" in p or "rate" in p or "assess" in p):
        return json.dumps({"risk_score": 45, "rationale": "Standard clause with moderate exposure."})

    # Executive summary
    if "executive summary" in p or "summarise" in p or "summarize" in p:
        return "This contract presents moderate risk. Key concerns include missing indemnification and IP ownership clauses."

    # L4 — playbook verdict: expects {"verdict": str, "deviation": str}
    if "playbook" in p or "verdict" in p or "acceptable" in p or "unfavourable" in p:
        return json.dumps({"verdict": "ACCEPTABLE", "deviation": "Minor deviation from standard position."})

    # Negotiation summary
    if "negotiation" in p and "summary" in p:
        return "Focus negotiation on indemnification and IP ownership clauses."

    # L5 — redline: expects suggested replacement text
    if "redline" in p or "suggest" in p or "rewrite" in p or "replacement" in p:
        return "The liability of either party shall not exceed the fees paid in the preceding 12 months."

    # L6 — obligations: expects JSON list
    if "obligation" in p or "duty" in p or "responsible" in p:
        return json.dumps([{
            "obligation_text": "Payment due within 30 days of invoice.",
            "obligation_type": "PAYMENT",
            "obligated_party": "PARTY_A",
            "due_date": None,
            "trigger_condition": "Upon receipt of invoice",
            "severity": "HIGH",
            "is_recurring": True,
        }])

    # L9 — negotiation opening statement
    if "opening statement" in p or "negotiation position" in p or "stance" in p:
        return "We seek balanced terms that protect both parties' interests while maintaining commercial flexibility."

    # Default fallback
    return "Acknowledged. The clause appears standard and acceptable."


class MockOllamaHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # suppress access logs

    def do_GET(self):
        if self.path == "/api/tags":
            body = json.dumps({
                "models": [{"name": "qwen2.5:1.5b"}, {"name": "phi4-mini:latest"}]
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", len(body))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        length  = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length)) if length else {}

        # Extract prompt from messages
        messages = payload.get("messages", [])
        full_prompt = " ".join(m.get("content", "") for m in messages)
        response_text = _make_response(full_prompt)

        body = json.dumps({
            "model":   payload.get("model", "qwen2.5:1.5b"),
            "message": {"role": "assistant", "content": response_text},
            "done":    True,
        }).encode()

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)


_server: HTTPServer | None = None
_thread: threading.Thread | None = None
MOCK_URL = "http://127.0.0.1:11435"


def start() -> str:
    """Start the mock server in a background thread. Returns the base URL."""
    global _server, _thread
    if _server is not None:
        return MOCK_URL
    _server = HTTPServer(("127.0.0.1", 11435), MockOllamaHandler)
    _thread = threading.Thread(target=_server.serve_forever, daemon=True)
    _thread.start()
    return MOCK_URL


def stop():
    global _server, _thread
    if _server:
        _server.shutdown()
        _server = None
        _thread = None
