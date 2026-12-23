import json
import sys
import unittest
from pathlib import Path

from iop.mcp_client import McpError, StdioClient
from iop.mcp_server import Server
from iop.planner import Planner
from tests.test_baseline import INTENT, StoreCase

ROOT = Path(__file__).parents[1]


class SubprocessTest(unittest.TestCase):
    def test_discovery_and_calls(self):
        command = [sys.executable, "-m", "iop.mcp_server", "--load", "fixtures/scenarios.json"]
        with StdioClient(command, cwd=ROOT) as client:
            self.assertEqual(client.server["serverInfo"]["name"], "intent-optimization-protocol")
            self.assertEqual(
                [tool["name"] for tool in client.list_tools()],
                ["iop_query", "iop_query_full", "iop_revision"],
            )
            for name, plan in (("iop_query", "full"), ("iop_query", "hit"),
                               ("iop_query_full", "full")):
                result = client.call_tool(name, INTENT)
                self.assertFalse(result["isError"])
                answer = result["structuredContent"]
                self.assertEqual(answer["plan"], plan)
                self.assertEqual(answer["rows"], [["A", 2, 1000], ["B", 2, 1000]])
                self.assertEqual(json.loads(result["content"][0]["text"]), answer)
            compact = {k: INTENT[k] for k in ("destination", "year", "count_gt", "limit")}
            advertised = client.list_tools()[0]["inputSchema"]
            self.assertEqual(set(advertised["properties"]), set(compact))
            # The same cache entry serves both forms of the intent.
            self.assertEqual(
                client.call_tool("iop_query", compact)["structuredContent"]["plan"], "hit"
            )
            self.assertEqual(
                client.call_tool("iop_revision", {})["structuredContent"], {"revision": 0}
            )
            invalid = client.call_tool("iop_query", INTENT | {"sql": "DROP TABLE flights"})
            self.assertTrue(invalid["isError"])
            self.assertIn("invalid_intent", invalid["content"][0]["text"])
            with self.assertRaises(McpError):
                client.call_tool("unknown", {})
            self.assertGreater(client.bytes_sent, 0)
            self.assertGreater(client.bytes_received, 0)


class TimeoutTest(unittest.TestCase):
    def test_silent_server(self):
        command = [sys.executable, "-c", "import sys; sys.stdin.read()"]
        with self.assertRaisesRegex(McpError, "no reply"):
            StdioClient(command, timeout=0.2)

    def test_server_that_exits(self):
        with self.assertRaises((McpError, OSError)):
            StdioClient([sys.executable, "-c", ""], timeout=20)


class ProtocolTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.server = Server(self.store, Planner(self.store))

    def send(self, method, **extra):
        return self.server.handle_line(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": method} | extra)
        )

    def test_errors(self):
        self.assertEqual(self.server.handle_line(b"{")["error"]["code"], -32700)
        self.assertEqual(self.server.handle_line(b"\xff")["error"]["code"], -32700)
        self.assertEqual(self.server.handle_line(b"[]")["error"]["code"], -32600)
        self.assertEqual(self.send("tools/list")["error"]["code"], -32600)
        self.send("initialize", params={"protocolVersion": "2025-06-18"})
        self.assertEqual(self.send("missing")["error"]["code"], -32601)
        self.assertEqual(self.send("tools/list", params=[])["error"]["code"], -32602)

    def test_version_negotiation(self):
        for requested, expected in (("2025-06-18", "2025-06-18"), ("1999-01-01", "2025-11-25")):
            reply = self.send("initialize", params={"protocolVersion": requested})
            self.assertEqual(reply["result"]["protocolVersion"], expected)

    def test_notifications_get_no_reply(self):
        line = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertIsNone(self.server.handle_line(line))


if __name__ == "__main__":
    unittest.main()
