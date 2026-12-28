from dotenv import load_dotenv
import argparse
from pathlib import Path
import os
import sys
from smith.llm.client import LLMClient, LLMError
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
    p.add_argument("--model-name", default="nvidia/nemotron-3.5-super-vl:free")
    p.add_argument("--fallback-model",
                   default="nvidia/nemotron-3.5-lightning:free")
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
            "Test it with print(run_tests(code=..., test_list=...)), "
            "then call final_answer(answer=code).")


def get_api_keys(url: str) -> list[str]:
    dict_key = {"openrouter": "OPENROUTER_API_KEY",
                "groq": "GROQ_API_KEY",
                "mistral": "MISTRAL_API_KEY",
                "googleapis": "GEMINI_API_KEY"}
    for word, key in dict_key.items():
        if word in url:
            raw = os.getenv(key, "")
            return [k for k in raw.split(",") if k]
    return []


def main():
    load_dotenv()
    args = parse_args()
    task = load_task(args.task_file)
    try:
        client = LLMClient(base_url=args.provider_url,
                           api_keys=get_api_keys(args.provider_url),
                           model=args.model_name,
                           max_retries=2,
                           timeout_s=30,
                           fallback_model=args.fallback_model)
    except LLMError as e:
        print(f"Error: {e} (check your .env)", file=sys.stderr)
        sys.exit(1)
    tools = Path(__file__).parent.parent / "mcp_tools_mbpp.py"
    cmd = f"{sys.executable} {tools}"
    with MCPBridge(command=cmd) as bridge:
        with SandboxExecutor(SandboxConfig(), bridge) as executor:
            out = Agent(client, executor, MBPP).run(
                str(task.task_id), "mbpp", build_prompt(task))
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(out.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
