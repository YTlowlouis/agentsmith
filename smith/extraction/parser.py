import re
from pydantic import BaseModel

from smith.extraction.formats import convert


class ExtractionResult(BaseModel):
    code: str | None
    warnings: list[str] = []


class CodeExtractor:
    PYTHON_BLOCK = r"```(?:python|py)?[ \t]*\n(.*?)```"
    PYTHON_UNCLOSED = r"```(?:python|py)?[ \t]*\n(.*)"
    END_MARKER = "<end_code>"
    UNCLOSED_WARNING = (
        "Your ```python block was not closed with ```. I executed "
        "everything after ```python until the end of your message."
    )
    NO_CODE_WARNING = (
        "No code block found in your message, nothing was executed. "
        "Write your code like this:\n"
        "```python\n# your code here\n```<end_code>"
    )
    FORMAT_WARNING = (
        "I converted your tool call to Python and executed it. "
        "Next time write Python directly in a ```python block."
    )

    def extract(self, text: str) -> ExtractionResult:
        blocs = re.findall(self.PYTHON_BLOCK, text, re.DOTALL)
        if blocs:
            return ExtractionResult(code="\n\n".join(blocs).strip())

        match = re.search(self.PYTHON_UNCLOSED, text, re.DOTALL)
        if match:
            code = match.group(1).split(self.END_MARKER)[0].strip()
            if code:
                return ExtractionResult(
                    code=code, warnings=[self.UNCLOSED_WARNING]
                )

        code = convert(text)
        if code:
            return ExtractionResult(code=code, warnings=[self.FORMAT_WARNING])
        return ExtractionResult(code=None, warnings=[self.NO_CODE_WARNING])
