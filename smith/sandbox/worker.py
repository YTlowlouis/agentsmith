from multiprocessing.connection import Connection
from contextlib import redirect_stderr, redirect_stdout
import json
import signal
import sysconfig
import traceback
import resource
import builtins
import types
import sys
import os
from typing import Any
import ast


class WorkerError(Exception):
    pass


class FinalAnswerSignal(BaseException):
    pass


class ToolCallError(Exception):
    pass


class SandboxSecurityError(Exception):
    pass


class PipeWriter:
    def __init__(self, flux: str, worker: "Worker", limit: int) -> None:
        self.flux: str = flux
        self.worker = worker
        self.chars_sent: int = 0
        self.alr_truncated: bool = False
        self.limit = limit

    def write(self, text: str) -> int:
        if self.alr_truncated or not text:
            return len(text)

        remaining = self.limit - self.chars_sent
        if len(text) > remaining:
            to_send = text[:remaining]
            to_send += f"\n[Output truncated after {self.limit} characters]\n"
            self.alr_truncated = True
        else:
            to_send = text

        self.worker.send_dict(
            {"type": "output", "stream": self.flux, "text": to_send}
        )
        self.chars_sent += len(text) if not self.alr_truncated else remaining
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


class Worker:
    BLOCKED = (
        "eval",
        "exec",
        "compile",
        "breakpoint",
        "input",
        "help",
        "vars",
    )

    AUTHORIZED_NAMES_UNDERSCORE = {"__name__"}
    AUTHORIZED_ATTR_UNDERSCORE = (
        "__name__",
        "__init__",
        "__doc__",
        "__qualname__",
    )

    safe_default_attr = object()

    INTERNAL_IMPORTS = {"_strptime"}

    FLUX_LIMIT = 20000

    def __init__(self, conn: Connection, config: dict, tools: list) -> None:
        self.tools = tools
        self.import_object = builtins.__import__
        self.conn: Connection | None = conn
        self.config = config
        self.final_value: str | None = None
        self.variable_dic = {"final_answer": self.final_answer}
        self.variable_dic["__name__"] = "__sandbox__"
        self.variable_dic["__builtins__"] = self._build_builtins()
        self.variable_dic["read_resource"] = self.read_resource
        self.variable_dic["get_prompt"] = self.get_prompt

        self.imports_name: set = {
            name
            for name in self.config["authorized_imports"]
            if not name.endswith(".*")
        }
        self.imports_prefix: set = {
            name[: len(name) - 2]
            for name in self.config["authorized_imports"]
            if name.endswith(".*")
        }
        self.allowed_imports_text = ", ".join(
            sorted(self.config["authorized_imports"])
        )

        self.allowed_dirs = [
            os.path.realpath(dir) for dir in self.config["allowed_directories"]
        ]

    def safe_setattr(self, obj: object, name: str, value: Any):
        if isinstance(name, str) and name.startswith("_"):
            raise PermissionError(
                f"Setting attribute '{name}' "
                "is not allowed in the sandbox "
                "(names starting with _ are blocked)."
            )
        return setattr(obj, name, value)

    def safe_delattr(self, obj, name):
        if isinstance(name, str) and name.startswith("_"):
            raise PermissionError(
                f"Deleting attribute '{name}' "
                "is not allowed in the sandbox "
                "(names starting with _ are blocked)."
            )
        return delattr(obj, name)

    def safe_getattr(
        self, obj: object, name: str, default: Any = safe_default_attr
    ):
        if isinstance(name, str) and name.startswith("_"):
            raise PermissionError(
                f"Access to attribute '{name}' "
                "is not allowed in the sandbox "
                "(names starting with _ are blocked)."
            )
        if default is self.safe_default_attr:
            return getattr(obj, name)
        return getattr(obj, name, default)

    def _build_builtins(self):
        sandbox_copy = builtins.__dict__.copy()
        sandbox_copy["__import__"] = self.sandbox_import

        for name in self.BLOCKED:
            if name in sandbox_copy:
                sandbox_copy[name] = self._make_blocked_func(name)

        sandbox_copy["setattr"] = self.safe_setattr
        sandbox_copy["delattr"] = self.safe_delattr
        sandbox_copy["getattr"] = self.safe_getattr

        return sandbox_copy

    def _make_blocked_func(self, name):
        def func(*args, **kwargs) -> None:
            raise PermissionError(f"{name}() is not authorized in the sandbox")

        return func

    def final_answer(self, answer: object):
        self.final_value = str(answer)
        raise FinalAnswerSignal("Final answer set.")

    def send_dict(self, message: dict):
        dict_str = json.dumps(message)
        if not self.conn:
            raise WorkerError("Connection is None")
        self.conn.send_bytes(dict_str.encode())

    def receive_dict(self) -> dict | None:
        if not self.conn:
            raise WorkerError("Connection is None")
        message = self.conn.recv_bytes()

        try:
            message = json.loads(message)
        except json.JSONDecodeError:
            return

        if not isinstance(message, dict):
            return

        return message

    def execute_code(self, code: str):
        stdout = PipeWriter("stdout", self, self.FLUX_LIMIT)
        stderr = PipeWriter("stderr", self, self.FLUX_LIMIT)
        error = ""
        control = None
        exit_code = None
        self.final_value = None

        with redirect_stderr(stderr), redirect_stdout(stdout):
            try:
                tree = ast.parse(code, filename="<sandbox>")
                self._check_ast_tree(tree)

                last_expr = None
                if tree.body and isinstance(tree.body[-1], ast.Expr):
                    last_expr = tree.body.pop()

                result = compile(tree, filename="<sandbox>", mode="exec")
                exec(result, self.variable_dic)

                if last_expr is not None:
                    expression = ast.Expression(body=last_expr.value)
                    compiled = compile(
                        expression, filename="<sandbox>", mode="eval"
                    )
                    value = eval(compiled, self.variable_dic)
                    if value is not None:
                        print(value)
            except FinalAnswerSignal:
                pass
            except (SystemExit, KeyboardInterrupt) as e:
                control = (
                    "SystemExit"
                    if isinstance(e, SystemExit)
                    else "KeyboardInterrupt"
                )
                if control == "SystemExit":
                    if isinstance(e.code, int) or e.code is None:
                        exit_code = e.code
                    else:
                        exit_code = str(e.code)

            except (SandboxSecurityError, ToolCallError) as e:
                error = f"{type(e).__name__}: {e}"
            except Exception:
                error = traceback.format_exc()

        return {
            "type": "result",
            "error": error,
            "final_answer": self.final_value,
            "control": control,
            "exit_code": exit_code,
        }

    def run(self) -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        memory_limit = self.config["max_memory_mb"]
        memory_limit *= 1000000
        try:
            resource.setrlimit(
                resource.RLIMIT_AS, (memory_limit, memory_limit)
            )
        except ValueError:
            pass  # shortcut: macOS refuses RLIMIT_AS, no RAM limit there

        allowed = tuple(self.allowed_dirs)
        python_paths = sysconfig.get_paths()
        readonly_dirs = tuple(
            {
                os.path.realpath(python_paths[key])
                for key in ("stdlib", "platstdlib", "purelib", "platlib")
                if key in python_paths
            }
        )
        sys.addaudithook(make_audit_hook(allowed, readonly_dirs))

        for tool in self.tools:
            schema = tool.get("input_schema") or {}
            params = list((schema.get("properties") or {}).keys())
            self.variable_dic[tool.get("name", "")] = self._make_tool_function(
                tool.get("name", ""), params
            )
        try:
            self.send_dict({"type": "ready"})
        except OSError:
            return

        while True:
            try:
                message = self.receive_dict()
            except EOFError:
                return
            if (
                not message
                or not message.get("type", None) == "exec"
                or not isinstance(message.get("code", None), str)
            ):
                try:
                    self.send_dict(
                        {
                            "type": "error",
                            "message": "Invalid message: a dict of type 'exec' with code of type 'str' is needed",
                        }
                    )
                except OSError:
                    return
                continue
            try:
                self.send_dict(self.execute_code(message.get("code")))
            except OSError:
                return

    def _request(self, message: dict, label: str):
        self.send_dict(message)
        response = self.receive_dict()
        if (
            not isinstance(response, dict)
            or not response.get("type", None) == "tool_result"
        ):
            raise ToolCallError(
                f"Invalid protocol, response for resource: {label} is not a valid format."
            )
        if response.get("is_error", False):
            raise ToolCallError(
                f"Error when calling resource {label}: {response.get('text', '')}"
            )
        return response.get("text", "")

    def _make_tool_function(self, name: str, params: list):
        def tool(*args, **kwargs) -> str:
            if len(args) > len(params):
                raise TypeError(
                    f"{name}() takes {len(params)} positional arguments "
                    f"but {len(args)} were given"
                )
            arguments = {}
            for param, value in zip(params, args):
                if param in kwargs:
                    raise TypeError(
                        f"{name}() got multiple values for argument '{param}'"
                    )
                arguments[param] = value
            arguments.update(kwargs)
            message = {"type": "tool_call", "name": name, "args": arguments}
            return self._request(message, f"tool '{name}'")

        return tool

    def read_resource(self, uri: str):
        dic = {"type": "resource_request", "uri": uri}
        return self._request(dic, f"resource '{uri}'")

    def get_prompt(self, name: str, **arguments):
        dic = {"type": "prompt_request", "name": name, "args": arguments}
        return self._request(dic, f"prompt '{name}'")

    def sandbox_import(
        self,
        name: str,
        globals: dict | None = None,
        locals: dict | None = None,
        fromlist: tuple = (),
        level: int = 0,
    ):
        if level > 0:
            raise ImportError(
                f"Relative imports are not allowed in the sandbox (got level={level} for '{name}')."
            )
        if not self._import_is_authorized(name):
            raise ImportError(
                f"Import of '{name}' is not allowed. Allowed modules: {self.allowed_imports_text}."
            )
        response = self.import_object(name, globals, locals, fromlist, level)

        fromlist = fromlist or ()
        for item in fromlist:
            if item == "*":
                continue
            attr = getattr(response, item, None)
            if not isinstance(attr, types.ModuleType):
                continue
            if not self._import_is_authorized(attr.__name__):
                raise ImportError(
                    f"Import of '{attr.__name__}' (from '{name}' import {item}) is not allowed. Allowed modules: {self.allowed_imports_text}."
                )
        return response

    def _import_is_authorized(self, import_name: str) -> bool:
        if not import_name:
            return False
        if import_name in self.INTERNAL_IMPORTS:
            return True
        if import_name in self.imports_name:
            return True
        for prefix in self.imports_prefix:
            if import_name.startswith(prefix + "."):
                return True
        return False

    def _check_ast_tree(self, ast_tree) -> None:
        violations = []
        for node in ast.walk(ast_tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr.startswith("_")
                and node.attr not in self.AUTHORIZED_ATTR_UNDERSCORE
            ):
                violations.append(
                    f"line {node.lineno}: attribute '{node.attr}'"
                )
            if (
                isinstance(node, ast.Name)
                and node.id.startswith("__")
                and node.id not in self.AUTHORIZED_NAMES_UNDERSCORE
            ):
                violations.append(f"line {node.lineno}: name '{node.id}'")
        if violations:
            raise SandboxSecurityError(
                "Code rejected by the sandbox: access to names or attributes "
                "starting with '_' is not allowed (except __name__, __init__, "
                "__doc__, __qualname__).\n" + "\n".join(violations)
            )


