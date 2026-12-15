from multiprocessing.context import SpawnProcess
from multiprocessing.connection import Connection
from keyword import iskeyword
import builtins
import sys
import time
import types
from smith.models.sandbox_config import SandboxConfig
from smith.sandbox.mcp_bridge import MCPBridge, MCPBridgeError
from smith.sandbox.worker import worker_main
from smith.sandbox.manual import generate_manual

import multiprocessing as mp
import json
from typing import NoReturn
from pydantic import BaseModel


class ExecutionResult(BaseModel):
    stdout: str = ""
    stderr: str = ""
    error: str = ""
    timed_out: bool = False
    restarted: bool = False
    final_answer: str | None = None


class ExecutorError(Exception):
    pass


class SandboxExecutor:
    FORBIDDEN = {
        "print",
        "open",
        "len",
        "final_answer",
        "read_resource",
        "get_prompt",
    }

    def __init__(
        self, config: SandboxConfig, bridge: MCPBridge | None = None
    ) -> None:
        self.config = config
        self.bridge = bridge
        if self.bridge is not None and self.bridge.session is None:
            raise ExecutorError("Bridge session is not initialised")

        self.tools: list = []
        if self.bridge is not None:
            self.tools = self._filter_tools(self.bridge.list_tools())
        self.tool_names = {tool["name"] for tool in self.tools}

        self.ctx = mp.get_context("spawn")
        self.process: SpawnProcess | None = None
        self.conn: Connection | None = None

    def _handle_resource_request(self, request: dict) -> dict:
        uri = request.get("uri")
        if not isinstance(uri, str) or not uri:
            return {
                "type": "tool_result",
                "text": "Invalid resource request: the uri is missing or is not a string.",
                "is_error": True,
            }
        if self.bridge is None:
            return {
                "type": "tool_result",
                "text": "No resources are available in this sandbox (no MCP server connected).",
                "is_error": True,
            }

        try:
            resource = self.bridge.read_resource(uri)
        except MCPBridgeError as e:
            return {
                "type": "tool_result",
                "text": f"Resource '{uri}' could not be read: {e}",
                "is_error": True,
            }

        return {
            "type": "tool_result",
            "text": resource.get("text", ""),
            "is_error": False,
        }

    def _handle_prompt_request(self, request: dict) -> dict:
        name = request.get("name")
        args = request.get("args", {})
        if not isinstance(name, str) or not name:
            return {
                "type": "tool_result",
                "text": "Invalid prompt request: the prompt name is missing or is not a string.",
                "is_error": True,
            }
        if not isinstance(args, dict):
            return {
                "type": "tool_result",
                "text": "Invalid prompt request: arguments must be passed as keyword arguments (a dict).",
                "is_error": True,
            }
        if self.bridge is None:
            return {
                "type": "tool_result",
                "text": "No prompts are available in this sandbox (no MCP server connected).",
                "is_error": True,
            }

        try:
            prompt = self.bridge.get_prompt(name, args)
        except MCPBridgeError as e:
            return {
                "type": "tool_result",
                "text": f"Prompt '{name}' could not be retrieved: {e}",
                "is_error": True,
            }

        lines = []
        if prompt.get("description"):
            lines.append(f"# {prompt['description']}")
        for message in prompt.get("messages", []):
            lines.append(f"{message.get('role')}: {message.get('text')}")

        return {
            "type": "tool_result",
            "text": "\n".join(lines),
            "is_error": False,
        }

    def _handle_tool_call(self, tool_call: dict):
        name = tool_call.get("name")
        if not tool_call.get("name") or not isinstance(
            tool_call.get("name"), str
        ):
            return {
                "type": "tool_result",
                "text": "Invalid tool call: the tool name is missing or is not a string.",
                "is_error": True,
            }
        if not isinstance(tool_call.get("args", {}), dict):
            return {
                "type": "tool_result",
                "text": "Invalid tool call: arguments must be passed as keyword arguments (a dict).",
                "is_error": True,
            }
        if self.bridge is None:
            return {
                "type": "tool_result",
                "text": "No tools are available in this sandbox (no MCP server connected).",
                "is_error": True,
            }
        if tool_call.get("name") not in self.tool_names:
            return {
                "type": "tool_result",
                "text": f"Unknown tool '{name}'. Available tools: {', '.join(sorted(self.tool_names)) or 'none'}.",
                "is_error": True,
            }

        try:
            call = self.bridge.call_tool(str(name), tool_call.get("args"))
        except MCPBridgeError as e:
            return {
                "type": "tool_result",
                "text": f"Tool '{name}' could not be executed: {e}",
                "is_error": True,
            }

        return {
            "type": "tool_result",
            "text": call.get("text"),
            "is_error": call.get("is_error"),
        }

    def _filter_tools(self, tools: list) -> list:
        final = []
        names: set = set()
        for tool in tools:
            if not isinstance(tool, dict):
                sys.stderr.write("Tool is not a dictionnary, continuing ...\n")
                continue

            name = tool.get("name", "")
            if (
                not isinstance(name, str)
                or name in names
                or not name.isidentifier()
                or iskeyword(name)
                or name.startswith("__")
                or name in self.FORBIDDEN
            ):
                sys.stderr.write(f"Tool: {name} is invalid, continuing ...\n")
            else:
                names.add(name)
                final.append(tool)
        return final

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return

    def start(self) -> None:
        conn1, conn2 = self.ctx.Pipe()

        process = self.ctx.Process(
            target=worker_main,
            args=(conn2, self.config.model_dump(), self.tools),
            daemon=True,
        )

        process.start()
        conn2.close()

        if not conn1.poll(10):
            self._abort_start(
                process,
                "Process did not send back 'ready' flag",
            )

        try:
            message = conn1.recv_bytes()
            message = json.loads(message)
        except (EOFError, json.JSONDecodeError):
            self._abort_start(
                process,
                "Error decoding json or process killed during execution",
            )

        if not (isinstance(message, dict) and message.get("type") == "ready"):
            self._abort_start(
                process,
                "Invalid 'ready' flag from process",
            )

        self.process, self.conn = process, conn1

    def _abort_start(self, process: SpawnProcess, reason: str) -> NoReturn:
        process.kill()
        process.join()
        raise ExecutorError(reason)

    def close(self, instant: bool = False):
        if not self.process or not self.conn:
            return

        self.conn.close()
        if instant:
            self.process.join(timeout=0)
        else:
            self.process.join(timeout=2)

        if self.process.is_alive():
            self.process.kill()
            self.process.join()

        self.process, self.conn = None, None

    def execute_code(self, code: str) -> ExecutionResult:
        if self.process and not self.process.is_alive():
            self.close()
            self.start()
        if not self.process or not self.conn:
            self.start()

        message = {}
        message["type"] = "exec"
        message["code"] = code
        msg_str = json.dumps(message)
        if not self.conn:
            raise ExecutorError("Conection is not established")
        try:
            self.conn.send_bytes(msg_str.encode())
        except OSError:
            return ExecutionResult(
                error=self._handle_child_death(), restarted=True
            )

        target_time = self.config.max_execution_time_seconds + time.monotonic()
        stdout = []
        stderr = []
        try:
            while True:
                if not self.conn.poll(target_time - time.monotonic()):
                    self.close(True)
                    self.start()
                    return ExecutionResult(
                        stdout="".join(stdout),
                        stderr="".join(stderr),
                        error=f"Execution timed out after: {self.config.max_execution_time_seconds}s, possible infinite loop. Sandbox restarted: all variables and functions defined earlier were lost.",
                        timed_out=True,
                        restarted=True,
                    )

                try:
                    response = self.conn.recv_bytes()
                except (OSError, EOFError):
                    return ExecutionResult(
                        stdout="".join(stdout),
                        stderr="".join(stderr),
                        error=self._handle_child_death(),
                        restarted=True,
                    )

                try:
                    response_dict = json.loads(response)
                    if isinstance(response_dict, dict):
                        if response_dict.get("type", "") == "error":
                            raise ExecutorError(
                                response_dict.get("message", "")
                            )

                        if response_dict.get("type") not in (
                            "result",
                            "tool_call",
                            "output",
                            "resource_request",
                            "prompt_request",
                        ):
                            raise ExecutorError("Invalid response from child")
                        if response_dict.get("type") == "result":
                            break
                        if response_dict.get("type") == "output":
                            if response_dict.get("stream", "") == "stdout":
                                stdout.append(response_dict.get("text", ""))
                            elif response_dict.get("stream", "") == "stderr":
                                stderr.append(response_dict.get("text", ""))
                        elif response_dict.get("type") in (
                            "tool_call",
                            "resource_request",
                            "prompt_request",
                        ):
                            request_type = {
                                "tool_call": self._handle_tool_call,
                                "prompt_request": self._handle_prompt_request,
                                "resource_request": self._handle_resource_request,
                            }
                            try:
                                time_before_tool = time.monotonic()
                                tool_call = request_type[
                                    response_dict.get("type")
                                ](response_dict)
                                self.conn.send_bytes(
                                    json.dumps(tool_call).encode()
                                )
                                time_elapsed = (
                                    time.monotonic() - time_before_tool
                                )
                                target_time += time_elapsed
                            except OSError:
                                return ExecutionResult(
                                    stdout="".join(stdout),
                                    stderr="".join(stderr),
                                    error=self._handle_child_death(),
                                    restarted=True,
                                )
                    else:
                        raise ExecutorError(
                            "Invalid response, from child: not a dictionnary"
                        )

                except json.JSONDecodeError:
                    raise ExecutorError(
                        "Error when decoding json from child response"
                    )
        except KeyboardInterrupt:
            self.close(True)
            raise

        if response_dict.get("control", None) == "SystemExit":
            raise SystemExit(response_dict.get("exit_code", None))
        if response_dict.get("control", None) == "KeyboardInterrupt":
            raise KeyboardInterrupt()
        result = ExecutionResult(
            stdout="".join(stdout),
            stderr="".join(stderr),
            error=response_dict.get("error", ""),
            final_answer=response_dict.get("final_answer", None),
        )
        return result

    def _handle_child_death(self) -> str:
        if not self.process:
            raise ExecutorError("Process is not initialised")
        self.process.join(1)
        code = self.process.exitcode
        self.close(True)
        self.start()
        return f"The sandbox process crashed (exit code {code}) while running your code. It was restarted: all variables and functions defined earlier were lost."

    def manual(self, compact: bool = True) -> str:
        bridge = self.bridge
        return generate_manual(
            self.config,
            self.tools,
            resources=bridge.resources if bridge else [],
            resource_templates=bridge.resource_templates if bridge else [],
            prompts=bridge.prompts if bridge else [],
            compact=compact,
        )
