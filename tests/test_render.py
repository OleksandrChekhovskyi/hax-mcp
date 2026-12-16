from __future__ import annotations

import base64
import pathlib
import unittest

from support import TOOLS

from hax_mcp import JsonObject, JsonValue, render
from hax_mcp.text import SGR, Style


class SchemaTests(unittest.TestCase):
    def test_schema_types_are_compact(self) -> None:
        defs: JsonObject = {"Label": {"type": "object", "properties": {"id": {"type": "string"}}}}
        cases: list[tuple[JsonValue, str]] = [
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
            ({"$ref": "https://example.com/schema"}, "…"),
            (
                {"type": "object", "properties": {"n": {"type": "number"}}, "required": ["n"]},
                "{n: number}",
            ),
            ({"type": ["string", "integer"]}, "string | integer"),
            ({"type": ["string", "array"], "items": {"type": "string"}}, "string | string[]"),
            (
                {"type": ["object", "null"], "properties": {"id": {"type": "string"}}},
                "{id?: string} | null",
            ),
            (
                {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}},
                "integer[][]",
            ),
            ({}, "any"),
            (True, "any"),
            (False, "never"),
            ({"type": "array", "prefixItems": [{"type": "integer"}], "items": False}, "[…]"),
        ]
        for schema, expected in cases:
            self.assertEqual(render.schema_type(schema, defs), expected)

    def test_typeless_choice_shows_fields_only_for_object_values(self) -> None:
        ref: JsonObject = {
            "properties": {"name": {"type": "string"}, "id": {"type": "integer"}},
            "anyOf": [{"required": ["name"]}, {"required": ["id"]}],
        }
        self.assertEqual(
            render.schema_type(ref, {}),
            "if object: {name?: string, id?: integer} (additional constraints: see --json)",
        )

    def test_sibling_unions_keep_declared_fields_and_defer_constraints(self) -> None:
        ref: JsonObject = {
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
            render.schema_type(ref, {}),
            "{name?: string, id?: integer, scope?: string} (additional constraints: see --json)",
        )
        root = render.format_tool({"name": "lookup", "inputSchema": ref})
        self.assertIn("additional constraints: see --json", root)
        self.assertNotIn("exactly one", root)

    def test_literals_escape_what_output_would_drop_or_split(self) -> None:
        self.assertEqual(
            render.schema_type({"enum": ["a\u2028b", "\x85", "\ud800"]}, {}),
            '"a\\u2028b" | "\\u0085" | "\\ud800"',
        )

    def test_maps_show_their_value_type(self) -> None:
        values: JsonObject = {"anyOf": [{"type": "string"}, {"type": "null"}]}
        schema: JsonObject = {"type": "object", "additionalProperties": values}
        self.assertEqual(render.schema_type(schema, {}), "{[key: string]: string | null}")
        self.assertEqual(render.schema_type(schema, {}, render.BRIEF), "{…}")
        free: JsonObject = {"type": "object", "additionalProperties": {}}
        self.assertEqual(render.schema_type(free, {}), "object")
        patterned: JsonObject = {**schema, "patternProperties": {"^flag_": {"type": "boolean"}}}
        self.assertEqual(render.schema_type(patterned, {}), "{…}")

    def test_deep_objects_collapse(self) -> None:
        deep: JsonObject = {
            "type": "object",
            "properties": {"a": {"type": "object", "properties": {}}},
        }
        nested: JsonObject = {"type": "object", "properties": {"x": deep}}
        self.assertEqual(render.schema_type(nested, {}), "{x?: {a?: object}}")
        deeper: JsonObject = {"type": "object", "properties": {"y": nested}}
        self.assertEqual(render.schema_type(deeper, {}), "{y?: {x?: {…}}}")

    def test_arrays_and_unions_do_not_count_as_nesting(self) -> None:
        tag: JsonObject = {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        }
        tags: JsonObject = {"type": "array", "items": {"oneOf": [{"type": "string"}, tag]}}
        schema: JsonObject = {"type": "object", "properties": {"tags": tags}}
        self.assertEqual(render.schema_type(schema, {}), "{tags?: (string | {name: string})[]}")

    def test_recursive_definitions_stop(self) -> None:
        defs: JsonObject = {
            "Node": {
                "type": "object",
                "properties": {"children": {"type": "array", "items": {"$ref": "#/$defs/Node"}}},
            },
            "Expr": {"anyOf": [{"type": "string"}, {"$ref": "#/$defs/Expr"}]},
        }
        self.assertEqual(render.schema_type({"$ref": "#/$defs/Node"}, defs), "{children?: {…}[]}")
        self.assertEqual(render.schema_type({"$ref": "#/$defs/Expr"}, defs), "string | …")

    def test_unrendered_compositions_are_abbreviated_by_kind(self) -> None:
        part: JsonObject = {"type": "object", "properties": {"a": {"type": "string"}}}
        cases: list[tuple[JsonValue, str]] = [
            ({"allOf": [part, {"anyOf": [{"required": ["a"]}, {"minProperties": 2}]}]}, "{…}"),
            ({"type": "array", "items": {"allOf": [part, {"required": ["a"]}]}}, "{…}[]"),
            ({"allOf": [{"minLength": 1}, {"maxLength": 9}]}, "…"),
        ]
        for schema, expected in cases:
            self.assertEqual(render.schema_type(schema, {}), expected)

    def test_noted_array_items_are_grouped(self) -> None:
        item: JsonObject = {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "oneOf": [{"required": ["a"]}, {"required": ["b"]}],
        }
        self.assertEqual(
            render.schema_type({"type": "array", "items": item}, {}),
            "({a?: string, b?: string} (exactly one of: a, b))[]",
        )

    def test_brief_types_leave_out_fields_values_and_rules(self) -> None:
        item: JsonObject = {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "oneOf": [{"required": ["a"]}, {"required": ["b"]}],
        }
        cases: list[tuple[JsonValue, str]] = [
            ({"enum": ["a", "b", "c"]}, '"a" | "b" | "c"'),
            ({"enum": ["a", "b", "c", "d"]}, '"a" | "b" | "c" | …'),
            ({"type": "array", "items": item}, "{…}[]"),
            ({"type": "string", "anyOf": [{"pattern": "^a"}, {"pattern": "^b"}]}, "string"),
            ({"type": "object"}, "object"),
            ({"type": "object", "allOf": [{"$ref": "#/$defs/Base"}]}, "{…}"),
        ]
        for schema, expected in cases:
            self.assertEqual(render.schema_type(schema, {}, render.BRIEF), expected)

    def test_long_types_lose_detail_to_fit(self) -> None:
        fields: JsonObject = {f"field_with_a_long_name_{i}": {"type": "string"} for i in range(10)}
        inner: JsonObject = {"type": "object", "properties": fields}
        wide: JsonObject = {"type": "object", "properties": {"a": inner, "b": inner}}
        self.assertEqual(render.fitted_type(wide, {}), "{a?: {…}, b?: {…}}")
        values: JsonObject = {"enum": [f"a_rather_long_allowed_value_{i}" for i in range(12)]}
        self.assertEqual(render.fitted_type(values, {}), "…")


