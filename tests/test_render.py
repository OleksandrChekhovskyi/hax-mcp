from __future__ import annotations

import base64
import pathlib
import unittest

from support import TOOLS, Json
from hax_mcp import render


class SchemaTests(unittest.TestCase):
    def test_schema_types_are_compact(self) -> None:
        defs: Json = {"Label": {"type": "object", "properties": {"id": {"type": "string"}}}}
        cases: list[tuple[Json, str]] = [
            ({"enum": ["a", "b"]}, '"a" | "b"'),
            ({"type": "array", "items": {"enum": [1, 2]}}, "(1 | 2)[]"),
            ({"anyOf": [{"type": "string"}, {"type": "null"}]}, "string | null"),
            (
                {
                    "type": "object",
                    "oneOf": [
                        {"properties": {"a": {"type": "string"}}, "required": ["a"]},
                        {"properties": {"b": {"type": "integer"}}, "required": ["b"]},
                    ],
                },
                "{a: string} | {b: integer}",
            ),
            ({"$ref": "#/$defs/Label"}, "{id?: string}"),
            ({"$ref": "https://example.com/schema"}, "schema"),
            (
                {"type": "object", "properties": {"n": {"type": "number"}}, "required": ["n"]},
                "{n: number}",
            ),
            ({"type": ["string", "integer"]}, "string | integer"),
            ({}, "any"),
            (True, "any"),
            (False, "never"),
            ({"type": "array", "prefixItems": [{"type": "integer"}], "items": False}, "array"),
        ]
        for schema, expected in cases:
            self.assertEqual(render.schema_type(schema, defs, 1), expected)

    def test_typeless_choice_shows_fields_only_for_object_values(self) -> None:
        ref = {
            "properties": {"name": {"type": "string"}, "id": {"type": "integer"}},
            "anyOf": [{"required": ["name"]}, {"required": ["id"]}],
        }
        self.assertEqual(
            render.schema_type(ref, {}, 1),
            "if object: {name?: string, id?: integer} (additional constraints: see --json)",
        )

    def test_sibling_unions_keep_declared_fields_and_defer_constraints(self) -> None:
        ref = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "id": {"type": "integer"},
                "scope": {"type": "string"},
            },
            "anyOf": [{"required": ["name", "scope"]}, {"required": ["id", "scope"]}],
            "oneOf": [{"required": ["name"]}, {"required": ["id"]}],
        }
        self.assertEqual(
            render.schema_type(ref, {}, 1),
            "{name?: string, id?: integer, scope?: string} (additional constraints: see --json)",
        )
        root = render.format_tool({"name": "lookup", "inputSchema": ref})
        self.assertIn("additional constraints: see --json", root)
        self.assertNotIn("exactly one", root)

    def test_deep_objects_collapse(self) -> None:
        deep = {"type": "object", "properties": {"a": {"type": "object", "properties": {}}}}
        nested = {"type": "object", "properties": {"x": deep}}
        self.assertEqual(render.schema_type(nested, {}, 1), "{x?: {a?: object}}")


class ToolTests(unittest.TestCase):
    def test_tool_list_puts_required_parameters_first(self) -> None:
        self.assertEqual(
            render.format_tools(TOOLS[:2]),
            "echo(text, count?) — Echo the arguments back.\nfail()",
        )

    def test_signature_truncates_long_parameter_lists(self) -> None:
        properties = {f"p{i}": {"type": "string"} for i in range(10)}
        tool = {"name": "t", "inputSchema": {"type": "object", "properties": properties}}
        self.assertTrue(render.signature(tool, 3).endswith("(p0?, p1?, p2?, …)"))

    def test_summary_takes_first_sentence_within_limit(self) -> None:
        self.assertEqual(render.summary("First.\nSecond."), "First.")
        self.assertEqual(len(render.summary("x" * 500)), render.SUMMARY_CHARS)

    def test_tool_details_show_field_choices_and_types(self) -> None:
        ref = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "id": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
            },
        }
        for key, rule in [("oneOf", "exactly one"), ("anyOf", "at least one")]:
            with self.subTest(key=key):
                schema = {**ref, key: [{"required": ["name"]}, {"required": ["id"]}]}
                tool = {
                    "name": "lookup",
                    "inputSchema": {"properties": {"ref": schema}, "required": ["ref"]},
                }
                self.assertIn(
                    f"  ref: {{name?: string, id?: integer | string}} ({rule} of: name, id)",
                    render.format_tool(tool).splitlines(),
                )

    def test_tool_details_show_choices_between_top_level_parameters(self) -> None:
        for key, rule in [("oneOf", "exactly one"), ("anyOf", "at least one")]:
            with self.subTest(key=key):
                schema = {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "id": {"type": "integer"}},
                    key: [{"required": ["name"]}, {"required": ["id"]}],
                }
                tool = {"name": "lookup", "inputSchema": schema}
                self.assertEqual(render.format_tools([tool]), "lookup(name?, id?)")
                self.assertIn(f"  Requires {rule} of: name, id", render.format_tool(tool).splitlines())

    def test_repeated_one_of_branches_do_not_suggest_a_field_choice(self) -> None:
        schema = {
            "type": "object",
            "properties": {"name": {"type": "string"}, "id": {"type": "integer"}},
            "oneOf": [{"required": [name]} for name in ("name", "name", "id")],
        }
        self.assertNotIn("exactly one", render.schema_type(schema, {}))
        tool = {"name": "lookup", "inputSchema": schema}
        self.assertNotIn("exactly one", render.format_tool(tool))

    def test_tool_details_include_defaults_and_hints(self) -> None:
        self.assertEqual(
            render.format_tool(TOOLS[0]).splitlines(),
            [
                "echo(text, count?)",
                "",
                "Echo the arguments back. Useful for tests.",
                "",
                "Parameters:",
                "  count?: integer = 1",
                "  text: string — Text to echo",
                "",
                "Read-only.",
            ],
        )


class ResultTests(unittest.TestCase):
    def test_json_text_is_pretty_printed(self) -> None:
        blocks: Json = [{"type": "text", "text": '{"a": [1]}'}, {"type": "text", "text": "{x"}]
        self.assertEqual(
            render.format_result({"content": blocks}), '{\n  "a": [\n    1\n  ]\n}\n\n{x'
        )

    def test_structured_content_is_used_without_content(self) -> None:
        self.assertEqual(render.format_result({"structuredContent": {"a": 1}}), '{\n  "a": 1\n}')

    def test_binary_content_is_saved_to_a_file(self) -> None:
        data = base64.b64encode(b"\x89PNG").decode()
        result: Json = {"content": [{"type": "image", "data": data, "mimeType": "image/png"}]}
        text = render.format_result(result)
        path = pathlib.Path(text.removeprefix("[image saved to ").removesuffix("]"))
        self.addCleanup(path.unlink)
        self.assertEqual(path.suffix, ".png")
        self.assertEqual(path.read_bytes(), b"\x89PNG")


if __name__ == "__main__":
    unittest.main()
