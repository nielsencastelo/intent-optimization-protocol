"""E2 pilot: natural-language questions answered end to end by a local model.

Every method gets the same questions, model, limits and MCP server, with its own copy of the
data. The clock runs from the question to a validated structured answer, retries included.
Requires Ollama with the model installed, and Docker for the two code conditions.
"""
import argparse
import json
import platform
import random
import sqlite3
import sys
import tempfile
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from benchmarks import sandbox
from benchmarks.bootstrap import MIN_SEQUENCES, ratio_interval
from benchmarks.e1 import INTENT, PILOT_SEEDS, Workload
from benchmarks.replay import apply_events, elapsed_ms, git, percentile
from iop.executor import execute
from iop.mcp_client import StdioClient
from iop.store import FlightStore
from oracle import reference

ROOT = Path(__file__).parents[1]
OLLAMA = "http://127.0.0.1:11434"
PROMPT_VERSION = 3  # earlier versions misled the code conditions; see docs/iop/discovery/D08
MAX_ATTEMPTS = 3
CITIES = {"LON": "London", "PAR": "Paris", "DUB": "Dublin"}

# method -> (MCP tool, whether the model reaches it through code)
METHODS = {
    "iop": ("iop_query", False),
    "iop_compact": ("iop_query_compact", False),
    "compact_full": ("iop_query_compact", False),  # same prompt, but always recomputes
    "intent_full": ("iop_query_full", False),
    "sql": ("sql_query", False),
    "code_sql": ("sql_query", True),
    "code_iop": ("iop_query", True),
}
CONTROL = "code_sql"
DEFAULT_METHODS = [name for name in METHODS if name != "compact_full"]  # as in D08
LOGGED = ("iop", "iop_compact", "code_iop")  # only these pay for the change log

SYSTEM = (
    "You answer questions about flights by calling the available tool once. Do not explain. "
    "Destinations are LON (London), PAR (Paris) and DUB (Dublin). Only completed flights "
    "count. Spend is the sum of cents. The answer is a list of rows [passenger, number of "
    "completed flights, total cents], sorted by total cents descending, then by passenger "
    "ascending."
)
# Pilot wording only. A confirmatory run needs new paraphrases.
QUESTIONS = (
    "Which {limit} passengers spent the most on completed flights to {city} in {year}, among "
    "those with more than {n} completed flights there?",
    "Top {limit} passengers by total spend on completed {city} flights in {year}. Only include "
    "passengers with more than {n} of those flights.",
    "For {year}, rank passengers by how much they spent flying to {city}. Keep those with at "
    "least {n_plus_1} completed flights and show the first {limit}.",
    "I need the {limit} highest-spending passengers to {city} during {year}, counting only "
    "people who completed more than {n} flights to it.",
)


def ask_in_words(intent, rng):
    return rng.choice(QUESTIONS).format(
        limit=intent["limit"], city=CITIES[intent["destination"]], year=intent["year"],
        n=intent["count_gt"], n_plus_1=intent["count_gt"] + 1,
    )


def plan_sequence(workload, steps, fraction, seed, replicate):
    """20% new intents, 40% exact repeats and 40% repeats after a change."""
    rng = random.Random(f"e2/{seed}/{replicate}")
    new = max(1, round(steps * 0.2))
    changed = round((steps - new) / 2)
    phases = ["new"] * (new - 1) + ["after_change"] * changed
    phases += ["repeat"] * (steps - 1 - len(phases))
    rng.shuffle(phases)
    seen = []
    plan = []
    for phase in ["new"] + phases:
        events = []
        if phase == "new":
            while True:
                intent = INTENT | {
                    # The first one is LON, the destination that the events change.
                    "destination": rng.choice(list(CITIES)) if seen else "LON",
                    "count_gt": rng.randint(1, 5), "limit": rng.choice((3, 5, 10, 20)),
                }
                if intent not in seen:
                    break
            seen.append(intent)
        elif phase == "after_change":
            events = workload.events(fraction)
            intent = rng.choice([past for past in seen if past["destination"] == "LON"])
        # A repeat keeps the previous intent, usually in other words.
        plan.append((phase, events, intent, ask_in_words(intent, rng)))
    return plan


