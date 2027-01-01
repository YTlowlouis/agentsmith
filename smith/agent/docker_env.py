import subprocess
import os
import sys
import secrets
import pathlib
import tempfile
import time


class DockerError(Exception):
    pass


class DockerEnv:
    def __init__(self, task, tool_path: str) -> None:
        self.task = task
        self.tool_path = tool_path
        self.name = f"agentsmith-{task.instance_id}-{secrets.token_hex(4)}"

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _docker(
        self, args: list[str], timeout: int | None = 60, check: bool = True
    ):
        try:
            result = subprocess.run(
                ["docker", *args],
                timeout=timeout,
                capture_output=True,
                text=True,
            )
        except FileNotFoundError as e:
            raise DockerError("Docker is not installed") from e
        except subprocess.TimeoutExpired as e:
            raise DockerError(
                f"docker {' '.join(args)} timed out at {timeout} seconds."
            ) from e
        if check and result.returncode != 0:
            raise DockerError(
                f"docker {' '.join(args)} failed. Error: {result.stderr}"
            )
        return result

    def start(self):
        image = self.task.docker_image
        result = self._docker(["image", "inspect", image], 30, check=False)
        if result.returncode != 0:
            sys.stderr.write(f"Pulling image: {image} ...\n")
            self._docker(["pull", image], 900)

        self._docker(
            [
                "run",
                "-d",
                "--rm",
                "--name",
                self.name,
                image,
                "sleep",
                "1000",
            ],
            60,
        )

        try:
            local_path = pathlib.Path(__file__).parent.parent.parent
            self._docker(
                [
                    "cp",
                    str(local_path / "mcp_tools_swebench.py"),
                    f"{self.name}:/mcp_tools_swebench.py",
                ],
                60,
            )

            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".sh", delete=False
            ) as file:
                file.write(self.task.eval_script)
            try:
                self._docker(["cp", file.name, f"{self.name}:/eval.sh"], 60)
            finally:
                os.remove(file.name)

            self._docker(["exec", self.name, "chmod", "+x", "/eval.sh"], 60)

            sys.stderr.write("Installing mcp in the container ...\n")
            for i in range(3):
                try:
                    self._docker(
                        [
                            "exec",
                            self.name,
                            "/opt/miniconda3/bin/python",
                            "-m",
                            "pip",
                            "install",
                            "-q",
                            "--disable-pip-version-check",
                            "mcp",
                        ],
                        300,
                        True,
                    )
                    break
                except DockerError:
                    if i == 2:
                        raise
                    sys.stderr.write("pip install failed, retrying ...\n")
                    time.sleep((i + 1) * 5)
        except DockerError:
            self.close()
            raise

    def close(self):
        self._docker(["rm", "-f", self.name], 60, check=False)

    @property
    def mcp_command(self) -> str:
        return f"docker exec -i -e TESTBED_PATH=/testbed -e PYTHONWARNINGS=ignore -e PREFIX_DOCKER='source /opt/miniconda3/bin/activate testbed && ' {self.name} /opt/miniconda3/bin/python /mcp_tools_swebench.py"
