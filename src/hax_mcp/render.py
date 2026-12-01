from __future__ import annotations

import base64
import binascii
import contextlib
import json
import mimetypes
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Final, Optional, cast

from . import JsonObject, JsonValue
from .text import (
    AGENT_LINE_BYTES,
    PLAIN,
    Role,
    Style,
    clip,
    display_width,
    dump_json,
    one_line,
    sanitize_text,
)

SIGNATURE_PARAMS: Final = 8
SUMMARY_CHARS: Final = 120
TYPE_CHARS: Final = 300
COMPOSITIONS: Final = ("anyOf", "oneOf", "allOf")
SCHEMA_HINT: Final = "additional constraints: see --json"
ABBREVIATION_NOTE: Final = "… marks parts left out; --json has the full schema."


@dataclass(frozen=True)
class TypeStyle:
    objects: int  # levels of nested objects whose fields are written out
    values: int  # enum values listed before "…"
    rules: bool  # whether to note constraints beyond the shape


DETAILED: Final = TypeStyle(objects=2, values=12, rules=True)
BRIEF: Final = TypeStyle(objects=0, values=3, rules=False)


def literal(value: JsonValue) -> str:
    """`value` as JSON, escaping what output sanitizing would drop or take for a line break."""
    text = json.dumps(value, ensure_ascii=False)
    unsafe = "[\x7f-\x9f\u2028\u2029\ud800-\udfff]"
    return re.sub(unsafe, lambda match: f"\\u{ord(match.group()):04x}", text)


def utf8_bytes(text: str) -> int:
    # Output sanitizing drops lone surrogates, which strict encoding rejects.
    return len(text.encode(errors="surrogatepass"))


def resolve_ref(ref: str, defs: JsonObject) -> JsonValue:
    for prefix in ("#/$defs/", "#/definitions/"):
        if ref.startswith(prefix):
            return defs.get(ref[len(prefix) :])
    return None


def field_choice_rule(schema: JsonObject) -> str:
    keys = schema.keys() & COMPOSITIONS
    if len(keys) != 1 or "allOf" in keys:
        return ""
    key = keys.pop()
    options = schema[key]
    if not isinstance(options, list) or not options:
        return ""
    names = []
    for option in options:
        if not isinstance(option, dict) or option.keys() != {"required"}:
            return ""
        required = option["required"]
        if not isinstance(required, list) or len(required) != 1 or not isinstance(required[0], str):
            return ""
        names.append(required[0])
    if key == "oneOf" and len(set(names)) != len(names):
        return ""
    count = "exactly one" if key == "oneOf" else "at least one"
    return f"{count} of: {', '.join(names)}"


def is_object(schema: JsonValue, defs: JsonObject, refs: frozenset[str] = frozenset()) -> bool:
    """Whether the schema's types admit only objects."""
    if not isinstance(schema, dict):
        return False
    ref = schema.get("$ref")
    if isinstance(ref, str):
        return ref not in refs and is_object(resolve_ref(ref, defs), defs, refs | {ref})
    if schema.get("type") == "object":
        return True
    all_of = schema.get("allOf")
    if isinstance(all_of, list) and any(is_object(part, defs, refs) for part in all_of):
        return True
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, list) and options and all(is_object(o, defs, refs) for o in options):
            return True
    return False


def abbreviation(schema: JsonValue, defs: JsonObject) -> str:
    return "{…}" if is_object(schema, defs) else "…"


def union(groups: Iterable[list[str]]) -> list[str]:
    return list(dict.fromkeys(member for group in groups for member in group))


def schema_type(schema: JsonValue, defs: JsonObject, style: TypeStyle = DETAILED) -> str:
    """A compact TypeScript-like type for a JSON Schema; `…` marks parts the style leaves out."""
    return " | ".join(alternatives(schema, defs, style, 0, frozenset()))


def fitted_type(schema: JsonValue, defs: JsonObject) -> str:
    """The most detailed type within TYPE_CHARS, writing out fewer levels of objects as needed."""
    for objects in range(DETAILED.objects, -1, -1):
        text = schema_type(schema, defs, replace(DETAILED, objects=objects))
        if len(text) <= TYPE_CHARS:
            return text
    return abbreviation(schema, defs)


