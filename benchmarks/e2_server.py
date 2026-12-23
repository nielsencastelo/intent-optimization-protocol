"""MCP server for the E2 benchmark: the production tools plus read-only SQL.

`sql_query` is a control condition; the IOP contract does not accept SQL. Here `iop_query`
and `iop_query_full` still advertise the long intent of contract v0.1, so that the
conditions of D08 stay the same. `iop_query_compact` advertises the current contract.
"""
import argparse
import sqlite3
import sys
from pathlib import Path
from time import monotonic

from iop.domain import FLIGHTS
from iop.intent import constant_fields
from iop.mcp_server import Server, _text, _tool, answer_schema, intent_schema, serve
from iop.planner import Planner
from iop.store import Store

SQL_SECONDS = 5
MAX_ROWS = 1_000
ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}

SQL_TOOL = _tool(
    "sql_query",
    "Run one read-only SQLite SELECT statement and return its rows. Table: "
    "flights(flight_id INTEGER, passenger TEXT, destination TEXT, year INTEGER, "
    "cents INTEGER, completed INTEGER 0 or 1). A partial covering index on (destination, year, "
    "passenger, cents) WHERE completed = 1 makes grouping by passenger fast. Aggregate, sort "
    "and limit in SQL.",
    {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    },
    {"type": "object", "properties": {"rows": {"type": "array"}}, "required": ["rows"]},
)


CONSTANTS = constant_fields(FLIGHTS)
COMPACT_TOOL = _tool(
    "iop_query_compact",
    f"Rank each {FLIGHTS.group} by {FLIGHTS.metric.replace('_', ' ')}. Exact at the returned "
    "snapshot; may reuse or repair earlier work.",
    intent_schema(FLIGHTS),
    answer_schema(FLIGHTS),
)


def long_schema(domain):
    """The intent of contract v0.1, with its constant fields in their original order."""
    schema = intent_schema(domain)
    version, metric, freshness = (
        {name: {"type": "integer" if name == "version" else "string", "const": value}}
        for name, value in constant_fields(domain).items()
    )
    properties = version | metric | schema["properties"] | freshness
    return schema | {"properties": properties, "required": sorted(properties)}


class ReadOnlySql:
    """Model-written SQL: read-only file, SELECT only, bounded time, rows and value size."""

    def __init__(self, path, seconds=SQL_SECONDS):
        self._seconds = seconds
        self._deadline = 0
        self._db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
        self._db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 100_000)
        self._db.set_authorizer(
            lambda action, *_: sqlite3.SQLITE_OK if action in ALLOWED else sqlite3.SQLITE_DENY
        )
        self._db.set_progress_handler(lambda: monotonic() > self._deadline, 10_000)

    def run(self, query):
        self._deadline = monotonic() + self._seconds
        cursor = self._db.execute(query)
        try:
            rows = cursor.fetchmany(MAX_ROWS + 1)
        finally:
            cursor.close()
        if len(rows) > MAX_ROWS:
            raise ValueError(f"more than {MAX_ROWS} rows")
        return [list(row) for row in rows]

    def close(self):
        self._db.close()


class BenchmarkServer(Server):
    def __init__(self, store, planner, sql):
        super().__init__(store, planner)
        self._sql = sql

    def _dispatch(self, method, params):
        result = super()._dispatch(method, params)
        if method == "tools/list":
            for tool in result["tools"]:
                if tool["name"] in ("iop_query", "iop_query_full"):
                    tool["inputSchema"] = long_schema(FLIGHTS)
            result["tools"] += [SQL_TOOL, COMPACT_TOOL]
        return result

    def _call(self, name, arguments):
        if name == "iop_query_compact":
            if type(arguments) is not dict or CONSTANTS.keys() & arguments.keys():
                body = {"error": {"code": "invalid_intent", "message": "unexpected fields"}}
                return {"content": [_text(body)], "isError": True}
            return super()._call("iop_query", arguments)
        if name != "sql_query":
            return super()._call(name, arguments)
        try:
            if type(arguments) is not dict or set(arguments) != {"query"}:
                raise ValueError("sql_query takes one argument: query")
            result = {"rows": self._sql.run(arguments["query"])}
            content = [_text(result)]
        except (sqlite3.Error, sqlite3.Warning, ValueError, TypeError) as error:
            body = {"error": {"code": "sql_error", "message": str(error)}}
            return {"content": [_text(body)], "isError": True}
        return {"content": content, "structuredContent": result, "isError": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--repair-threshold", type=float, required=True)
    parser.add_argument("--policy", choices=("adaptive", "full"), default="adaptive")
    args = parser.parse_args()
    with Store(args.db, FLIGHTS) as store:
        planner = Planner(store, args.policy, args.repair_threshold)
        sql = ReadOnlySql(args.db)
        try:
            serve(BenchmarkServer(store, planner, sql), sys.stdin.buffer, sys.stdout.buffer)
        finally:
            sql.close()


if __name__ == "__main__":
    main()
