"""
app/middleware/request_id.py
─────────────────────────────
L7: Injects a unique X-Request-ID header into every request and response.

- Reads X-Request-ID from incoming request if present (client-supplied).
- Generates a UUID if not present.
- Stores in request.state.request_id for use in logs and error responses.
- Echoes the ID back in the response header.

Allows correlating FastAPI API logs with Celery worker logs by passing
request_id into the Job record and worker log context.
"""
import uuid
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.requests import Request
from starlette.datastructures import MutableHeaders

REQUEST_ID_HEADER = "X-Request-ID"


class RequestIDMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)

        # Accept client-supplied ID or generate one
        request_id = request.headers.get(REQUEST_ID_HEADER) or str(uuid.uuid4())
        scope["state"] = scope.get("state", {})
        scope["state"]["request_id"] = request_id

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.append(REQUEST_ID_HEADER, request_id)
            await send(message)

        await self.app(scope, receive, send_with_id)