def function(name, description, parameters):
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


def model_tool(method, server_tools):
    name, uses_code = METHODS[method]
    tool = server_tools[name]
    if not uses_code:
        return function(name, tool["description"], tool["inputSchema"])
    if name == "sql_query":
        api = tool["description"]
        example = (
            'answer = sql_query("SELECT passenger, COUNT(*), SUM(cents) FROM flights WHERE ... '
            'GROUP BY passenger HAVING ... ORDER BY ... LIMIT ...")'
        )
    else:
        api = (
            f"{tool['description']} Fields: {json.dumps(tool['inputSchema']['properties'])}. "
            "All fields are required."
        )
        example = 'answer = iop_query(version=1, metric="completed_spend", freshness="exact", ...)'
    return function(
        "run_code",
        f"Run a one-statement Python 3 program of this form: {example}. The function {name} is "
        "already defined and is the only access to the data. Do not import anything, open a "
        f"database or print. {name}: {api}",
        {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": f"Python source, such as: {example}"}
            },
            "required": ["code"],
        },
    )


class Ollama:
    def __init__(self, model, context):
        self.model = model
        self._context = context

    def _post(self, path, body):
        request = urllib.request.Request(
            OLLAMA + path, json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)

    def describe(self):
        with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=10) as response:
            models = json.load(response)["models"]
        found = next((m for m in models if m["name"] == self.model), None)
        if found is None:
            raise SystemExit(f"{self.model} is not installed in Ollama")
        with urllib.request.urlopen(OLLAMA + "/api/version", timeout=10) as response:
            version = json.load(response)["version"]
        return {
            "model": self.model, "digest": found["digest"], "details": found["details"],
            "ollama": version,
        }

    def chat(self, messages, tools, limit=512):
        body = {
            "model": self.model, "messages": messages, "tools": tools, "stream": False,
            "think": False, "keep_alive": "10m",
            "options": {
                "temperature": 0, "seed": 0, "presence_penalty": 0,
                "num_ctx": self._context, "num_predict": limit,
            },
        }
        return self._post("/api/chat", body)


class ToolFailure(Exception):
    """Shown to the model so that it can try again."""


def check_rows(rows):
    if type(rows) is not list or not all(
        type(row) is list and [type(value) for value in row] == [str, int, int] for row in rows
    ):
        raise ToolFailure("rows must be lists of [passenger, completed flights, total cents]")
    return rows


class Agent:
    def __init__(self, method, model, client, box):
        self.method = method
        self._tool, self._uses_code = METHODS[method]
        self._model = model
        self._client = client
        self._box = box
        server_tools = {tool["name"]: tool for tool in client.list_tools()}
        self._tools = [model_tool(method, server_tools)]
        self._plan = None

    def warm_up(self):
        """Load the model and the shared prompt, which a running agent already has."""
        self._model.chat(self._messages("Say ready."), self._tools, limit=1)

    @staticmethod
    def _messages(question):
        return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]

    def _remote(self, arguments):
        result = self._client.call_tool(self._tool, arguments)
        if result["isError"]:
            raise ToolFailure(result["content"][0]["text"])
        answer = result["structuredContent"]
        self._plan = answer.get("plan")
        return answer

    def _use(self, arguments):
        if not self._uses_code:
            return self._remote(arguments)["rows"]
        if type(arguments) is not dict or type(arguments.get("code")) is not str:
            raise ToolFailure("run_code takes one argument: code")
        offered = {
            "sql_query": lambda query: self._remote({"query": query})["rows"],
            "iop_query": lambda **fields: self._remote(fields)["rows"],
        }
        try:
            return self._box.run(arguments["code"], {self._tool: offered[self._tool]})
        except sandbox.SandboxError as error:
            raise ToolFailure(str(error)) from None

    def answer(self, question):
        """Return a record with the rows, or with the error that ended the last attempt."""
        messages = self._messages(question)
        record = {
            "rows": None, "plan": None, "error": None, "attempts": 0, "model_ms": 0.0,
            "tool_ms": 0.0, "input_tokens": 0, "output_tokens": 0, "calls": [],
        }
        started = perf_counter()
        while record["rows"] is None and record["attempts"] < MAX_ATTEMPTS:
            record["attempts"] += 1
            self._plan = None
            asked = perf_counter()
            reply = self._model.chat(messages, self._tools)
            record["model_ms"] += elapsed_ms(asked)
            record["input_tokens"] += reply.get("prompt_eval_count", 0)
            record["output_tokens"] += reply.get("eval_count", 0)
            message = reply["message"]
            messages.append(message)
            used = perf_counter()
            try:
                calls = message.get("tool_calls") or []
                expected = self._tools[0]["function"]["name"]
                if not calls or calls[0]["function"]["name"] != expected:
                    raise ToolFailure(f"call the tool {expected}")
                arguments = calls[0]["function"]["arguments"]
                record["calls"].append(arguments)
                record["rows"] = check_rows(self._use(arguments))
                record["plan"] = self._plan
                record["error"] = None
            except ToolFailure as error:
                record["error"] = str(error)
                role = "tool" if calls else "user"
                messages.append({"role": role, "content": f"Error: {error}. Try again."})
            finally:
                record["tool_ms"] += elapsed_ms(used)
        record["latency_ms"] = elapsed_ms(started)
        return record


