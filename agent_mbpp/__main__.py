from dotenv import load_dotenv
import argparse
from pathlib import Path
import os
import sys
from smith.llm.client import LLMClient
from smith.models.sandbox_config import SandboxConfig
from smith.models.task import MBPPTaskInput
from smith.sandbox.executor import SandboxExecutor
from smith.agent.loop import Agent
from smith.agent.budget import MBPP
from smith.sandbox.mcp_bridge import MCPBridge


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--task-file", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--model-name", default="mistral")
    p.add_argument("--provider-url", default="https://openrouter.ai/api/v1")
    return p.parse_args()


def load_task(path: str) -> MBPPTaskInput:
    with open(path, "r", encoding="utf-8") as f:
        return MBPPTaskInput.model_validate_json(f.read())


def build_prompt(task: MBPPTaskInput) -> str:
    tests = "\n".join(task.test_list)
    imports = "\n".join(task.test_imports) or "(none)"
    return (f"Task: {task.task_definition}\n"
            f"Use exactly this signature: {task.function_definition}\n"
            f"Your code must pass these tests:\n{tests}\n"
            f"Required imports:\n{imports}\n"
            "Test it with run_tests(code=..., test_list=...), "
            "then call final_answer(code).")


def get_api_keys(url: str) -> list[str]:
    pass


def main():
    load_dotenv()
    print("agent_mbpp: TODO")


if __name__ == "__main__":
    main()
