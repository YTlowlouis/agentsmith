import argparse
from pydantic import ValidationError
import sys
import codeop

from smith.models.sandbox_config import SandboxConfig
from smith.sandbox.mcp_bridge import MCPBridge, MCPBridgeError
from smith.sandbox.executor import ExecutorError, SandboxExecutor


def main() -> int:
    parser = argparse.ArgumentParser(description="Sandbox cli")

    group = parser.add_mutually_exclusive_group()

    parser.add_argument(
        "config_file",
        nargs="?",
        default="sandbox_template.json",
        metavar="config-file",
    )

    group.add_argument("--mcp-stdio")
    group.add_argument("--mcp-server")

    args = parser.parse_args()

    try:
        with open(args.config_file, "r", encoding="utf-8") as f:
            config = SandboxConfig.model_validate_json(f.read())

        if args.mcp_server:
            try:
                with MCPBridge(url=args.mcp_server) as bridge:
                    repl(SandboxExecutor(config, bridge))
            except MCPBridgeError as e:
                print(e, file=sys.stderr)
                return 1
        elif args.mcp_stdio:
            try:
                with MCPBridge(command=args.mcp_stdio) as bridge:
                    repl(SandboxExecutor(config, bridge))
            except MCPBridgeError as e:
                print(e, file=sys.stderr)
                return 1

        else:
            repl(SandboxExecutor(config))

    except FileNotFoundError:
        print(f"File: {args.config_file} does not exist", file=sys.stderr)
        return 1
    except ValidationError as e:
        print(f"Invalid Config file: {e}", file=sys.stderr)
        return 1

    return 0


def repl(executor: SandboxExecutor):
    with executor as executor:
        print("Sandbox ready!")
        print(
            f"List of tools: {', '.join(sorted(executor.tool_names)) if executor.tool_names else 'None'}"
        )
        text = ""
        while True:
            try:
                line = input(">>> " if not text else "... ")
                if not text and line.strip() in {"exit", "exit()", "quit"}:
                    break
                if not text and line.rstrip() == "manual":
                    print(executor.manual(compact=False))
                continue
                if not text and not line:
                    continue
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print("KeyboardInterrupt")
                text = ""
                continue
            text += line
            try:
                response = codeop.compile_command(text, "<sandbox>", "single")
            except SyntaxError:
                response = True
            if response is None:
                text += "\n"
                continue

            try:
                result = executor.execute_code(text)
            except ExecutorError as e:
                print(e, file=sys.stderr)
                text = ""
                continue
            except KeyboardInterrupt:
                print("Interrupted, sandbox restarted")
                text = ""
                continue

            sys.stdout.write(result.stdout)
            sys.stderr.write(result.stderr)
            if result.error and not result.error.endswith("\n"):
                sys.stderr.write(result.error + "\n")
            else:
                sys.stderr.write(result.error)
            if result.final_answer is not None:
                sys.stdout.write(f"Final answer: {result.final_answer}\n")
            text = ""


if __name__ == "__main__":
    raise SystemExit(main())
