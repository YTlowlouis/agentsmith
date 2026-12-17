from ast import arg

from mcp.server import MCPServer
import json
import asyncio
import subprocess
import tempfile
import os
import sys
import secrets
import argparse

mcp = MCPServer("mcp_mbpp")

CHAR_LIMIT_STDOUT = 500
CHAR_LIMIT_STDERR = 1500
TIMEOUT = 5

HARNESS = """
import ast
import json
import sys

with open(sys.argv[1], encoding="utf-8") as f:
    data = json.load(f)

code = data["code"]
tests = data["tests"]
marker = data["marker"]

REPR_LIMIT = 200


def emit(status, index=None, test="", detail=""):
    line = json.dumps(
        {"status": status, "index": index, "test": test, "detail": detail}
    )
    # The leading newline guarantees the marker starts a line, even if the
    # tested code printed something without a final newline.
    print("\\n" + marker + line, flush=True)


def short(value):
    text = repr(value)
    if len(text) > REPR_LIMIT:
        text = text[:REPR_LIMIT] + "..."
    return text


def explain_failure(test, namespace):
    try:
        node = ast.parse(test).body[0]
        if not isinstance(node, ast.Assert):
            return ""
        comparison = node.test
        if not (
            isinstance(comparison, ast.Compare)
            and len(comparison.ops) == 1
            and isinstance(comparison.ops[0], ast.Eq)
        ):
            return ""
        got = eval(
            compile(ast.Expression(comparison.left), "<test>", "eval"),
            namespace,
        )
        expected = eval(
            compile(ast.Expression(comparison.comparators[0]), "<test>", "eval"),
            namespace,
        )
        return "got " + short(got) + ", expected " + short(expected)
    except Exception:
        return ""


namespace = {"__name__": "__main__"}
try:
    exec(code, namespace)
except Exception as e:
    emit("CODE_ERROR", detail=type(e).__name__ + ": " + str(e))
    sys.exit(0)
emit("LOADED")

for index, test in enumerate(tests):
    try:
        exec(test, namespace)
    except AssertionError:
        emit("FAILED", index, test, explain_failure(test, namespace))
    except Exception as e:
        emit("ERROR", index, test, type(e).__name__ + ": " + str(e))
    else:
        emit("PASSED", index, test)

emit("DONE")
"""


@mcp.tool()
def run_tests(code: str, test_list: list[str]) -> str:
    """Run Python code against a list of assert statements.

    Args:
    code: the full solution source (function definitions and needed imports).
    test_list: assert statements, executed in order after the code.

    Returns a JSON string: {"success": bool, "output": str}. success is true
    only if every assert passed. output starts with "X/Y tests passed.", then
    gives one line per test: PASSED, FAILED (with the value your code returned
    and the expected one when possible) or ERROR (with the exception raised).
    Your own prints and errors come after (truncated if long). Execution is
    killed after 5 seconds."""

    random_code = secrets.token_hex(16)

    with tempfile.TemporaryDirectory() as smith_temp:
        data_path = os.path.join(smith_temp, "data.json")
        content = {"code": code, "tests": test_list, "marker": random_code}
        with open(data_path, "w", encoding="utf-8") as f:
            json.dump(content, f)

        harness_path = os.path.join(smith_temp, "harness.py")
        with open(harness_path, "w", encoding="utf-8") as f:
            f.write(HARNESS)

        timed_out = False
        try:
            output = subprocess.run(
                [sys.executable, harness_path, data_path],
                capture_output=True,
                text=True,
                timeout=TIMEOUT,
                cwd=smith_temp,
            )
            stdout_text = output.stdout
            stderr_text = output.stderr
        except subprocess.TimeoutExpired as e:
            timed_out = True
            stdout_text = decode_partial(e.stdout)
            stderr_text = decode_partial(e.stderr)

    results = []
    prints = []
    loaded = False
    done = False
    code_error = None
    for line in stdout_text.splitlines():
        if not line.startswith(random_code):
            if line:
                prints.append(line)
            continue
        try:
            item = json.loads(line.removeprefix(random_code))
        except json.JSONDecodeError:
            continue
        status = item.get("status")
        if status == "LOADED":
            loaded = True
        elif status == "DONE":
            done = True
        elif status == "CODE_ERROR":
            code_error = item.get("detail", "")
        else:
            results.append(item)

    total = len(test_list)
    passed = sum(1 for item in results if item.get("status") == "PASSED")
    success = done and passed == total

    lines = [f"{passed}/{total} tests passed."]
    for item in results:
        line = f"{item.get('status')}: {item.get('test')}"
        if item.get("detail"):
            line += f"  ->  {item.get('detail')}"
        lines.append(line)

    if code_error is not None:
        lines.append(
            f"The code raised an error before the tests ran: {code_error}"
        )
    elif timed_out:
        if not loaded:
            lines.append(
                f"Timed out after {TIMEOUT} seconds while loading the code "
                "(infinite loop or code too slow at module level)."
            )
        elif len(results) < total:
            index = len(results)
            lines.append(
                f"Test {index + 1} ({test_list[index]}) timed out after "
                f"{TIMEOUT} seconds (infinite loop or code too slow)."
            )
        else:
            lines.append(f"Timed out after {TIMEOUT} seconds.")
    elif not done:
        lines.append(
            "The program exited before all tests ran. Remove any "
            "exit()/sys.exit()/quit() call from your code."
        )

    program_output = truncate_output("\n".join(prints), stderr_text)
    if program_output.strip():
        lines.append("Program output:\n" + program_output)

    return json.dumps({"success": success, "output": "\n".join(lines)})


def decode_partial(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def truncate_output(stdout: str, stderr: str) -> str:
    if len(stdout) > CHAR_LIMIT_STDOUT:
        half = int(CHAR_LIMIT_STDOUT * 0.5)
        stdout = (
            stdout[:half]
            + f"\n[{len(stdout) - half * 2} characters truncated]\n"
            + stdout[-half:]
        )
    if len(stderr) > CHAR_LIMIT_STDERR:
        stderr = (
            stderr[: int(CHAR_LIMIT_STDERR * 0.25)]
            + f"\n[{len(stderr) - CHAR_LIMIT_STDERR} characters truncated]\n"
            + stderr[-int(CHAR_LIMIT_STDERR * 0.75) :]
        )
    return stdout + stderr


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument("--http", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        if args.http:
            mcp.run(
                transport="streamable-http", host=args.host, port=args.port
            )
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    else:
        mcp.run()