def run_method(method, plan, base, folder, model, box, threshold, truths):
    """Replay one sequence. `truths` holds the expected rows of each step."""
    path = Path(folder) / f"{method}.db"
    command = [
        sys.executable, "-m", "benchmarks.e2_server", "--db", str(path),
        "--repair-threshold", str(threshold),
        "--policy", "full" if method == "compact_full" else "adaptive",
    ]
    with base.clone(path, method in LOGGED) as store, StdioClient(command, cwd=ROOT) as client:
        agent = Agent(method, model, client, box)
        agent.warm_up()
        for step, (phase, events, intent, question) in enumerate(plan, 1):
            started = perf_counter()
            if events:
                apply_events(store, events, batch_writes=True)
            maintenance = elapsed_ms(started) if events else 0.0
            truth = execute(store, intent)["rows"]
            if step > len(truths):  # the first method also checks the SQL with the oracle
                with store.snapshot() as snapshot:
                    rows = snapshot.db.execute("SELECT * FROM flights").fetchall()
                if truth != reference(rows, intent):
                    raise AssertionError("SQL diverges from the oracle: inspect manually")
                truths.append(truth)
            elif truth != truths[step - 1]:
                raise AssertionError("the copies of the data diverged")
            sent, received = client.bytes_sent, client.bytes_received
            record = agent.answer(question)
            rows = record.pop("rows")
            yield {
                "method": method, "step": step, "phase": phase, "question": question,
                "intent": intent, "maintenance_ms": maintenance,
                "correct": rows == truth,
                "silent_error": rows is not None and rows != truth,
                "bytes_sent": client.bytes_sent - sent,
                "bytes_received": client.bytes_received - received,
            } | record


