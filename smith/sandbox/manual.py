"""Sandbox manual: the text given to the LLM to explain what it can call.

The manual is generated from what the MCP bridge discovered (tools,
resources, resource templates and prompts), so it automatically follows the
connected server.
"""

import inspect
from typing import Any

from smith.models.sandbox_config import SandboxConfig

JSON_TO_PYTHON = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "object": "dict",
    "null": "None",
}

DESCRIPTION_LIMIT = 300


def schema_to_type(schema: Any) -> str:
    """Translate one JSON schema into a Python type annotation."""
    if not isinstance(schema, dict):
        return "Any"

    for key in ("anyOf", "oneOf"):
        if isinstance(schema.get(key), list):
            options = []
            for option in schema[key]:
                text = schema_to_type(option)
                if text not in options:
                    options.append(text)
            if "None" in options:
                options.remove("None")
                options.append("None")
            return " | ".join(options) if options else "Any"

    if "$ref" in schema:
        return "dict"

    json_type = schema.get("type")
    if isinstance(json_type, list):
        return schema_to_type({"anyOf": [{"type": t} for t in json_type]})
    if json_type == "array":
        items = schema.get("items")
        return f"list[{schema_to_type(items)}]" if items else "list"
    return JSON_TO_PYTHON.get(json_type, "Any")


def tool_signature(tool: dict) -> str:
    """Build `name(param: type, opt: type = default) -> str` for one tool."""
    schema = tool.get("input_schema") or {}
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])

    mandatory = []
    optional = []
    for name, prop in properties.items():
        annotation = schema_to_type(prop)
        if name in required:
            mandatory.append(f"{name}: {annotation}")
        else:
            default = prop.get("default") if isinstance(prop, dict) else None
            optional.append(f"{name}: {annotation} = {default!r}")

    return f"{tool.get('name')}({', '.join(mandatory + optional)}) -> str"


def format_description(description: str | None, compact: bool) -> str:
    """Clean a description; in compact mode keep the first paragraph only."""
    if not description:
        return ""
    text = inspect.cleandoc(description)
    if compact:
        text = text.split("\n\n")[0]
        text = " ".join(text.split())
        if len(text) > DESCRIPTION_LIMIT:
            text = text[:DESCRIPTION_LIMIT].rstrip() + "..."
    return text


def indent(text: str) -> str:
    return "\n".join(
        "    " + line if line else line for line in text.splitlines()
    )


def generate_manual(
    config: SandboxConfig,
    tools: list[dict],
    resources: list[dict] | None = None,
    resource_templates: list[dict] | None = None,
    prompts: list[dict] | None = None,
    compact: bool = True,
) -> str:
    resources = resources or []
    resource_templates = resource_templates or []
    prompts = prompts or []

    sections = [
        "# Sandbox\n"
        "Your Python code runs in a persistent sandbox: variables and functions "
        "are kept between executions. Use print() to see values.\n"
        f"Allowed imports: {', '.join(config.authorized_imports)}.\n"
        f"Time limit: {config.max_execution_time_seconds} s per execution. "
        f"Files: only under {', '.join(config.allowed_directories)}.\n"
        "Call the functions below with keyword arguments. They return strings "
        "(use json.loads when the text is JSON) and raise ToolCallError on failure."
    ]

    functions = [
        "## Functions",
        "final_answer(answer) -> ends the task with this answer.",
    ]
    for tool in tools:
        entry = tool_signature(tool)
        description = format_description(tool.get("description"), compact)
        if description:
            entry += "\n" + indent(description)
        functions.append(entry)
    sections.append("\n\n".join(functions))

    if resources or resource_templates:
        lines = ["## Resources", "read_resource(uri: str) -> str"]
        for resource in resources:
            description = format_description(resource.get("description"), True)
            lines.append(
                f"- {resource.get('uri')}"
                + (f": {description}" if description else "")
            )
        for template in resource_templates:
            description = format_description(template.get("description"), True)
            lines.append(
                f"- {template.get('uri_template')}"
                + (f": {description}" if description else "")
                + " (replace the {...} part)"
            )
        sections.append("\n".join(lines))

    if prompts:
        lines = ["## Prompts", "get_prompt(name: str, **arguments) -> str"]
        for prompt in prompts:
            arguments = [
                argument["name"]
                if argument.get("required")
                else f"[{argument['name']}]"
                for argument in prompt.get("arguments", [])
            ]
            description = format_description(prompt.get("description"), True)
            lines.append(
                f"- {prompt.get('name')}({', '.join(arguments)})"
                + (f": {description}" if description else "")
            )
        sections.append("\n".join(lines))

    return "\n\n".join(sections) + "\n"
