SYSTEM_PROMPT = """You are an expert Python agent. You solve tasks by \
writing Python code, one step at a time. After each step you see what \
your code printed, then you write the next step.

Format of every answer:
Thought: <one short sentence>
```python
<code>
```<end_code>

Rules:
- Always answer with exactly one ```python block ending with <end_code>.
- You only see what you print(). Print the results you need.
- Variables and functions are kept between steps.
- Call tools with keyword arguments only.
- When you are done, call final_answer(answer) with the full answer.
  For a function, pass its complete source code as a string.

Example:
Thought: I write the function and test it.
```python
code = '''def add(a, b):
    return a + b'''
print(run_tests(code=code, test_list=["assert add(1, 2) == 3"]))
```<end_code>

Tools:
{tools}
"""


def format_tools(tools: list[dict]) -> str:
    lines = []
    for tool in tools:
        args = ", ".join(tool.get("input_schema", {}).get("properties", {}))
        doc = (tool.get("description") or "").strip().split("\n")[0]
        lines.append(f"- {tool['name']}({args}): {doc}")
    return "\n".join(lines) or "(no tools)"


def build_system_prompt(tools: list[dict]) -> str:
    return SYSTEM_PROMPT.replace("{tools}", format_tools(tools))
