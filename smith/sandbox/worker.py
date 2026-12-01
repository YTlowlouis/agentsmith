from multiprocessing.connection import Connection
from contextlib import redirect_stderr, redirect_stdout
import json
import io
import traceback
import resource
import builtins
import types


class WorkerError(Exception):
    pass


class FinalAnswerSignal(BaseException):
    pass


class ToolCallError(Exception):
    pass


class Worker:
    def __init__(self, conn: Connection, config: dict, tools: list) -> None:
        self.tools = tools
        self.import_object = builtins.__import__
        self.conn: Connection | None = conn
        self.config = config
        self.final_value: str | None = None
        self.variable_dic = {"final_answer": self.final_answer}
        self.variable_dic["__name__"] = "__sandbox__"

        self.imports_name: set = self.config["authorized_imports"]
        self.imports_prefix: set = ()
        self.allowed_imports_text = ", ".join(
            sorted(self.config["authorized_imports"])
        )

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
                result = compile(code, filename="<sandbox>", mode="exec")
                exec(result, self.variable_dic)
            except FinalAnswerSignal:
                pass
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


def worker_main(conn: Connection, config: dict, tools: list) -> None:
    worker = Worker(conn, config, tools)
    worker.run()
