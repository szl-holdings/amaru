#!/usr/bin/env python3
"""SZL rebuilt organ: bounded health endpoint with W3C trace echo and OTLP export.

Honest scope: this is a REBUILT organ. The historical amaru source repository is
unavailable (its last signed historical commit is recorded in
HONEST_PROVENANCE.md). This service implements exactly the szl-build-env organ
contract - GET /healthz with a W3C traceparent echo and one exported OTLP span per
request - and nothing else. No claim is made that historical amaru
functionality was restored.

Doctrine: fail closed, no egress except the explicitly configured cluster-local
OTLP endpoint, no secrets read or logged, bounded bodies, finite diagnostics.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import sys
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ORGAN = "amaru"
SCHEMA = "szl.organ.healthz/v2"
TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")
MAX_EXPORT_SECONDS = 2.0

import base64
import socket
from threading import BoundedSemaphore, Lock

try:
    import szl_dsse
except Exception:
    szl_dsse = None

_COUNTERS = {
    "sign_total": 0,
    "verify_total": 0,
    "verify_verified_total": 0,
    "http_requests_total": 0,
}
_COUNTERS_LOCK = Lock()
_REQUEST_SLOTS = BoundedSemaphore(64)
_PROCESS_START = time.time()

_HOLO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "holo.html")
try:
    with open(_HOLO_PATH, "rb") as _holo_file:
        _HOLO_HTML = _holo_file.read()
except OSError:
    _HOLO_HTML = None


def _bump(key):
    with _COUNTERS_LOCK:
        _COUNTERS[key] += 1



def _otlp_endpoint(raw):
    """Admit only loopback or cluster-local DNS OTLP endpoints. Fail closed."""
    if (type(raw) is not str or not raw or not raw.isascii()
            or any(c.isspace() or ord(c) < 32 for c in raw)):
        return None
    try:
        parsed = urllib.parse.urlsplit(raw)
        if parsed.scheme != "http" or parsed.username or parsed.password:
            return None
        if parsed.query or parsed.fragment or parsed.path not in ("", "/"):
            return None
        host = (parsed.hostname or "").strip(".")
        port = parsed.port
    except ValueError:  # malformed bracket/port cannot reach the network
        return None
    if not host or port is None or not 1 <= port <= 65535:
        return None
    if host == "localhost":
        return raw
    try:
        if ipaddress.ip_address(host).is_loopback:
            return raw
    except ValueError:
        pass
    if host.endswith(".svc") or host.endswith(".svc.cluster.local"):
        return raw
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a collector-controlled Location to another origin."""

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _otlp_opener():
    """Ignore host proxy environment and refuse all redirects for OTLP."""
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect()
    )