def report(records):
    """Markdown tables, computed only from the raw log."""
    cells = defaultdict(list)
    for record in records:
        cells[record["method"]].append(record)
    names = [method for method in METHODS if method in cells]
    lines = [
        "| Method | Requests | Correct | Silent errors | Retried | P50 ms | P95 ms | "
        "Model P50 ms | Tool P50 ms | Input tokens | Output tokens |",
        "|" + "---|" * 11,
    ]
    for name in names:
        cell = cells[name]
        p = lambda key, q=0.5: percentile([record[key] for record in cell], q)
        lines.append(
            f"| {name} | {len(cell)} | {sum(r['correct'] for r in cell)} | "
            f"{sum(r['silent_error'] for r in cell)} | {sum(r['attempts'] > 1 for r in cell)} | "
            f"{p('latency_ms'):.0f} | {p('latency_ms', 0.95):.0f} | {p('model_ms'):.0f} | "
            f"{p('tool_ms'):.1f} | {p('input_tokens')} | {p('output_tokens')} |"
        )

    def values(method, key):
        sequences = defaultdict(list)
        for record in cells[method]:
            sequences[record["seed"], record["replicate"]].append(record[key])
        return sequences

    def median(sample):
        return percentile(sample, 0.5)

    lines += ["", "| Ratio | Value | P50 (95% interval) | P95 (95% interval) |", "|---|---|---|---|"]
    pairs = [(name, CONTROL) for name in names if name != CONTROL and CONTROL in cells]
    pairs += [
        pair for pair in (
            ("iop", "intent_full"), ("iop_compact", "compact_full"),
            ("iop", "sql"), ("iop_compact", "sql"), ("compact_full", "sql"),
        )
        if set(pair) <= set(names)
    ]
    for method, control in pairs:
        for key in ("latency_ms", "tool_ms"):
            left, right = values(method, key), values(control, key)
            paired = [(left[k], right[k]) for k in sorted(left) if k in right]
            texts = []
            for options in ({"statistic": median}, {}):
                ratio, low, high = ratio_interval(paired, **options)
                bounds = "no interval" if low is None else f"{low:.2f} to {high:.2f}"
                texts.append(f"{ratio:.2f} ({bounds})")
            lines.append(f"| {method} / {control} | {key} | {texts[0]} | {texts[1]} |")
    if len(values(names[0], "latency_ms")) < MIN_SEQUENCES:
        lines.append(f"\nFewer than {MIN_SEQUENCES} sequences: no intervals.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--context", type=int, default=4096)
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument("--steps", type=int, default=10)
    parser.add_argument("--seeds", type=int, nargs="+", choices=PILOT_SEEDS, default=[11])
    parser.add_argument("--sequences", type=int, default=1, help="sequences for each seed")
    parser.add_argument("--fraction", type=float, default=0.01, help="groups changed by a write")
    parser.add_argument("--threshold", type=float, default=0.3)
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=DEFAULT_METHODS)
    parser.add_argument("--output", type=Path, default=Path("runs"))
    parser.add_argument("--report", type=Path, help="only print the tables of an earlier run")
    args = parser.parse_args(argv)
    if args.report:
        with open(args.report / "attempts.jsonl", encoding="utf-8") as log:
            print(report([json.loads(line) for line in log]))
        return 0
    if min(args.rows, args.steps, args.sequences) < 1:
        parser.error("rows, steps and sequences must be positive")
    image = sandbox.available()
    needs_box = any(METHODS[method][1] for method in args.methods)
    if needs_box and image is None:
        parser.error(f"the code conditions need Docker and the image {sandbox.IMAGE}")

    model = Ollama(args.model, args.context)
    description = model.describe()
    run_id = datetime.now(timezone.utc).strftime("e2-%Y%m%dT%H%M%S%fZ")
    output = args.output / run_id
    output.mkdir(parents=True)
    commit = git("rev-parse", "HEAD")
    manifest = {
        "run_id": run_id, "kind": "pilot", "commit": commit,
        "uncommitted_changes": bool(git("status", "--porcelain")),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "system": platform.system(), "model": description,
        "sandbox": {"image": sandbox.IMAGE, "id": image},
        "prompt_version": PROMPT_VERSION, "max_attempts": MAX_ATTEMPTS,
        "parameters": {k: v for k, v in vars(args).items() if not isinstance(v, Path)},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    records = []
    box = sandbox.Sandbox() if needs_box else None
    try:
        with open(output / "attempts.jsonl", "w", encoding="utf-8") as log:
            turns = [(seed, r) for r in range(args.sequences) for seed in args.seeds]
            for turn, (seed, replicate) in enumerate(turns):
                workload = Workload(args.rows, "uniform", seed, replicate)
                rows = list(workload.rows)
                plan = plan_sequence(workload, args.steps, args.fraction, seed, replicate)
                shift = turn % len(args.methods)  # no method always runs first
                truths = []
                with tempfile.TemporaryDirectory() as folder, FlightStore(":memory:") as base:
                    base.load(rows)
                    for method in args.methods[shift:] + args.methods[:shift]:
                        for record in run_method(
                            method, plan, base, folder, model, box, args.threshold, truths
                        ):
                            record = {
                                "run_id": run_id, "commit": commit, "seed": seed,
                                "replicate": replicate,
                            } | record
                            records.append(record)
                            log.write(json.dumps(record) + "\n")
                            log.flush()
                print(f"sequence {turn + 1}/{len(turns)} done", file=sys.stderr, flush=True)
    finally:
        if box:
            box.close()
    print(report(records))
    print(f"\nResults: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
