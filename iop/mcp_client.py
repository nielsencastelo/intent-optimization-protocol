"""Minimal MCP client over stdio. Counts transport bytes for the experiments."""
import json
import queue
import subprocess
import threading
from time import monotonic

from iop.mcp_server import PROTOCOL_VERSIONS


class McpError(Exception):
    pass


class StdioClient:
    def __init__(self, command, cwd=None, timeout=30):
        self._timeout = timeout
        self.bytes_sent = 0
        self.bytes_received = 0
        self._next_id = 0
        self._process = subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        # Pipes have no portable read timeout, so a thread feeds a queue.
        self._lines = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        try:
            self.server = self.request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSIONS[0],
                    "capabilities": {},
                    "clientInfo": {"name": "iop-client", "version": "0.1.0"},
                },
            )
            if self.server["protocolVersion"] not in PROTOCOL_VERSIONS:
                raise McpError("unsupported protocol version")
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        """Closing stdin ends the server. It is killed only if it does not exit."""
        try:
            self._process.stdin.close()
        except OSError:
            pass  # the server has already exited
        try:
            self._process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._reader.join()
        self._process.stdout.close()

    def _read(self):
        for line in self._process.stdout:
            self._lines.put(line)
        self._lines.put(b"")  # end of stream

    def _send(self, message):
        line = json.dumps(message, separators=(",", ":")).encode() + b"\n"
        self._process.stdin.write(line)
        self._process.stdin.flush()
        self.bytes_sent += len(line)

    def request(self, method, params):
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        deadline = monotonic() + self._timeout
        while True:
            try:
                line = self._lines.get(timeout=max(0, deadline - monotonic()))
            except queue.Empty:
                raise McpError(f"no reply to {method} in {self._timeout} s") from None
            if not line:
                self._lines.put(b"")  # keep later calls from waiting
                raise McpError("the server closed the connection")
            self.bytes_received += len(line)
            reply = json.loads(line)
            if reply.get("id") == self._next_id:
                break
        if "error" in reply:
            raise McpError(f"{reply['error']['code']}: {reply['error']['message']}")
        return reply["result"]

    def list_tools(self):
        return self.request("tools/list", {})["tools"]

    def call_tool(self, name, arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})