class ToolTests(unittest.TestCase):
    def test_tool_list_puts_required_parameters_first(self) -> None:
        self.assertEqual(
            render.format_tools(TOOLS[:2]),
            "echo(text: string, count?: integer) — Echo the arguments back.\nfail()",
        )

    def test_tool_list_abbreviates_structured_parameters(self) -> None:
        ref: JsonObject = {"type": "object", "properties": {"id": {"type": "string"}}}
        tool: JsonObject = {
            "name": "get",
            "inputSchema": {"properties": {"ref": ref}, "required": ["ref"]},
        }
        self.assertEqual(render.format_tools([tool]), "get(ref: {…})")

    def test_tool_list_abbreviates_the_longest_types_to_fit_a_line(self) -> None:
        values: JsonObject = {"enum": [f"a_long_allowed_value_{i}" for i in range(3)]}
        properties: JsonObject = {f"p{i}": values for i in range(8)} | {"q": {"type": "integer"}}
        tool: JsonObject = {
            "name": "t",
            "inputSchema": {"properties": properties, "required": ["q"]},
        }
        line = render.format_tools([tool])
        self.assertLessEqual(len(line.encode()), render.TOOL_LINE_BYTES)
        self.assertTrue(line.startswith("t(q: integer, p0?: …, "))
        self.assertIn('"a_long_allowed_value_0"', line)

    def test_tool_list_leaves_out_types_that_cannot_fit(self) -> None:
        names = [f"parameter_with_a_rather_lengthy_name_{i}" for i in range(8)]
        properties: JsonObject = {name: {"type": "string"} for name in names}
        tool: JsonObject = {
            "name": "t",
            "description": "x" * 120,
            "inputSchema": {"properties": properties},
        }
        untyped = render.signature(tool) + " — " + "x" * 120
        abbreviated_bytes = len(untyped.encode()) + len(names) * len(": …".encode())
        self.assertLessEqual(len(untyped.encode()), render.TOOL_LINE_BYTES)
        self.assertGreater(abbreviated_bytes, render.TOOL_LINE_BYTES)
        self.assertEqual(render.format_tools([tool]), untyped)

    def test_tool_list_keeps_parameter_names_beyond_the_line_budget(self) -> None:
        names = [f"parameter_with_a_very_long_and_descriptive_name_{i}" for i in range(8)]
        properties: JsonObject = {name: {"type": "string"} for name in names}
        tool: JsonObject = {
            "name": "t",
            "description": "x" * 120,
            "inputSchema": {"properties": properties},
        }
        line = render.format_tools([tool])
        self.assertGreater(len(line.encode()), render.TOOL_LINE_BYTES)
        self.assertEqual(line, render.signature(tool) + " — " + "x" * 120)

    def test_tool_list_measures_lone_surrogates(self) -> None:
        tool: JsonObject = {
            "name": "t",
            "inputSchema": {"properties": {"p\ud800": {"type": "string"}}},
        }
        self.assertEqual(render.format_tools([tool]), "t(p\ud800?: string)")

    def test_tool_list_abbreviates_the_type_that_saves_most_bytes(self) -> None:
        ref: JsonObject = {"type": "object", "properties": {"id": {"type": "string"}}}
        properties: JsonObject = {"a": ref, "b": {"const": "😀"}}
        tool: JsonObject = {"name": "t", "inputSchema": {"properties": properties}}
        full = render.signature(tool, None, 1000)
        self.assertEqual(full, 't(a?: {…}, b?: "😀")')
        self.assertEqual(render.signature(tool, None, len(full.encode()) - 1), "t(a?: {…}, b?: …)")

    def test_terminal_tool_list_fits_signature_and_summary_on_their_own_lines(self) -> None:
        names = [f"parameter_{i}" for i in range(6)]
        properties: JsonObject = {name: {"type": "string"} for name in names}
        schema: JsonObject = {"properties": properties}
        tools: list[JsonObject] = [
            {"name": "t", "description": "Does a thing.", "inputSchema": schema},
            {"name": "u", "inputSchema": schema},
        ]
        typed = ", ".join(f"{name}?: string" for name in names)
        untyped = "parameter_0?, parameter_1?, parameter_2?, parameter_3?, parameter_4?, …"
        cases = [
            (200, [f"t({typed})", "  Does a thing.", f"u({typed})"]),
            (80, [f"t({untyped})", "  Does a thing.", f"u({untyped})"]),
            (10, ["t(…)", "  Does a…", "u(…)"]),
        ]
        for columns, expected in cases:
            self.assertEqual(render.format_tools(tools, columns=columns).splitlines(), expected)

    def test_signature_keeps_the_tool_name_as_given(self) -> None:
        self.assertEqual(render.signature({"name": "get  status"}), "get  status()")

    def test_signature_truncates_long_parameter_lists(self) -> None:
        properties: JsonObject = {f"p{i}": {"type": "string"} for i in range(10)}
        tool: JsonObject = {
            "name": "t",
            "inputSchema": {"type": "object", "properties": properties},
        }
        self.assertTrue(render.signature(tool, 3).endswith("(p0?, p1?, p2?, …)"))

    def test_colors_only_add_sequences_to_plain_text(self) -> None:
        tools: list[JsonObject] = [
            *TOOLS,
            {
                "name": "wide",
                "description": "x" * 100,
                "inputSchema": {
                    "type": "object",
                    "properties": {f"p{i}": {"enum": ["v" * 40]} for i in range(8)},
                },
                "outputSchema": {"type": "object", "properties": {"a": {"type": "object"}}},
            },
        ]
        result: JsonObject = {
            "content": [
                {"type": "text", "text": "done"},
                {"type": "resource_link", "uri": "file:///a", "name": "a"},
            ]
        }
        color = Style(color=True)
        renderings = [
            (render.format_tools(tools), render.format_tools(tools, color)),
            (render.format_tools(tools, columns=80), render.format_tools(tools, color, 80)),
            (render.format_result(result), render.format_result(result, color)),
        ]
        renderings += [(render.format_tool(t), render.format_tool(t, color)) for t in tools]
        for plain, colored in renderings:
            self.assertNotEqual(plain, colored)
            self.assertEqual(SGR.sub("", colored), plain)

    def test_summary_takes_first_sentence_within_limit(self) -> None:
        self.assertEqual(render.summary("First.\nSecond."), "First.")
        self.assertEqual(len(render.summary("x" * 500)), render.SUMMARY_CHARS)

    def test_tool_details_show_field_choices_and_types(self) -> None:
        ref: JsonObject = {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "id": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
            },
        }
        for key, rule in [("oneOf", "exactly one"), ("anyOf", "at least one")]:
            with self.subTest(key=key):
                schema: JsonObject = {**ref, key: [{"required": ["name"]}, {"required": ["id"]}]}
                tool: JsonObject = {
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
                schema: JsonObject = {
                    "type": "object",
                    "properties": {"name": {"type": "string"}, "id": {"type": "integer"}},
                    key: [{"required": ["name"]}, {"required": ["id"]}],
                }
                tool: JsonObject = {"name": "lookup", "inputSchema": schema}
                self.assertEqual(render.format_tools([tool]), "lookup(name?: string, id?: integer)")
                self.assertIn(
                    f"  Requires {rule} of: name, id", render.format_tool(tool).splitlines()
                )

    def test_repeated_one_of_branches_do_not_suggest_a_field_choice(self) -> None:
        schema: JsonObject = {
            "type": "object",
            "properties": {"name": {"type": "string"}, "id": {"type": "integer"}},
            "oneOf": [{"required": [name]} for name in ("name", "name", "id")],
        }
        self.assertNotIn("exactly one", render.schema_type(schema, {}))
        tool: JsonObject = {"name": "lookup", "inputSchema": schema}
        self.assertNotIn("exactly one", render.format_tool(tool))

    def test_tool_details_note_abbreviations(self) -> None:
        inner: JsonObject = {"type": "object", "properties": {"z": {"type": "string"}}}
        middle: JsonObject = {"type": "object", "properties": {"x": inner}}
        deep: JsonObject = {"type": "object", "properties": {"y": middle}}
        tool: JsonObject = {
            "name": "t",
            "inputSchema": {"type": "object", "properties": {"deep": deep}},
        }
        self.assertEqual(render.format_tool(tool).splitlines()[-1], render.ABBREVIATION_NOTE)
        self.assertNotIn(render.ABBREVIATION_NOTE, render.format_tool(TOOLS[0]))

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
        blocks: list[JsonValue] = [
            {"type": "text", "text": '{"a": [1]}'},
            {"type": "text", "text": "{x"},
        ]
        self.assertEqual(
            render.format_result({"content": blocks}), '{\n  "a": [\n    1\n  ]\n}\n\n{x'
        )

    def test_structured_content_is_used_without_content(self) -> None:
        self.assertEqual(render.format_result({"structuredContent": {"a": 1}}), '{\n  "a": 1\n}')

    def test_binary_content_is_saved_to_a_file(self) -> None:
        data = base64.b64encode(b"\x89PNG").decode()
        result: JsonObject = {"content": [{"type": "image", "data": data, "mimeType": "image/png"}]}
        text = render.format_result(result)
        path = pathlib.Path(text.removeprefix("[image saved to ").removesuffix("]"))
        self.addCleanup(path.unlink)
        self.assertEqual(path.suffix, ".png")
        self.assertEqual(path.read_bytes(), b"\x89PNG")


if __name__ == "__main__":
    unittest.main()
