"""Regression: rejected requests must not leave an HTTP/1.1 body unread."""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from serve import Handler


class RejectionConnectionTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return (
                response.status,
                response.getheader("Connection"),
                response.will_close,
                json.loads(response.read()),
            )
        finally:
            connection.close()

    def test_rejected_post_closes_connection(self):
        status, header, closes, body = self.request("POST", "/unknown", b"ignored")
        self.assertEqual(status, 405)
        self.assertEqual(body["reason"], "method_not_allowed")
        self.assertEqual(header, "close")
        self.assertTrue(closes)

    def test_oversized_post_closes_without_reading_body(self):
        status, header, closes, body = self.request(
            "POST", "/khipu/verify", headers={"Content-Length": "16385"}
        )
        self.assertEqual(status, 413)
        self.assertEqual(body["reason"], "body_too_large")
        self.assertEqual(header, "close")
        self.assertTrue(closes)

    def test_plain_health_remains_reachability_only(self):
        status, _, _, body = self.request("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertIs(body["trace_context"], False)
        self.assertNotIn("span_exported", body)
