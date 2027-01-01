from dotenv import load_dotenv
import argparse
import signal
import sys
import time

from agent_mbpp.__main__ import get_api_keys
from smith.agent.budget import SWEBENCH
from smith.agent.docker_env import DockerEnv
from smith.agent.loop import Agent
from smith.llm.client import LLMClient
from smith.models.output import SolutionOutput
from smith.models.sandbox_config import SandboxConfig
from smith.models.task import SWEBenchTaskInput
from smith.sandbox.executor import SandboxExecutor
from smith.sandbox.mcp_bridge import MCPBridge


def sigterm(signum: int, frame) -> None:
    raise SystemExit(128 + signum)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--task-file", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--model-name", default="nvidia/nemotron-3.5-super-vl:free")
    p.add_argument(
        "--fallback-model", default="nvidia/nemotron-3.5-lightning:free"
    )
    p.add_argument("--provider-url", default="https://openrouter.ai/api/v1")
    return p.parse_args()


def build_prompt(task: SWEBenchTaskInput) -> str:
    return (
        "You must fix the following issue in the Python repository located "
        "in /testbed.\n\n"
        "<issue>\n"
        f"{task.problem_statement.strip()}\n"
        "</issue>\n\n"
        "Method:\n"
        "1. Locate: find the code involved with search_code(...) or "
        "search_function_or_class_definition_in_code(...), then read it with "
        "read_file(...).\n"
        "2. Reproduce: write a tiny script that shows the bug and run it with "
        "run_command(command=\"python -c '...'\").\n"
        "3. Fix: change the source with edit_file(filepath=..., old_str=..., "
        "new_str=...). old_str must match the file exactly and only once. "
        "Keep the fix minimal.\n"
        "4. Verify: run your script again, then print(run_tests()).\n"
        "5. Submit: when the tests pass, call final_answer(get_patch()).\n\n"
        "Rules:\n"
        "- Never modify the test files.\n"
        "- Always print() the result of a tool call, otherwise you will not "
        "see it.\n"
        "- You may call several tools in the same code block to save steps.\n"
        "- Use absolute paths starting with /testbed.\n"
    )


def load_task(path: str) -> SWEBenchTaskInput:
    with open(path, "r", encoding="utf-8") as f:
        return SWEBenchTaskInput.model_validate_json(f.read())


def failed_output(
    task: SWEBenchTaskInput, start: float, error: str
) -> SolutionOutput:
    return SolutionOutput(
        task_id=task.instance_id,
        benchmark="swebench",
        success=False,
        solution="",
        iterations=0,
        total_requests=0,
        total_input_tokens=0,
        total_output_tokens=0,
        total_time_seconds=time.monotonic() - start,
        error=error,
    )


def write_output(path: str, output: SolutionOutput) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(output.model_dump_json(indent=2))


def main() -> int:
    load_dotenv()
    signal.signal(signal.SIGTERM, sigterm)
    args = parse_args()

    try:
        task = load_task(args.task_file)
    except Exception as e:
        print(
            f"Cannot read task file: {type(e).__name__}: {e}", file=sys.stderr
        )
        return 1

    start = time.monotonic()
    try:
        api_keys = get_api_keys(args.provider_url)
        client = LLMClient(
            base_url=args.provider_url,
            api_keys=api_keys,
            model=args.model_name,
            max_retries=6,
            timeout_s=30,
            fallback_model=args.fallback_model,
        )

        with DockerEnv(task, "mcp_tools_swebench.py") as env:
            with MCPBridge(command=env.mcp_command) as bridge:
                with SandboxExecutor(SandboxConfig(), bridge) as executor:
                    output = Agent(client, executor, SWEBENCH).run(
                        task.instance_id, "swebench", build_prompt(task)
                    )
    except (SystemExit, KeyboardInterrupt) as e:
        write_output(
            args.output,
            failed_output(task, start, f"Interrupted ({type(e).__name__})"),
        )
        raise
    except Exception as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        output = failed_output(task, start, f"{type(e).__name__}: {e}")

    write_output(args.output, output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
