from multiprocessing.connection import Connection
from contextlib import redirect_stderr, redirect_stdout
import json
import io
import traceback
import resource
import builtins
import types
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

    def __init__(self, conn: Connection, config: dict, tools: list) -> None:
        self.tools = tools
        self.import_object = builtins.__import__
        self.conn: Connection | None = conn
        self.config = config
        self.final_value: str | None = None
        self.variable_dic = {"final_answer": self.final_answer}
        self.variable_dic["__name__"] = "__sandbox__"
        self.variable_dic["__builtins__"] = self._build_builtins()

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
        stdout = io.StringIO()
        stderr = io.StringIO()
        error = ""
        self.final_value = None

        with redirect_stderr(stderr), redirect_stdout(stdout):
            try:
                tree = ast.parse(code, filename="<sandbox>")
                self._check_ast_tree(tree)
                result = compile(tree, filename="<sandbox>", mode="exec")
                exec(result, self.variable_dic)
            except FinalAnswerSignal:
                pass
            except SandboxSecurityError as e:
                error = f"{type(e).__name__}: {e}"
            except Exception:
                error = traceback.format_exc()

        return {
            "type": "result",
            "stdout": stdout.getvalue(),
            "stderr": stderr.getvalue(),
            "error": error,
            "final_answer": self.final_value,
        }

    def run(self) -> None:
        memory_limit = self.config["max_memory_mb"]
        memory_limit *= 1000000
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))

        for tool in self.tools:
            self.variable_dic[tool.get("name", "")] = self._make_tool_function(
                tool.get("name", "")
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

    def _make_tool_function(self, name: str):
        def tool(**kwargs) -> str:
            message = {"type": "tool_call", "name": name, "args": kwargs}
            self.send_dict(message)
            response = self.receive_dict()
            if (
                not isinstance(response, dict)
                or not response.get("type", None) == "tool_result"
            ):
                raise ToolCallError(
                    f"Invalid protocol, response for tool: {name} is not a valid format."
                )
            if response.get("is_error", False):
                raise ToolCallError(
                    f"Error when calling tool {name}: {response.get('text', '')}"
                )
            return response.get("text", "")

        return tool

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
