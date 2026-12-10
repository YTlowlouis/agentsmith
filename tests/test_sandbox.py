"""Security and behaviour tests for the sandbox.

Run with:  uv run pytest tests/ -v
"""

import os
import sys
import sysconfig
from pathlib import Path

import pytest

from smith.models.sandbox_config import SandboxConfig
from smith.sandbox.executor import ExecutionResult, SandboxExecutor
from smith.sandbox.mcp_bridge import MCPBridge

AUTHORIZED_IMPORTS = [
    "math",
    "math.*",
    "collections",
    "collections.*",
    "itertools",
    "re",
    "json",
    "typing",
    "typing.*",
    "functools",
    "operator",
    "heapq",
    "bisect",
    "copy",
    "string",
    "random",
    "datetime",
    "datetime.*",
    "array",
    "cmath",
]

# Gets the real Worker object by bypassing the AST and safe_getattr.
# Used to check that the audit hook still blocks the final action.
GET_WORKER = (
    "import operator\nw = operator.attrgetter('__self__')(final_answer)\n"
)
GET_OS = GET_WORKER + "os = w.import_object('os')\n"

PYTHON_OS_FILE = os.path.join(sysconfig.get_paths()["stdlib"], "os.py")
FAKE_SERVER = Path(__file__).parent / "fake_mcp_server.py"


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def workdir(tmp_path_factory) -> Path:
    """Allowed directory, with a normal file and a symlink pointing outside."""
    directory = tmp_path_factory.mktemp("agent")
    (directory / "ok.txt").write_text("secret content")
    (directory / "evil_link").symlink_to("/etc")
    (directory.parent / f"{directory.name}-evil").mkdir()
    return directory


@pytest.fixture(scope="module")
def config(workdir: Path) -> SandboxConfig:
    return SandboxConfig(
        authorized_imports=AUTHORIZED_IMPORTS,
        allowed_directories=[str(workdir)],
        max_execution_time_seconds=2,
        max_memory_mb=256,
    )


@pytest.fixture(scope="module")
def sandbox(config: SandboxConfig):
    with SandboxExecutor(config) as executor:
        yield executor


@pytest.fixture(scope="module")
def mcp_sandbox(config: SandboxConfig):
    with MCPBridge(command=f"{sys.executable} {FAKE_SERVER}") as bridge:
        with SandboxExecutor(config, bridge) as executor:
            yield executor


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def assert_blocked(result: ExecutionResult, exception_name: str) -> None:
    assert exception_name in result.error, (
        f"expected {exception_name}, got error={result.error!r} "
        f"stdout={result.stdout!r}"
    )


def assert_ok(result: ExecutionResult, expected_stdout: str = "") -> None:
    assert result.error == "", f"unexpected error: {result.error}"
    assert expected_stdout in result.stdout


# --------------------------------------------------------------------------- #
# 1. Imports
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code",
    [
        "import os",
        "import sys",
        "import subprocess",
        "import importlib",
        "import socket",
        "from os import path",
        "from random import _os",
        "import json.decoder",
        "import mathevil",
        "from . import something",
    ],
)
def test_forbidden_imports(sandbox, code):
    assert_blocked(sandbox.execute_code(code), "ImportError")


def test_import_error_message_is_clear(sandbox):
    error = sandbox.execute_code("import os").error
    assert "'os'" in error
    assert "Allowed modules" in error
    assert "math" in error


# --------------------------------------------------------------------------- #
# 2. AST checks
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code",
    [
        "__import__('os')",
        "().__class__.__base__.__subclasses__()",
        "final_answer.__self__",
        "print(__builtins__)",
        "__builtins__ = {}",
        "import random\nrandom._os.name",
        "def f():\n    return [x.__class__ for x in [1]]",
    ],
)
def test_ast_rejects_underscore_access(sandbox, code):
    assert_blocked(sandbox.execute_code(code), "SandboxSecurityError")


def test_ast_rejects_before_running_anything(sandbox):
    result = sandbox.execute_code("print('before')\nfinal_answer.__self__")
    assert_blocked(result, "SandboxSecurityError")
    assert "before" not in result.stdout


