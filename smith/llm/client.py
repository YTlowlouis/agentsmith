import time
import openai
from openai import OpenAI
from pydantic import BaseModel


class LLMError(Exception):
    pass


class LLMResponse(BaseModel):
    text: str
    input_tokens: int
    output_tokens: int
    request_time_ms: float
    retries: int
    api_url: str
    model_name: str


RETRYABLE = (
    openai.RateLimitError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.InternalServerError,
)


class LLMClient:
    def __init__(
        self,
        base_url: str,
        api_keys: list[str],
        model: str,
        max_retries: int = 5,
        timeout_s: float = 60,
        fallback_model: str | None = None
    ) -> None:
        if not api_keys:
            raise LLMError(f"No API key given for {base_url}")
        self.base_url = base_url
        self.api_keys = api_keys
        self.model = model
        self.fallback_model = fallback_model
        self.max_retries = max_retries
        self.key_index = 0
        self.clients = [
            OpenAI(
                base_url=base_url, api_key=key, max_retries=0,
                timeout=timeout_s
            )
            for key in api_keys
        ]

    def _rotate_key(self) -> None:
        self.key_index = (self.key_index + 1) % len(self.clients)

    def generate(
        self,
        messages: list[dict],
        stop: list[str] | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        extra_body = None
        if "nvidia/nemotron-3.5-super-vl:free" in self.model:
            # hidden reasoning counts as output tokens (1500 max on MBPP)
            extra_body = {"reasoning": {"enabled": False}}
            if self.fallback_model:
                extra_body["models"] = [self.model, self.fallback_model]
        retries = 0
        while True:
            client = self.clients[self.key_index]
            start = time.monotonic()
            try:
                response = client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    stop=stop,
                    max_tokens=max_tokens,
                    temperature=0,
                    extra_body=extra_body,
                )
                break
            except RETRYABLE as e:
                if retries >= self.max_retries:
                    raise LLMError(
                        f"{self.model}: gave up after {retries} retries: "
                        f"{type(e).__name__}: {e}"
                    ) from e
                if isinstance(e, openai.RateLimitError):
                    self._rotate_key()
                retries += 1
                time.sleep(min(2**retries, 30))
            except openai.APIError as e:
                raise LLMError(
                    f"{self.model}: {type(e).__name__}: {e}"
                ) from e

        elapsed_ms = (time.monotonic() - start) * 1000
        usage = response.usage
        text = response.choices[0].message.content if response.choices else ""
        return LLMResponse(
            text=text or "",
            input_tokens=usage.prompt_tokens if usage else 0,
            output_tokens=usage.completion_tokens if usage else 0,
            request_time_ms=elapsed_ms,
            retries=retries,
            api_url=self.base_url,
            model_name=response.model or self.model,
        )
