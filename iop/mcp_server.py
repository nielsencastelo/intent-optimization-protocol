"""Local MCP server over stdio: newline-delimited JSON-RPC, standard library only."""
import argparse
import json
import sys
from pathlib import Path

from iop.domain import FLIGHTS, ORDERS
from iop.errors import IopError
from iop.executor import execute
from iop.intent import COUNT_GT_RANGE, LIMIT_RANGE, intent_fields
from iop.planner import Planner
from iop.store import Store

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
DOMAINS = {domain.table: domain for domain in (FLIGHTS, ORDERS)}
SERVER_INFO = {"name": "intent-optimization-protocol", "version": "0.1.0"}


def _integer(bounds):
    return {"type": "integer", "minimum": bounds[0], "maximum": bounds[1]}


def intent_schema(domain):
    return {
        "type": "object",
        "properties": {
            "version": {"type": "integer", "const": 1},
            "metric": {"type": "string", "const": domain.metric},
            domain.segment: {"type": "string", "enum": list(domain.segments)},
            domain.period: _integer(domain.period_range),
            "count_gt": _integer(COUNT_GT_RANGE) | {
                "description": f"Keep each {domain.group} with strictly more {domain.flag} "
                f"{domain.table} than this."
            },
            "limit": _integer(LIMIT_RANGE),
            "freshness": {"type": "string", "const": "exact"},
        },
        "required": sorted(intent_fields(domain)),
        "additionalProperties": False,
    }


def answer_schema(domain):
    return {
        "type": "object",
        "properties": {
            "version": {"type": "integer"},
            "snapshot": {"type": "integer"},
            "plan": {"type": "string", "enum": ["full", "hit", "repair"]},
            "rows": {
                "type": "array",
                "items": {"type": "array"},
                "description": f"[{domain.group}, {domain.flag} {domain.table}, total cents]",
            },
            "fallback_reason": {"type": ["string", "null"]},
        },
        "required": ["version", "snapshot", "plan", "rows", "fallback_reason"],
    }


REVISION_SCHEMA = {
    "type": "object",
    "properties": {"revision": {"type": "integer"}},
    "required": ["revision"],
}


def _tool(name, description, input_schema, output_schema):
    return {
        "name": name,
        "description": description,
        "inputSchema": input_schema,
        "outputSchema": output_schema,
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    }


def tools(domain):
    metric = domain.metric.replace("_", " ")
    return [
        _tool(
            "iop_query",
            f"Rank each {domain.group} by {metric}. Exact at the returned snapshot; may reuse "
            "or repair earlier work.",
            intent_schema(domain),
            answer_schema(domain),
        ),
        _tool(
            "iop_query_full",
            "Same answer as iop_query, always recomputed from the database.",
            intent_schema(domain),
            answer_schema(domain),
        ),
        _tool(
            "iop_revision",
            "Return the current data revision.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            REVISION_SCHEMA,
        ),
    ]


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Server:
    def __init__(self, store, planner):
        self._store = store
        self._planner = planner
        self._initialized = False

    def handle_line(self, line):
        """Return the response object, or None for notifications."""
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            return _error(None, -32700, "parse error")
        if (
            type(message) is not dict
            or message.get("jsonrpc") != "2.0"
            or type(message.get("method")) is not str
        ):
            return _error(None, -32600, "invalid request")
        if "id" not in message:
            return None
        request_id = message["id"]
        if type(request_id) not in (int, str):
            return _error(None, -32600, "invalid request id")
        try:
            params = message.get("params", {})
            if type(params) is not dict:
                raise RpcError(-32602, "params must be an object")
            result = self._dispatch(message["method"], params)
        except RpcError as error:
            return _error(request_id, error.code, str(error))
        except Exception as error:  # keep serving; details go to stderr only
            print(f"internal error: {error!r}", file=sys.stderr)
            return _error(request_id, -32603, "internal error")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method, params):
        if method == "ping":
            return {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            self._initialized = True
            return {
                "protocolVersion": (
                    requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                ),
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            }
        if not self._initialized:
            raise RpcError(-32600, "initialize first")
        if method == "tools/list":
            return {"tools": tools(self._store.domain)}
        if method == "tools/call":
            return self._call(params.get("name"), params.get("arguments", {}))
        raise RpcError(-32601, "method not found")

    def _call(self, name, arguments):
        try:
            if name == "iop_query":
                result = self._planner.answer(arguments)
            elif name == "iop_query_full":
                result = execute(self._store, arguments)
            elif name == "iop_revision":
                if arguments != {}:
                    raise RpcError(-32602, "iop_revision takes no arguments")
                with self._store.snapshot() as snapshot:
                    result = {"revision": snapshot.revision}
            else:
                raise RpcError(-32602, "unknown tool")
        except IopError as error:
            # Tool errors are visible to the model, so it can correct the intent.
            body = {"error": {"code": error.code, "message": str(error)}}
            return {"content": [_text(body)], "isError": True}
        return {"content": [_text(result)], "structuredContent": result, "isError": False}


def _text(value):
    return {"type": "text", "text": json.dumps(value, separators=(",", ":"))}


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def serve(server, source, target):
    for line in source:
        if line.strip():
            reply = server.handle_line(line)
            if reply is not None:
                target.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
                target.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=":memory:", help="SQLite path (default: in memory)")
    parser.add_argument("--domain", choices=DOMAINS, default="flights")
    parser.add_argument(
        "--load", type=Path, help="JSON file whose 'flights' or 'orders' fill an empty store"
    )
    parser.add_argument(
        "--repair-threshold",
        type=float,
        help="largest fraction of affected groups to repair; without it, always recompute",
    )
    args = parser.parse_args()
    with Store(args.db, DOMAINS[args.domain]) as store:
        if args.load:
            store.load(json.loads(args.load.read_text(encoding="utf-8"))[args.domain])
        planner = Planner(store, repair_threshold=args.repair_threshold)
        serve(Server(store, planner), sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