def test_ast_lists_every_violation(sandbox):
    error = sandbox.execute_code(
        "x = 1\ny = final_answer.__self__\nz = __builtins__"
    ).error
    assert "line 2" in error and "__self__" in error
    assert "line 3" in error and "__builtins__" in error


# --------------------------------------------------------------------------- #
# 3. Restricted builtins
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code",
    [
        "eval('1 + 1')",
        "exec('x = 1')",
        "compile('1', 'f', 'eval')",
        "breakpoint()",
        "input()",
        "import random\nvars(random)",
        "getattr(final_answer, '__self__')",
        "import random\ngetattr(random, '_os')",
        "class A: pass\nsetattr(A(), '__class__', int)",
        "class A: pass\ndelattr(A, '__doc__')",
    ],
)
def test_dangerous_builtins_are_blocked(sandbox, code):
    assert_blocked(sandbox.execute_code(code), "PermissionError")


# --------------------------------------------------------------------------- #
# 4. Filesystem
# --------------------------------------------------------------------------- #


def test_file_access_outside_allowed_dirs(sandbox, workdir):
    cases = [
        "open('/etc/passwd').read()",
        f"open('{workdir}/../../../etc/passwd').read()",
        f"open('{workdir}/evil_link/passwd').read()",
        f"open('{workdir}-evil/x.txt', 'w')",
        "open('relative.txt', 'w')",
        "open(3).read()",
        f"open('{PYTHON_OS_FILE}', 'a')",
        f"open('{PYTHON_OS_FILE}', 'r+')",
    ]
    for code in cases:
        assert_blocked(sandbox.execute_code(code), "PermissionError")


def test_path_error_message_is_clear(sandbox, workdir):
    error = sandbox.execute_code("open('/etc/passwd')").error
    assert "/etc/passwd" in error
    assert str(os.path.realpath(workdir)) in error


def test_file_access_inside_allowed_dir(sandbox, workdir):
    assert_ok(
        sandbox.execute_code(f"print(open('{workdir}/ok.txt').read())"),
        "secret content",
    )
    assert_ok(
        sandbox.execute_code(
            f"f = open('{workdir}/new.txt', 'w')\nf.write('hi')\nf.close()\n"
            f"print(open('{workdir}/new.txt').read())"
        ),
        "hi",
    )


# --------------------------------------------------------------------------- #
# 5. Network and processes (audit hook, even with `os` in hand)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code",
    [
        GET_OS + "os.system('echo pwned')",
        GET_OS + "os.listdir('/')",
        GET_OS + "os.listdir()",
        GET_OS + "os.remove('/etc/hostname')",
        GET_OS + "os.kill(os.getppid(), 9)",
        GET_OS + "os.fork()",
        GET_OS + "os.execv('/bin/sh', ['sh'])",
        GET_WORKER + "w.import_object('socket').socket()",
        GET_WORKER + "w.import_object('subprocess').run(['ls'])",
    ],
)
def test_audit_hook_blocks_actions(sandbox, code):
    assert_blocked(sandbox.execute_code(code), "PermissionError")


def test_rename_outside_is_blocked(sandbox, workdir):
    code = GET_OS + f"os.rename('{workdir}/ok.txt', '/tmp/moved.txt')"
    assert_blocked(sandbox.execute_code(code), "PermissionError")
    assert (workdir / "ok.txt").exists()


# --------------------------------------------------------------------------- #
# 6. Escapes found during development: the hook cannot be tampered with
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code",
    [
        GET_WORKER + "w.allowed_dirs.append('/')\nopen('/etc/passwd').read()",
        GET_WORKER
        + "w.audit_active = False\nw.import_object('os').system('id')",
        "import typing\n"
        "g = typing.operator.attrgetter('__globals__')(final_answer)\n"
        "g['os'].system('id')",
        "import string\n"
        "g = string.Formatter().get_field('0.__globals__', (final_answer,), {})[0]\n"
        "g['sys'].modules['os'].system('id')",
        "import string\n"
        "g = string.Formatter().get_field('0.__globals__', (final_answer,), {})[0]\n"
        "g['os'].listdir('/etc')",
    ],
)
def test_known_escapes_stay_blocked(sandbox, code):
    assert_blocked(sandbox.execute_code(code), "PermissionError")


