"""One-time local CLI ticket handoff; browsers receive short sessions, never long-lived Bearer credentials."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

TICKET_SECONDS = 60
SESSION_SECONDS = 8 * 3600
SESSION_HEADER = "X-PraxisMesh-Session"
WORKBENCH_HEADER = "X-PraxisMesh-Workbench"


class ExchangeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: str = Field(min_length=1, max_length=128)


class BrowserSessions:
    def __init__(self, bearer, origin_parser):
        self.secret = bearer.encode()
        self.parse_origin = origin_parser
        self.clock = time.time
        self.pending = {}
        self.lock = threading.Lock()

    def origin(self, request):
        scheme = "https" if request.url.scheme in {"https", "wss"} else "http"
        return self.parse_origin(str(request.url.replace(scheme=scheme, path="/", query="")))

    def same_origin(self, request, *, required=False):
        supplied = request.headers.get("origin")
        if not supplied:
            return not required
        try:
            return self.parse_origin(supplied) == self.origin(request)
        except ValueError:
            return False

    def digest(self, purpose, origin, nonce):
        value = f"{purpose}\0{origin!r}\0{nonce}".encode()
        return hmac.new(self.secret, value, hashlib.sha256).hexdigest()

    def cookie_name(self, request, session):
        return "praxismesh_session_" + self.digest("name", self.origin(request), session)[:20]

    def authenticated(self, request, *, session=None, websocket=False):
        session = session if session is not None else request.headers.get(SESSION_HEADER, "")
        if (not isinstance(session, str) or not 32 <= len(session) <= 128
                or not self.same_origin(request, required=websocket)):
            return False
        if not websocket and request.headers.get(WORKBENCH_HEADER) != "1":
            return False
        try:
            cookie = request.cookies.get(self.cookie_name(request, session), "")
            expiry, signature = cookie.split(".")
            if not expiry.isdecimal() or len(expiry) > 12:
                return False
            now = int(self.clock())
            if not now < int(expiry) <= now + SESSION_SECONDS:
                return False
            expected = self.digest("cookie:" + expiry, self.origin(request), session)
            return hmac.compare_digest(expected, signature)
        except (ValueError, TypeError):
            return False

    def install(self, app):
        @app.post("/api/auth/launch")
        def launch(request: Request):
            if request.state.auth_kind != "bearer":
                raise HTTPException(403, "Open through the local launcher; browser sessions cannot issue new login tickets")
            now = self.clock()
            with self.lock:
                self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
                if len(self.pending) >= 64:
                    raise HTTPException(429, "Too many pending login tickets; reopen the workbench later")
                ticket = secrets.token_urlsafe(32)
                self.pending[ticket] = (now + TICKET_SECONDS, self.origin(request))
            return {"path": "/#praxismesh-login=" + quote(ticket, safe=""), "expires_in": TICKET_SECONDS}

        @app.post("/api/auth/exchange")
        def exchange(request: Request, body: ExchangeInput):
            if (not self.same_origin(request, required=True)
                    or request.headers.get(WORKBENCH_HEADER) != "1"):
                raise HTTPException(403, "Login handoff accepts same-origin workbench requests only")
            with self.lock:
                entry = self.pending.pop(body.ticket, None)
            if entry is None or entry[0] <= self.clock() or entry[1] != self.origin(request):
                raise HTTPException(401, "Local login link expired or used; reopen with praxismesh open")
            session = secrets.token_urlsafe(32)
            expiry = str(int(self.clock()) + SESSION_SECONDS)
            cookie = expiry + "." + self.digest("cookie:" + expiry, self.origin(request), session)
            response = JSONResponse({"authenticated": True, "session": session, "expires_in": SESSION_SECONDS})
            response.set_cookie(self.cookie_name(request, session), cookie, httponly=True,
                                secure=request.url.scheme == "https", samesite="strict",
                                max_age=SESSION_SECONDS, path="/")
            return response

        @app.get("/api/auth/session")
        def session_status(request: Request):
            return {"authenticated": True, "method": request.state.auth_kind}

        @app.post("/api/auth/logout")
        def logout(request: Request):
            session = request.headers.get(SESSION_HEADER, "")
            response = JSONResponse({"authenticated": False})
            if session:
                response.delete_cookie(self.cookie_name(request, session), path="/",
                                       secure=request.url.scheme == "https", httponly=True, samesite="strict")
            return response
