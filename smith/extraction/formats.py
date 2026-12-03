import json
import re

HERMES = r"<tool_call>\s*(\{.*?\})\s*</tool_call>"
XML_INVOKE = r'<invoke name="(\w+)">(.*?)</invoke>'
XML_PARAM = r'<parameter name="(\w+)">(.*?)</parameter>'
REACT = r"Action:\s*(\w+)\s*\nAction Input:\s*(.+)"


def to_call(name: object, args: object) -> str | None:
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    if not name.isidentifier() or not all(
        isinstance(k, str) and k.isidentifier() for k in args
    ):
        return None
    if name == "final_answer":
        value = next(iter(args.values()), None)
        return f"final_answer({value!r})"
    params = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return f"print({name}({params}))"


def _load_json(raw: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def from_hermes(text: str) -> list[str]:
    calls = []
    for raw in re.findall(HERMES, text, re.DOTALL):
        data = _load_json(raw)
        if not isinstance(data, dict):
            continue
        args = data.get("arguments", {})
        if isinstance(args, str):
            args = _load_json(args)
        calls.append(to_call(data.get("name"), args))
    return [c for c in calls if c]


def from_xml(text: str) -> list[str]:
    calls = []
    for name, body in re.findall(XML_INVOKE, text, re.DOTALL):
        args = {}
        for key, value in re.findall(XML_PARAM, body, re.DOTALL):
            parsed = _load_json(value)
            args[key] = value if parsed is None else parsed
        calls.append(to_call(name, args))
    return [c for c in calls if c]


def from_react(text: str) -> list[str]:
    calls = []
    for name, raw in re.findall(REACT, text):
        calls.append(to_call(name, _load_json(raw.strip())))
    return [c for c in calls if c]


def convert(text: str) -> str | None:
    calls = from_hermes(text) or from_xml(text) or from_react(text)
    return "\n".join(calls) if calls else None
