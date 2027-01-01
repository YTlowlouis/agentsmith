"""Manual check of DockerEnv + MCPBridge on a real SWE-bench task.

Usage (from the repository root, Docker running):
    uv run python scripts/check_docker_env.py path/to/swebench_task.json
"""

import subprocess
import sys

from smith.agent.docker_env import DockerEnv, DockerError
from smith.models.task import SWEBenchTaskInput
from smith.sandbox.mcp_bridge import MCPBridge, MCPBridgeError


def containers(name: str) -> str:
    result = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"name={name}",
            "--format",
            "{{.Names}} {{.Status}}",
        ],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() or "(none)"


def mcp_command(env: DockerEnv) -> str:
    if hasattr(env, "mcp_command"):
        return env.mcp_command
    return (
        f"docker exec -i -e TESTBED_PATH=/testbed -e PYTHONWARNINGS=ignore "
        f"{env.name} /opt/miniconda3/bin/python /mcp_tools_swebench.py"
    )


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1

    with open(sys.argv[1], encoding="utf-8") as f:
        task = SWEBenchTaskInput.model_validate_json(f.read())
    print(f"Task: {task.instance_id}")
    print(f"Image: {task.docker_image}")

    name = None
    try:
        with DockerEnv(task, "mcp_tools_swebench.py") as env:
            name = env.name
            print(f"\n[1] Container started: {name}")
            print("    docker ps:", containers(name))

            files = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "ls",
                    "-l",
                    "/eval.sh",
                    "/mcp_tools_swebench.py",
                ],
                capture_output=True,
                text=True,
            )
            print("[2] Files in the container:")
            print(
                "    "
                + (files.stdout.strip() or files.stderr.strip()).replace(
                    "\n", "\n    "
                )
            )

            command = mcp_command(env)
            print(f"[3] MCP command: {command}")
            try:
                bridge = MCPBridge(command=command, ready_timeout=30)
            except TypeError:
                bridge = MCPBridge(command=command)

            with bridge:
                names = [tool["name"] for tool in bridge.list_tools()]
                print(f"[4] {len(names)} tools: {', '.join(names)}")

                listing = bridge.call_tool(
                    "list_files", {"directory": "/testbed", "pattern": "*.py"}
                )
                first_lines = listing["text"].splitlines()[:5]
                print(
                    f"[5] list_files (is_error={listing['is_error']}), first lines:"
                )
                for line in first_lines:
                    print("    " + line)

                print("[6] run_tests (can take a few minutes)...")
                tests = bridge.call_tool("run_tests", {})
                print(f"    is_error={tests['is_error']}, last lines:")
                for line in tests["text"].splitlines()[-10:]:
                    print("    " + line)

    except (DockerError, MCPBridgeError) as e:
        print(f"\nERROR: {type(e).__name__}: {e}")
        return 1
    finally:
        if name:
            print(f"\n[7] After cleanup, docker ps -a: {containers(name)}")

    print("\nAll steps passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
