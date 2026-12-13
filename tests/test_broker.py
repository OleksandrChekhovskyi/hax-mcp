from __future__ import annotations

import socket
import threading
import unittest
from unittest import mock

from support import McpTestCase

from hax_mcp import broker, stdio


class ShutdownTests(McpTestCase):
    def test_shutdown_waits_for_closes_underway(self) -> None:
        path = str(self.root / "broker.sock")
        listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(listener.close)
        listener.bind(path)
        listener.listen()
        instance = broker.Broker(listener, path)
        closing, released = threading.Event(), threading.Event()
        self.addCleanup(released.set)

        def close() -> None:
            closing.set()
            released.wait(5)

        process = mock.create_autospec(stdio.ServerProcess, instance=True)
        process.exited = None
        process.close.side_effect = close
        instance.instances[("local", "/project")] = process
        stop = threading.Thread(target=instance.stop, args=(None, None))
        stop.start()
        self.addCleanup(stop.join, 5)
        self.assertTrue(closing.wait(5))
        shutdown = threading.Thread(target=instance.shutdown)
        shutdown.start()
        shutdown.join(0.1)
        self.assertTrue(shutdown.is_alive())
        released.set()
        shutdown.join(5)
        self.assertFalse(shutdown.is_alive())


if __name__ == "__main__":
    unittest.main()
