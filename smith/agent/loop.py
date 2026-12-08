import time

from smith.agent.budget import Limits
from smith.agent.prompts import build_system_prompt
from smith.extraction.parser import CodeExtractor, ExtractionResult
from smith.llm.client import LLMClient, LLMError
from smith.models.output import SolutionOutput, StepMetrics
from smith.sandbox.executor import ExecutionResult, SandboxExecutor


MARGE = 20


class Agent:
    def __init__(self,
                 client: LLMClient,
                 executor: SandboxExecutor,
                 limits: Limits) -> None:
        self.client = client
        self.executor = executor
        self.limits = limits
        self.extractor = CodeExtractor()

    def _budget_error(self, steps: list[StepMetrics],
                      start: float) -> str | None:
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

    def _observe(self, result: ExtractionResult,
                exe: ExecutionResult | None) -> str:
        parts = []
        if exe != None:
            parts += [exe.stdout, exe.stderr, exe.error]
    3. Ajoutez les warnings avec parts.extend(result.warnings).
    4. Assemblez avec text = "\n".join(p for p in parts if p).
    5. Renvoyez return text or "(no output)".