def worker_main(conn: Connection, config: dict, tools: list) -> None:
    worker = Worker(conn, config, tools)
    worker.run()


def make_audit_hook(allowed_dirs: tuple, readonly_dirs: tuple):
    blocked_events = frozenset(
        {
            "os.system",
            "subprocess.Popen",
            "os.kill",
            "os.killpg",
        }
    )
    blocked_prefixes = (
        "socket.",
        "os.exec",
        "os.spawn",
        "os.posix_spawn",
        "os.fork",
        "pty.",
        "ctypes.",
    )
    file_events = frozenset(
        {
            "open",
            "os.listdir",
            "os.scandir",
            "os.remove",
            "os.rename",
            "os.mkdir",
            "os.rmdir",
            "os.chmod",
            "os.symlink",
            "os.link",
            "os.truncate",
        }
    )
    two_path_events = frozenset({"os.rename", "os.symlink", "os.link"})
    readonly_events = frozenset({"os.listdir", "os.scandir"})
    allowed_dirs_text = ", ".join(allowed_dirs)

    def inside(path, dirs: tuple) -> bool:
        if isinstance(path, int):
            return False
        try:
            path = os.path.realpath(os.fsdecode(path))
        except (TypeError, ValueError):
            return False
        for directory in dirs:
            if os.path.commonpath([path, directory]) == directory:
                return True
        return False

    def is_read_only(event: str, args: tuple) -> bool:
        if event in readonly_events:
            return True
        if event != "open" or len(args) < 2:
            return False
        mode = args[1]
        if not isinstance(mode, str):
            return False
        return not any(char in mode for char in "wax+")

    def hook(event: str, args: tuple) -> None:
        if event in blocked_events or event.startswith(blocked_prefixes):
            raise PermissionError(
                f"Operation '{event}' is not allowed in the sandbox."
            )

        if event not in file_events:
            return

        nb_paths = 2 if event in two_path_events else 1
        if len(args) < nb_paths:
            raise PermissionError(
                f"Operation '{event}' was blocked: its path could not be checked."
            )

        for path in args[:nb_paths]:
            if inside(path, allowed_dirs):
                continue
            if is_read_only(event, args) and inside(path, readonly_dirs):
                continue
            raise PermissionError(
                f"Access to path '{path}' is not allowed in the sandbox. "
                f"Allowed directories: {allowed_dirs_text}"
            )

    return hook
