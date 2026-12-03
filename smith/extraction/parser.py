import re
from pydantic import BaseModel


class ExtractionResult(BaseModel):
    code: str | None
    warnings: list[str] = []


class CodeExtractor:
    PYTHON_BLOCK = r"```(?:python|py)?[ \t]*\n(.*?)```"

    def extract(self, text: str) -> ExtractionResult:
        blocs = re.findall(self.PYTHON_BLOCK, text, re.DOTALL)
        if blocs:
            return ExtractionResult(code="\n\n".join(blocs).strip())
        return ExtractionResult(code=None)
