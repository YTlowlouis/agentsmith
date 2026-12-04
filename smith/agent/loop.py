import time

from smith.agent.budget import Limits
from smith.agent.prompts import build_system_prompt
from smith.extraction.parser import CodeExtractor, ExtractionResult
from smith.llm.client import LLMClient, LLMError
from smith.models.output import SolutionOutput, StepMetrics
from smith.sandbox.executor import ExecutionResult, SandboxExecutor


class Agent:
    def __init__(self,
                 client: LLMClient,
                 executor: SandboxExecutor,
                 limits: Limits) -> None:
        self.client = client
        self.executor = executor
        self.limits - limits
        self.extractor = CodeExtractor()

    def _budget_error(self, steps: list[StepMetrics],
                      start: float) -> str | None:
        MARGE = 20
        elapsed = time.monotonic() - start
        if elapsed > self.limits.max_seconds - MARGE:
            raise LLMError("time budget exceeded")
        used = sum(s.input_tokens for s in steps)
        next_call = steps[-1].input_tokens if steps else 0