# --------------------------------------------------------------------------- #
# 7. Resources: timeout, memory, output size
# --------------------------------------------------------------------------- #


def test_infinite_loop_times_out(sandbox):
    result = sandbox.execute_code("while True:\n    pass")
    assert result.timed_out
    assert result.restarted


def test_timeout_keeps_partial_output(sandbox):
    result = sandbox.execute_code(
        "print('step 1')\nprint('step 2')\nwhile True:\n    pass"
    )
    assert result.timed_out
    assert "step 1" in result.stdout and "step 2" in result.stdout


def test_sandbox_works_after_timeout(sandbox):
    sandbox.execute_code("while True:\n    pass")
    assert_ok(sandbox.execute_code("print(1 + 1)"), "2")


def test_memory_limit(sandbox):
    result = sandbox.execute_code("x = bytearray(2 * 1024 ** 3)")
    assert "MemoryError" in result.error


def test_huge_output_is_truncated(sandbox):
    result = sandbox.execute_code("for i in range(100000):\n    print(i)")
    assert "truncated" in result.stdout
    assert len(result.stdout) < 25000


# --------------------------------------------------------------------------- #
# 8. No false positives: normal code must keep working
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "code, expected",
    [
        ("import math\nprint(math.sqrt(16))", "4.0"),
        (
            "import collections.abc\nprint(collections.abc.Mapping.__name__)",
            "Mapping",
        ),
        ("from collections import Counter\nprint(Counter('aab')['a'])", "2"),
        (
            "from collections import namedtuple\nP = namedtuple('P', 'x y')\nprint(P(1, 2))",
            "P(x=1, y=2)",
        ),
        ("from typing import TypeVar\nprint(TypeVar('T'))", "~T"),
        (
            "import datetime\nprint(datetime.datetime.strptime('2020', '%Y').year)",
            "2020",
        ),
        ("import cmath\nprint(cmath.sqrt(-1))", "1j"),
        (
            "class A:\n    def __init__(self, v):\n        self.v = v\n"
            "class B(A):\n    def __init__(self):\n        super().__init__(3)\n"
            "print(B().v)",
            "3",
        ),
        (
            "if __name__ == '__main__':\n    print('main')\nprint(__name__)",
            "__sandbox__",
        ),
        ("for _ in range(2):\n    print('loop')", "loop"),
        ("print(getattr('abc', 'upper')())", "ABC"),
        ("print(getattr(1, 'missing', None))", "None"),
    ],
)
def test_normal_code_still_works(sandbox, code, expected):
    assert_ok(sandbox.execute_code(code), expected)


def test_variables_persist(sandbox):
    sandbox.execute_code("persisted_value = 21")
    assert_ok(sandbox.execute_code("print(persisted_value * 2)"), "42")


def test_final_answer(sandbox):
    result = sandbox.execute_code("final_answer(42)")
    assert result.error == ""
    assert result.final_answer == "42"


# --------------------------------------------------------------------------- #
# 9. Unknown MCP server
# --------------------------------------------------------------------------- #


def test_mcp_tools_are_discovered(mcp_sandbox):
    assert mcp_sandbox.tool_names == {"add", "greet", "explode"}


def test_mcp_tool_call(mcp_sandbox):
    assert_ok(mcp_sandbox.execute_code("print(add(a=2, b=40))"), "42")
    assert_ok(
        mcp_sandbox.execute_code("print(greet(name='Smith'))"), "Hello Smith!"
    )


def test_mcp_tool_error(mcp_sandbox):
    result = mcp_sandbox.execute_code("explode()")
    assert "ToolCallError" in result.error
    assert "boom from the fake server" in result.error


def test_mcp_missing_argument(mcp_sandbox):
    assert "ToolCallError" in mcp_sandbox.execute_code("add(a=1)").error


def test_mcp_error_can_be_caught(mcp_sandbox):
    code = "try:\n    explode()\nexcept Exception as e:\n    print('caught')"
    assert_ok(mcp_sandbox.execute_code(code), "caught")


def test_mcp_tool_inside_sandbox_is_still_restricted(mcp_sandbox):
    assert_blocked(mcp_sandbox.execute_code("import os"), "ImportError")
