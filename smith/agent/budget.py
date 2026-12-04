from pydantic import BaseModel


class Limits(BaseModel):
    max_steps: int
    max_input_tokens: int
    max_output_tokens: int
    max_seconds: float


MBPP = Limits(max_steps=10,
              max_input_tokens=6000,
              max_output_tokens=1500,
              max_seconds=120)

SWEBENCH = Limits(max_steps=30,
                  max_input_tokens=300000,
                  max_output_tokens=10000,
                  max_seconds=900)
