import time

from smith.agent.budget import Limits
from smith.agent.prompts import build_system_prompt
from smith.extraction.parser import CodeExtractor, ExtractionResult
from smith.llm.client import LLMClient, LLMError
from smith.models.output import SolutionOutput, StepMetrics
from smith.sandbox.executor import ExecutionResult, SandboxExecutor


MARGE = 20

MAX_CHARS = 500
HEAD_CHARS = 200
KEEP_LAST = 3
PREFIX = "Observation:\n"


class Agent:
    def __init__(
        self, client: LLMClient, executor: SandboxExecutor, limits: Limits
    ) -> None:
        self.client = client
        self.executor = executor
        self.limits = limits
        self.extractor = CodeExtractor()

    def _budget_error(
        self, steps: list[StepMetrics], start: float
    ) -> str | None:
        elapsed = time.monotonic() - start
        if elapsed > self.limits.max_seconds - MARGE:
            return "time budget exceeded"
        used = sum(s.input_tokens for s in steps)
        next_call = steps[-1].input_tokens if steps else 0
        if used + next_call > self.limits.max_input_tokens:
            return "input token budget exceeded"
        out = sum(s.output_tokens for s in steps)
        if out >= self.limits.max_output_tokens:
            return "output token budget exceeded"
        return None

    def _observe(
        self, result: ExtractionResult, exe: ExecutionResult | None
    ) -> str:
        parts = []
        if exe is not None:
            parts += [exe.stdout, exe.stderr, exe.error]
        parts.extend(result.warnings)
        text = "\n".join(p for p in parts if p)
        return text or "(no output)"

    def _compact(self, messages: list) -> list:
        observations = [
            k
            for k, element in enumerate(messages)
            if element.get("role", "") == "user"
            and element.get("content", "").startswith(PREFIX)
        ]
        keep = set(observations[-KEEP_LAST:])

        final = []
        for k, element in enumerate(messages):
            content = element.get("content", "")
            if (
                element.get("role", "") == "user"
                and len(content) > MAX_CHARS
                and k not in keep
                and k > 1
            ):
                body = content.removeprefix(PREFIX)
                head = body[:HEAD_CHARS]
                final.append(
                    {
                        "role": element["role"],
                        "content": PREFIX
                        + head
                        + f"\n[... older output truncated: {len(body) - len(head)} more characters hidden. Call the tool again if you still need this information ...]",
                    }
                )
            else:
                final.append(element)

        return final

    def run(
        self, task_id: str, benchmark: str, task_prompt: str
    ) -> SolutionOutput:
        start = time.monotonic()
        system = build_system_prompt(self.executor.manual())
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": task_prompt},
        ]
        steps: list[StepMetrics] = []
        solution = ""
        error: str | None = None
        for i in range(1, self.limits.max_steps + 1):
            error = self._budget_error(steps, start)
            if error:
                break
            left = self.limits.max_output_tokens - sum(
                s.output_tokens for s in steps
            )
            try:
                resp = self.client.generate(
                    self._compact(messages),
                    stop=["<end_code>"],
                    max_tokens=left,
                )
            except LLMError as e:
                error = str(e)
                break
            result = self.extractor.extract(resp.text)
            exe = None
            if result.code:
                exe = self.executor.execute_code(result.code)
            observation = self._observe(result, exe)
            steps.append(
                StepMetrics(
                    step=i,
                    llm_output=resp.text,
                    sandbox_input=result.code or "",
                    sandbox_output=observation,
                    **resp.model_dump(exclude={"text", "model_name"}),
                )
            )
            if exe is not None and exe.final_answer is not None:
                solution = exe.final_answer
                break
            messages.append({"role": "assistant", "content": resp.text})
            messages.append(
                {"role": "user", "content": f"Observation:\n{observation}"}
            )
        if not solution and error is None:
            error = "No final_answer before the step limit"
        return SolutionOutput(
            task_id=task_id,
            benchmark=benchmark,
            success=bool(solution),
            solution=solution,
            iterations=len(steps),
            total_requests=sum(s.retries + 1 for s in steps),
            total_input_tokens=sum(s.input_tokens for s in steps),
            total_output_tokens=sum(s.output_tokens for s in steps),
            total_time_seconds=time.monotonic() - start,
            steps=steps,
            system_prompt=system,
            error=error,
        )