def alternatives(
    schema: JsonValue, defs: JsonObject, style: TypeStyle, depth: int, refs: frozenset[str]
) -> list[str]:
    """The members of the schema's type as a union. `depth` counts the enclosing objects, and
    `refs` the definitions being expanded, so that a recursive one stops instead of looping."""
    if not isinstance(schema, dict):
        return ["never" if schema is False else "any"]
    ref = schema.get("$ref")
    if isinstance(ref, str):
        target = resolve_ref(ref, defs)
        if target is None:
            return ["…"]
        if ref in refs:
            return [abbreviation(target, defs)]
        return alternatives(target, defs, style, depth, refs | {ref})
    if "const" in schema:
        return [literal(schema["const"])]
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        values = [literal(value) for value in enum[: style.values]]
        return values + (["…"] if len(enum) > style.values else [])
    kind = schema.get("type")
    properties = schema.get("properties")
    compositions = schema.keys() & COMPOSITIONS
    if compositions:
        rule = field_choice_rule(schema)
        if len(compositions) == 1 and not rule and not properties and "allOf" not in compositions:
            options = schema[next(iter(compositions))]
            if isinstance(options, list) and options:
                types = union(alternatives(o, defs, style, depth, refs) for o in options)
                if "any" not in types:
                    return types
        base = {k: v for k, v in schema.items() if k not in compositions}
        shape = alternatives(base, defs, style, depth, refs)
        if shape == ["any"]:
            return [abbreviation(schema, defs)]
        if not style.rules:
            # Plain "object" would claim the compositions add nothing to its fields.
            return ["{…}" if member == "object" else member for member in shape]
        text = " | ".join(shape)
        if kind is None and properties:
            text = f"if object: {text}"
        if kind != "object":
            rule = ""
        return [f"{text} ({rule or SCHEMA_HINT})"]
    if isinstance(kind, list):
        return union(
            alternatives({**schema, "type": k}, defs, style, depth, refs)
            if isinstance(k, str)
            else [one_line(k)]
            for k in kind
        )
    if kind == "array":
        if "prefixItems" in schema:
            return ["[…]"]
        item = alternatives(schema.get("items"), defs, style, depth, refs)
        text = " | ".join(item)
        # Only a type with a note ends with ")"; group it so that "[]" does not read as the note's.
        grouped = len(item) > 1 or text.endswith(")")
        return [f"({text})[]" if grouped else f"{text}[]"]
    if isinstance(properties, dict) and properties and kind in (None, "object"):
        if depth >= style.objects:
            return ["{…}"]
        required = schema.get("required")
        required = required if isinstance(required, list) else []
        fields = (
            f"{name}{'' if name in required else '?'}: "
            + " | ".join(alternatives(value, defs, style, depth + 1, refs))
            for name, value in properties.items()
        )
        return ["{" + ", ".join(fields) + "}"]
    values = schema.get("additionalProperties")
    patterns = schema.get("patternProperties")
    if kind == "object" and (patterns or isinstance(values, dict) and values):
        if patterns or depth >= style.objects:
            return ["{…}"]
        value = " | ".join(alternatives(values, defs, style, depth + 1, refs))
        return [f"{{[key: string]: {value}}}"]
    return [kind if isinstance(kind, str) else "any"]


def schema_defs(schema: JsonObject) -> JsonObject:
    defs: JsonObject = {}
    for key in ("definitions", "$defs"):
        if isinstance(schema.get(key), dict):
            defs.update(cast(JsonObject, schema[key]))
    return defs


def parameters(tool: JsonObject) -> tuple[JsonObject, list[str], JsonObject]:
    schema = tool.get("inputSchema")
    schema = schema if isinstance(schema, dict) else {}
    properties = schema.get("properties")
    required = schema.get("required")
    return (
        properties if isinstance(properties, dict) else {},
        [name for name in required if isinstance(name, str)] if isinstance(required, list) else [],
        schema_defs(schema),
    )


def signature(
    tool: JsonObject,
    limit: Optional[int] = None,
    budget: Optional[int] = None,
    measure: Callable[[str], int] = utf8_bytes,
    style: Style = PLAIN,
) -> str:
    """The tool's name and parameters, required ones first. With a `budget` for the unstyled
    signature's `measure`, the parameters carry brief types, the longest abbreviated until it fits,
    or none when even abbreviated types do not fit."""
    properties, required, defs = parameters(tool)
    names = sorted(properties, key=lambda name: name not in required)
    shown = names if limit is None else names[:limit]
    types: dict[str, str] = {}

    def text(style: Style = PLAIN) -> str:
        params = []
        for name in shown:
            param = name if name in required else f"{name}?"
            params.append(f"{param}: {types[name]}" if name in types else param)
        if len(shown) < len(names):
            params.append("…")
        name = style(str(tool["name"]), Role.NAME)
        return name + style(f"({', '.join(params)})", Role.TYPE)

    if budget is not None:
        types = {name: schema_type(properties[name], defs, BRIEF) for name in shown}
        shorter = {name: abbreviation(properties[name], defs) for name in shown}

        def savings(name: str) -> int:
            return measure(types[name]) - measure(shorter[name])

        while types and measure(text()) > budget:
            name = max(types, key=savings)
            if savings(name) <= 0:
                types = {}
                break
            types[name] = shorter[name]
    return text(style)


def fitted_signature(tool: JsonObject, columns: int, style: Style) -> str:
    """The signature that fits in `columns` with the most parameters, or the name alone."""
    limit = SIGNATURE_PARAMS
    while limit > 0 and display_width(signature(tool, limit, columns, display_width)) > columns:
        limit -= 1
    return signature(tool, limit, columns, display_width, style)


