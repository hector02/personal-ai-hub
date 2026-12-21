"""HTTP response handling when a client disconnects."""
import unittest
from unittest.mock import Mock

from hub import Handler


class ResponseWrites(unittest.TestCase):
    def handler(self):
        h = Handler.__new__(Handler)
        h.send_response = Mock()
        h.send_header = Mock()
        h.end_headers = Mock()
        h.wfile = Mock()
        h.close_connection = False
        return h

    def test_body_disconnect(self):
        for error in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            with self.subTest(error=error):
                h = self.handler()
                h.wfile.write.side_effect = error("disconnected")
                h.send({"ok": True})
                self.assertTrue(h.close_connection)
                h.wfile.write.assert_called_once()

    def test_header_disconnect(self):
        h = self.handler()
        h.end_headers.side_effect = ConnectionAbortedError("disconnected")
        h.send({"ok": True})
        self.assertTrue(h.close_connection)
        h.wfile.write.assert_not_called()

    def test_other_errors_propagate(self):
        h = self.handler()
        h.wfile.write.side_effect = OSError("unexpected")
        with self.assertRaisesRegex(OSError, "unexpected"):
            h.send({"ok": True})

    def test_regular_response(self):
        h = self.handler()
        h.send({"error": "Unauthorized"}, 403)
        h.send_response.assert_called_once_with(403)
        h.wfile.write.assert_called_once_with(b'{"error": "Unauthorized"}')
        self.assertFalse(h.close_connection)
