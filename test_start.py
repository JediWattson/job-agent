import errno
import io
import threading
import unittest
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import workspace


class StartupTests(unittest.TestCase):
    def test_second_start_leaves_workspace_running(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), workspace.Handler) as server:
            port = server.server_port
            host = f"127.0.0.1:{port}"
            with patch.multiple(workspace, PORT=port, HOST=host, BASE=f"http://{host}"):
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with redirect_stdout(io.StringIO()) as output:
                        workspace.serve()
                    self.assertIn(f"already running at http://{host}", output.getvalue())
                    self.assertTrue(workspace.workspace_running())
                    # Simulate a different HTTP service by rejecting the Host header.
                    with patch.object(workspace, "HOST", "unrelated"):
                        with self.assertRaisesRegex(SystemExit, "could not verify"):
                            workspace.serve()
                finally:
                    server.shutdown()
                    thread.join()

    def test_unrelated_errors_propagate(self):
        error = OSError(errno.EACCES, "permission denied")
        with patch.object(workspace, "ThreadingHTTPServer", side_effect=error):
            with self.assertRaises(PermissionError):
                workspace.serve()