def summary(description: object) -> str:
    text = one_line(description)
    end = re.search(r"(?<=[.!?])\s", text)
    sentence = text[: end.start()] if end else text
    return sentence if len(sentence) <= SUMMARY_CHARS else sentence[: SUMMARY_CHARS - 1] + "…"


def format_tools(
    tools: Sequence[JsonObject], style: Style = PLAIN, columns: Optional[int] = None
) -> str:
    """One line per tool, or within terminal `columns`, the signature and an indented summary, each
    shortened to fit on its own line."""
    lines = []
    for tool in tools:
        text = summary(tool.get("description"))
        if columns is None:
            # Keep each tool on one line where hax splits long ones.
            suffix = f" — {text}" if text else ""
            budget = AGENT_LINE_BYTES - utf8_bytes(suffix)
            line = signature(tool, SIGNATURE_PARAMS, budget, utf8_bytes, style)
            lines.append(line + style(suffix, Role.QUIET))
            continue
        lines.append(fitted_signature(tool, columns, style))
        if text:
            lines.append("  " + style(clip(text, columns - 2), Role.QUIET))
    return "\n".join(lines) if lines else "(no tools)"


def format_tool(tool: JsonObject, style: Style = PLAIN) -> str:
    lines = [signature(tool, style=style)]
    description = sanitize_text(tool.get("description")).strip()
    if description:
        lines.extend(["", description])
    properties, required, defs = parameters(tool)
    if properties:
        lines.extend(["", style("Parameters:", Role.HEADING)])
    types = []
    for name, schema in properties.items():
        types.append(fitted_type(schema, defs))
        param = style(name, Role.NAME) + ("" if name in required else "?")
        line = f"  {param}: {style(types[-1], Role.TYPE)}"
        if isinstance(schema, dict):
            if "default" in schema:
                line += f" = {json.dumps(schema['default'], ensure_ascii=False)}"
            text = one_line(schema.get("description"))
            line += f" — {text}" if text else ""
        lines.append(line)
    root = tool.get("inputSchema")
    if isinstance(root, dict) and root.keys() & COMPOSITIONS:
        rule = field_choice_rule(root)
        lines.append(f"  Requires {rule}" if rule else f"  {style(SCHEMA_HINT, Role.QUIET)}")
    annotations = tool.get("annotations")
    if isinstance(annotations, dict):
        if annotations.get("readOnlyHint") is True:
            lines.extend(["", style("Read-only.", Role.OK)])
        elif annotations.get("destructiveHint") is True:
            lines.extend(["", style("Destructive.", Role.ERROR)])
    output = tool.get("outputSchema")
    if isinstance(output, dict):
        types.append(fitted_type(output, schema_defs(output)))
        label = style("Structured output", Role.HEADING) + " (--json .structuredContent)"
        lines.extend(["", f"{label}: {style(types[-1], Role.TYPE)}"])
    if any("…" in text for text in types):
        lines.extend(["", style(ABBREVIATION_NOTE, Role.QUIET)])
    return "\n".join(lines)


def save_blob(data: JsonValue, mime_type: JsonValue) -> str:
    try:
        content = base64.b64decode(str(data), validate=True)
    except (binascii.Error, ValueError):
        return "undecodable data"
    suffix = mimetypes.guess_extension(str(mime_type)) if isinstance(mime_type, str) else None
    fd, path = tempfile.mkstemp(prefix="hax-mcp-", suffix=suffix or ".bin")
    with os.fdopen(fd, "wb") as file:
        file.write(content)
    return f"saved to {path}"


def readable_text(value: JsonValue) -> str:
    text = sanitize_text(value)
    if text.lstrip()[:1] in ("{", "["):
        with contextlib.suppress(ValueError):
            return dump_json(json.loads(text))
    return text


def format_result(result: JsonObject, style: Style = PLAIN) -> str:
    parts = []
    content = result.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(readable_text(block.get("text")))
        elif kind in ("image", "audio"):
            note = f"[{kind} {save_blob(block.get('data'), block.get('mimeType'))}]"
            parts.append(style(note, Role.QUIET))
        elif kind == "resource_link":
            name = one_line(block.get("name"))
            note = f"[resource {one_line(block.get('uri'))}{' ' + name if name else ''}]"
            parts.append(style(note, Role.QUIET))
        elif kind == "resource" and isinstance(block.get("resource"), dict):
            resource = cast(JsonObject, block["resource"])
            if "text" in resource:
                parts.append(readable_text(resource["text"]))
            else:
                saved = save_blob(resource.get("blob"), resource.get("mimeType"))
                note = f"[resource {one_line(resource.get('uri'))} {saved}]"
                parts.append(style(note, Role.QUIET))
        else:
            parts.append(style(f"[unsupported {one_line(kind)} content]", Role.QUIET))
    if not parts and "structuredContent" in result:
        parts.append(dump_json(result["structuredContent"]))
    return "\n\n".join(parts)
