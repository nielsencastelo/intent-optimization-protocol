"""Runs model-written Python in a locked-down Docker container.

The container has no network, no host files, no writable disk and no privileges. A program
can only call the tools that the host offers, over the container's stdin and stdout. The
container stays warm and forks one process per program, so start-up time is not measured.
"""
import json
import queue
import subprocess
import threading
import uuid
from time import monotonic

IMAGE = "python:3.13-alpine"
PROGRAM_SECONDS = 10

# Runs inside the container, never on the host.
RUNNER = r'''
import ast, json, os, signal, time
source = os.fdopen(os.dup(0), "rb", buffering=0)
def send(message):
    os.write(1, json.dumps(message).encode() + b"\n")
def tool(name):
    def call(*args, **kwargs):
        send({"call": name, "args": args, "kwargs": kwargs})
        reply = json.loads(source.readline())
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["value"]
    return call
def child(job):
    os.setsid()
    try:
        scope = {name: tool(name) for name in job["tools"]}
        tree = ast.parse(job["code"])
        last = tree.body.pop() if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        exec(compile(tree, "program", "exec"), scope)
        if last is not None:  # as in a REPL, a final expression is the answer
            value = eval(compile(ast.Expression(last.value), "program", "eval"), scope)
            if value is not None:
                scope.setdefault("answer", value)
        if "answer" not in scope:
            raise NameError("the program did not set answer")
        send({"answer": scope["answer"]})
    except BaseException as error:
        send({"error": f"{type(error).__name__}: {error}"[:500]})
send({"ready": True})
while True:
    line = source.readline()
    if not line:
        break
    job = json.loads(line)
    if "code" not in job:
        continue  # a late reply to a program that was killed
    pid = os.fork()
    if pid == 0:
        child(job)
        os._exit(0)
    deadline = time.monotonic() + job["seconds"]
    while os.waitpid(pid, os.WNOHANG)[0] == 0:
        if time.monotonic() > deadline:
            send({"error": "time limit exceeded"})
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            break
        time.sleep(0.0005)
    try:
        os.killpg(pid, signal.SIGKILL)  # anything the program left behind
    except OSError:
        pass
    send({"exit": job["id"]})
'''


class SandboxError(Exception):
    """The program failed. The message can be shown to the model."""


def available():
    try:
        done = subprocess.run(
            ("docker", "image", "inspect", "--format", "{{.Id}}", IMAGE),
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() or None


class Sandbox:
    def __init__(self, seconds=PROGRAM_SECONDS):
        self._seconds = seconds
        self._name = f"iop-sandbox-{uuid.uuid4().hex[:12]}"
        self._next_id = 0
        self._process = subprocess.Popen(
            (
                "docker", "run", "--rm", "-i", "--pull", "never", "--name", self._name,
                "--network", "none", "--read-only", "--ipc", "none", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--user", "65534:65534",
                "--pids-limit", "32", "--memory", "256m", "--memory-swap", "256m",
                "--cpus", "1", IMAGE, "python", "-I", "-u", "-c", RUNNER,
            ),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self._lines = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        if "ready" not in self._receive(monotonic() + 60):
            raise RuntimeError("the sandbox did not start")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        try:
            self._process.stdin.close()
            self._process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            subprocess.run(("docker", "kill", self._name), capture_output=True)
            self._process.wait()
        self._reader.join()
        self._process.stdout.close()

    def _read(self):
        for line in self._process.stdout:
            self._lines.put(line)
        self._lines.put(None)

    def _receive(self, deadline):
        try:
            line = self._lines.get(timeout=max(0, deadline - monotonic()))
        except queue.Empty:
            raise RuntimeError("the sandbox stopped answering") from None
        if line is None:
            raise RuntimeError("the sandbox exited")
        message = json.loads(line) if line.startswith(b"{") else {}
        return message if type(message) is dict else {}

    def _send(self, message):
        self._process.stdin.write(json.dumps(message).encode() + b"\n")
        self._process.stdin.flush()

    def run(self, code, tools):
        """Return the program's `answer`, or the value of its last expression.

        `tools` maps names to host functions.
        """
        self._next_id += 1
        self._send(
            {"id": self._next_id, "code": code, "tools": list(tools), "seconds": self._seconds}
        )
        outcome = {"error": "the program ended without an answer"}
        deadline = monotonic() + self._seconds + 10
        while True:
            message = self._receive(deadline)
            if message.get("exit") == self._next_id:
                break
            if "call" in message:
                self._send(self._serve(message, tools))
            elif "answer" in message or "error" in message:
                outcome = message
        if "answer" not in outcome:
            raise SandboxError(outcome["error"])
        return outcome["answer"]

    @staticmethod
    def _serve(message, tools):
        try:
            return {"value": tools[message["call"]](*message["args"], **message["kwargs"])}
        except Exception as error:  # the program decides how to react
            return {"error": str(error)}