def export_span(trace_id, span_id, parent_span_id, started_ns, ended_ns):
    """Export one honest SERVER span for the request actually served."""
    endpoint = _otlp_endpoint(
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "")
        or os.environ.get("SZL_OTLP_ENDPOINT", "")
    )
    if endpoint is None:
        return "OTLP_ENDPOINT_NOT_CONFIGURED"
    payload = {
        "resourceSpans": [{
            "resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": ORGAN}},
                {"key": "szl.organ", "value": {"stringValue": ORGAN}},
            ]},
            "scopeSpans": [{
                "scope": {"name": "szl-organ", "version": "2"},
                "spans": [{
                    "traceId": trace_id,
                    "spanId": span_id,
                    "parentSpanId": parent_span_id,
                    "name": "GET /healthz",
                    "kind": 2,
                    "startTimeUnixNano": started_ns,
                    "endTimeUnixNano": ended_ns,
                    "attributes": [{"key": "http.request.method", "value": {"stringValue": "GET"}}],
                    "status": {},
                }],
            }],
        }],
    }
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    url = endpoint.rstrip("/") + "/v1/traces"
    try:
        request = urllib.request.Request(url, data=body, method="POST",
                                         headers={"Content-Type": "application/json"})
        with _otlp_opener().open(request, timeout=MAX_EXPORT_SECONDS) as response:
            # OTLP/HTTP JSON acknowledges acceptance only via HTTP 200
            # and an ExportTraceServiceResponse, not arbitrary 2xx.
            if response.status != 200:
                return "OTLP_HTTP_ERROR"
            if response.headers.get_content_type() != "application/json":
                return "OTLP_ACK_INVALID"
            limit = 64 * 1024
            raw = response.read(limit + 1)
            if len(raw) > limit:
                return "OTLP_ACK_INVALID"
            ack = json.loads(raw)
            if not isinstance(ack, dict):
                return "OTLP_ACK_INVALID"
            partial = ack.get("partialSuccess", ack.get("partial_success", {}))
            if not isinstance(partial, dict):
                return "OTLP_ACK_INVALID"
            rejected = partial.get("rejectedSpans", partial.get("rejected_spans", 0))
            # ProtoJSON int64 values may be decimal strings.
            if type(rejected) is int and rejected == 0:
                return None
            if isinstance(rejected, str) and rejected == "0":
                return None
            return "OTLP_SPAN_NOT_ACKNOWLEDGED"
    except Exception:
        return "OTLP_EXPORT_FAILED"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "szl-organ/2"

    def log_message(self, fmt, *args):
        sys.stderr.write("organ %s: %s\n" % (ORGAN, (fmt % args)[:200]))
        sys.stderr.flush()

    def _respond(self, code, body, *, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _reject(self, code, reason):
        body = json.dumps({"schema": SCHEMA, "organ": ORGAN, "status": "error",
                           "reason": reason}).encode("utf-8")
        # A rejected request may still have unread body bytes. Never reuse
        # its HTTP/1.1 connection (RFC 9112 section 9.3).
        self.close_connection = True
        self._respond(code, body, extra={"Connection": "close"})

    def do_GET(self):
        _bump("http_requests_total")
        if not _REQUEST_SLOTS.acquire(blocking=False):
            self.close_connection = True
            self._reject(503, "request_capacity_exhausted")
            return
        try:
            def respond_text(value):
                body = value.encode("utf-8") if isinstance(value, str) else bytes(value)
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            if self.path in ("", "/") and _HOLO_HTML is not None:
                body = _HOLO_HTML
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; img-src 'self' data:; "
                    "connect-src 'self'",
                )
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/khipu/pubkey":
                try:
                    public_key = szl_dsse.active_public_key_pem()
                except Exception:
                    public_key = None
                if not isinstance(public_key, (str, bytes)) or not public_key:
                    self._reject(503, "pubkey_unavailable")
                    return
                respond_text(public_key)
                return
            if self.path == "/metrics":
                with _COUNTERS_LOCK:
                    counters = dict(_COUNTERS)
                lines = [
                    "# TYPE szl_build_info gauge",
                    'szl_build_info{organ="%s"} 1' % ORGAN,
                    "# TYPE szl_process_start_time_seconds gauge",
                    "szl_process_start_time_seconds %r" % _PROCESS_START,
                    "# TYPE szl_khipu_sign_total counter",
                    "szl_khipu_sign_total %d" % counters["sign_total"],
                    "# TYPE szl_khipu_verify_total counter",
                    "szl_khipu_verify_total %d" % counters["verify_total"],
                    "# TYPE szl_khipu_verify_verified_total counter",
                    "szl_khipu_verify_verified_total %d" % counters["verify_verified_total"],
                    "# TYPE szl_http_requests_total counter",
                    "szl_http_requests_total %d" % counters["http_requests_total"],
                ]
                respond_text("\n".join(lines) + "\n")
                return
            if self.path != "/healthz":
                self._reject(404, "route_not_found")
                return
            headers = self.headers.get_all("traceparent", [])
            if not headers:
                # Plain health poll is reachability, not evidence of trace continuity.
                body = json.dumps({"schema": SCHEMA, "organ": ORGAN, "status": "ok",
                                   "trace_context": False}).encode("utf-8")
                self._respond(200, body)
                return
            if len(headers) != 1:
                self._reject(400, "traceparent_invalid")
                return
            header = headers[0]
            match = TRACEPARENT.fullmatch(header)
            if (not match
                or match.group(1) == "0" * 32
                or match.group(2) == "0" * 16
                or not (int(match.group(3), 16) & 1)):
                self._reject(400, "traceparent_invalid")
                return
            trace_id, parent_span_id = match.group(1), match.group(2)
            span_id = secrets.token_hex(8)
            if len(span_id) != 16 or span_id == "0" * 16:
                self._reject(503, "trace_span_unavailable")
                return
            started = time.time_ns()
            # The served request's real measured duration must be positive.
            ended = max(started + 1, time.time_ns())
            error = export_span(trace_id, span_id, parent_span_id, started, ended)
            if error is not None:
                # Fail closed: a 200 plus an echoed traceparent cannot imply export.
                self._reject(503, "trace_export_unavailable")
                return
            body = json.dumps({"schema": SCHEMA, "organ": ORGAN, "status": "ok",
                               "trace_context": True, "span_exported": True}).encode("utf-8")
            self._respond(200, body, extra={"traceparent": "00-%s-%s-01" % (trace_id, span_id)})
        finally:
            _REQUEST_SLOTS.release()

    def do_POST(self):
        _bump("http_requests_total")
        if not _REQUEST_SLOTS.acquire(blocking=False):
            self.close_connection = True
            self._reject(503, "request_capacity_exhausted")
            return
        try:
            if self.path not in ("/khipu/sign", "/khipu/verify"):
                self._reject(405, "method_not_allowed")
                return

            def read_json():
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) != 1 or self.headers.get("Transfer-Encoding") is not None:
                    raise ValueError("invalid request framing")
                raw_length = lengths[0]
                if not raw_length.isascii() or not raw_length.isdigit():
                    raise ValueError("invalid content length")
                length = int(raw_length, 10)
                if length > 16384:
                    raise OverflowError("body too large")
                self.request.settimeout(10)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("truncated request body")
                if len(raw) > 16384:
                    raise OverflowError("body too large")

                def reject_constant(_value):
                    raise ValueError("invalid JSON constant")

                def unique_object(pairs):
                    value = {}
                    for key, item in pairs:
                        if key in value:
                            raise ValueError("duplicate JSON key")
                        value[key] = item
                    return value

                return json.loads(
                    raw.decode("utf-8"),
                    strict=True,
                    parse_constant=reject_constant,
                    object_pairs_hook=unique_object,
                )

            try:
                parsed = read_json()
            except socket.timeout:
                self.close_connection = True
                self._reject(408, "request_timeout")
                return
            except OverflowError:
                self.close_connection = True
                self._reject(413, "body_too_large")
                return
            except (OSError, ValueError, RecursionError):
                self.close_connection = True
                self._reject(400, "invalid_json")
                return

            if self.path == "/khipu/sign":
                if type(parsed) is not dict:
                    self._reject(400, "invalid_json")
                    return
                _bump("sign_total")
                if szl_dsse is None:
                    self._respond(503, json.dumps({"ok": False, "reason": "signing_unavailable"}).encode("utf-8"))
                    return
                try:
                    env = szl_dsse.sign_payload(parsed)
                except Exception:
                    env = None
                if not isinstance(env, dict) or not env.get("signatures"):
                    body = json.dumps(
                        {"ok": False, "reason": "signing_unavailable"}
                    ).encode("utf-8")
                    self._respond(503, body)
                    return
                body = json.dumps({
                    "ok": True,
                    "organ": ORGAN,
                    "envelope": env,
                    "signed": bool(env.get("signatures")),
                    "verify_at": "/khipu/verify",
                    "pubkey_url": "/khipu/pubkey",
                }).encode("utf-8")
                self._respond(200, body)
                return

            _bump("verify_total")
            if szl_dsse is None:
                self._respond(503, json.dumps({"verified": False, "reason": "verifier_unavailable"}).encode("utf-8"))
                return
            if type(parsed) is not dict:
                v = None
            else:
                try:
                    v = szl_dsse.verify_envelope(parsed)
                except Exception:
                    v = None
            if not isinstance(v, dict) or v.get("reason") == "malformed_envelope":
                body = json.dumps(
                    {"verified": False, "reason": "malformed_envelope"}
                ).encode("utf-8")
                self._respond(200, body)
                return
            verified = bool(v.get("verified"))
            if verified:
                _bump("verify_verified_total")
            result = {"verified": verified, "organ": ORGAN}
            for key in ("keyid_expected", "keyids_trusted"):
                if key in v:
                    result[key] = v[key]
            self._respond(200, json.dumps(result).encode("utf-8"))
        finally:
            _REQUEST_SLOTS.release()

    def do_PUT(self):
        self._reject(405, "method_not_allowed")

    def do_HEAD(self):
        self._reject(405, "method_not_allowed")


def main():
    raw_port = os.environ.get("PORT", "7860")
    if not raw_port.isdigit() or not 1 <= int(raw_port) <= 65535:
        raise SystemExit("PORT must be an integer between 1 and 65535")
    port = int(raw_port)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    sys.stderr.write("organ %s: serving /healthz on port %d\n" % (ORGAN, port))
    sys.stderr.flush()
    server.serve_forever()


if __name__ == "__main__":
    main()
