# *******************************************************************************
# TRLC VSCode Extension
# Copyright (C) 2026 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
#
# This file is part of the TRLC VSCode Extension.
#
# The TRLC VSCode Extension is free software: you can redistribute it
# and/or modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation, either version 3 of
# the License, or (at your option) any later version.
#
# The TRLC VSCode Extension is distributed in the hope that it will be
# useful, but WITHOUT ANY WARRANTY; without even the implied warranty
# of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with TRLC. If not, see <https://www.gnu.org/licenses/>.
# *******************************************************************************
"""Integration tests for textDocument/hover, definition, typeDefinition, and references."""

# pylint: disable=missing-class-docstring,missing-function-docstring

import urllib.parse

import pytest
from lsprotocol import types

from .conftest import RSL_TEXT, TRLC_TEXT, _make_uri
from .content import DESCRIBED_RSL_TEXT, DESCRIBED_TRLC_TEXT
from .lsp_helpers import (
    change_document,
    clear_diagnostics,
    goto_definition,
    goto_type_definition,
    hover,
    open_document,
    references,
    wait_for_diagnostics,
)


class TestDocumentHighlight:  # pylint: disable=too-few-public-methods
    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    async def test_same_file_occurrences_and_non_symbols(
        self, client, workspace, newline
    ):
        schema = (
            "package Highlights\n"
            "enum Color { Red Blue }\n"
            "type Item { label String color Color refs Item [0 .. *] }\n"
            "type Other { label String }\n"
        ).replace("\n", newline)
        records = (
            "package Highlights\n"
            'Item A { label = "\U0001f642" color = Color.Red refs = [B, B] }\n'
            'Item B { label = "same" color = Color.Blue refs = [A] }\n'
            'Other C { label = "same" }\n'
        ).replace("\n", newline)
        (workspace / "highlight_types.rsl").write_bytes(schema.encode("utf-8"))
        (workspace / "highlight_records.trlc").write_bytes(
            records.encode("utf-8")
        )
        schema_uri = _make_uri(workspace / "highlight_types.rsl")
        records_uri = _make_uri(workspace / "highlight_records.trlc")
        open_document(client, schema_uri, schema, "rsl")
        open_document(client, records_uri, records)
        assert not await wait_for_diagnostics(client, records_uri)
        assert (
            client.initialize_result.capabilities.document_highlight_provider
        )

        async def request(uri, line, col):
            return await client.text_document_document_highlight_async(
                types.DocumentHighlightParams(
                    types.TextDocumentIdentifier(uri),
                    types.Position(line, col),
                )
            )

        for uri, line, col, expected in [
            (records_uri, 1, 5, [(1, 5, 6), (2, 51, 52)]),
            (records_uri, 1, 48, [(1, 48, 49), (1, 51, 52), (2, 5, 6)]),
            (records_uri, 1, 0, [(1, 0, 4), (2, 0, 4)]),
            (records_uri, 1, 9, [(1, 9, 14), (2, 9, 14)]),
            (records_uri, 1, 36, [(1, 36, 39)]),
            (schema_uri, 1, 13, [(1, 13, 16)]),
            (schema_uri, 2, 5, [(2, 5, 9), (2, 42, 46)]),
            (schema_uri, 0, 0, []),
            (schema_uri, 0, 8, []),
            (schema_uri, 2, 18, []),
            (records_uri, 1, 4, []),
            (records_uri, 1, 18, []),
            (records_uri, 1, 35, []),
        ]:
            result = await request(uri, line, col)
            assert result is not None
            assert all(
                item.kind == types.DocumentHighlightKind.Text
                for item in result
            )
            assert [
                (
                    item.range.start.line,
                    item.range.start.character,
                    item.range.end.character,
                )
                for item in result
            ] == expected

        clear_diagnostics(client, records_uri)
        change_document(client, records_uri, "@" + newline + records)
        assert len(await request(records_uri, 1, 5)) == 0
        assert await wait_for_diagnostics(client, records_uri)
        assert len(await request(records_uri, 1, 5)) == 0


# ─── Hover ────────────────────────────────────────────────────────────────────


class TestHover:
    """textDocument/hover integration tests.

    types.rsl token positions (0-based LSP; the file starts with a 19-line
    license header, so these are 19 lines further down than they'd be in a
    header-less fixture):
      line=27 col=5  → 'MyRecord'  (Record_Type)
      line=21 col=5  → 'Color'     (Enumeration_Type)
      line=28 col=6  → 'Integer'   (Builtin_Integer)
    """

    async def test_hover_on_record_type_returns_result(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: hover is requested on the 'MyRecord' type declaration
        result = await hover(client, types_uri, line=27, col=5)
        # Then: a hover result is returned
        assert result is not None

    async def test_hover_on_enum_type_returns_result(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: hover is requested on the 'Color' enum type declaration
        result = await hover(client, types_uri, line=21, col=5)
        # Then: a hover result is returned
        assert result is not None

    async def test_hover_on_builtin_type_returns_null(
        self, client, types_uri, sample_uri
    ):
        """Builtin types (Integer, String…) have no user-defined description."""
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: hover is requested on the builtin 'Integer' type
        result = await hover(client, types_uri, line=28, col=6)
        # Then: no hover result is returned
        assert result is None

    async def test_hover_on_keyword_returns_null(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: hover is requested on a language keyword
        result = await hover(client, types_uri, line=27, col=0)
        # Then: no hover result is returned
        assert result is None

    async def test_hover_on_unparsed_file_returns_null(self, client):
        # Given: a uri that was never opened/parsed by the server
        fake = urllib.parse.urlunparse(
            ("file", "", "/nonexistent/x.rsl", "", "", "")
        )
        # When: hover is requested against that uri
        result = await hover(client, fake, line=0, col=0)
        # Then: no hover result is returned, not an error
        assert result is None

    async def test_hover_shows_local_and_inherited_field_schema(
        self, client, types_uri, sample_uri
    ):
        schema = """\
package Types
type Base { title "Label for display." optional String }
type Item extends Base { count "Number of entries." Integer }
"""
        records = """\
package Types
Item example {
    title = "Sample"
    count = 2
}
"""
        open_document(client, types_uri, schema, language_id="rsl")
        open_document(client, sample_uri, records)
        assert not any(
            item.severity == types.DiagnosticSeverity.Error
            for item in await wait_for_diagnostics(client, sample_uri)
        )

        for line, contents in (
            (2, "Type: String\nOptional: yes\n\nLabel for display."),
            (3, "Type: Integer\nOptional: no\n\nNumber of entries."),
        ):
            result = await hover(client, sample_uri, line=line, col=5)
            assert result.contents == types.MarkupContent(
                kind=types.MarkupKind.PlainText, value=contents
            )
            assert result.range == types.Range(
                types.Position(line, 4), types.Position(line, 9)
            )

        clear_diagnostics(client, sample_uri)
        change_document(
            client, sample_uri, records.replace("title =", "other =")
        )
        assert any(
            item.severity == types.DiagnosticSeverity.Error
            for item in await wait_for_diagnostics(client, sample_uri)
        )
        assert await hover(client, sample_uri, line=2, col=5) is None


# ─── Go to Type Definition ────────────────────────────────────────────────────


class TestGotoTypeDefinition:
    """textDocument/typeDefinition integration tests ("Go to Type Definition").

    For a Record_Type reference this lands on the type declaration in .rsl.
    For a Record_Object reference it resolves one step further than
    textDocument/definition — to the Record_Type that declares the object's
    schema.

    sample.trlc token positions (0-based LSP):
      line=2 col=0  → 'MyRecord'  (Record_Type reference)
    """

    async def test_goto_type_definition_lands_in_rsl_file(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file referencing its type
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: go-to-type-definition is requested on the type reference
        loc = await goto_type_definition(client, sample_uri, line=2, col=0)
        # Then: the location resolves into the .rsl schema file
        assert loc is not None
        assert "types.rsl" in loc.uri

    async def test_goto_type_definition_points_to_correct_line(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file referencing its type
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: go-to-type-definition is requested on the type reference
        loc = await goto_type_definition(client, sample_uri, line=2, col=0)
        # Then: it points at the type's declaration line
        assert loc.range.start.line == 27

    async def test_goto_type_definition_on_keyword_returns_null(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: go-to-type-definition is requested on a language keyword
        loc = await goto_type_definition(client, sample_uri, line=0, col=0)
        # Then: no location is returned
        assert loc is None


# ─── Go to Definition (F12 / Ctrl+click) ─────────────────────────────────────


class TestGotoDefinitionHandler:
    """textDocument/definition integration tests (VS Code F12 / Ctrl+click).

    Distinct from textDocument/typeDefinition: for a Record_Type reference
    both return the same location, but for a Record_Object reference
    textDocument/definition returns the *instance* declaration (in .trlc)
    while textDocument/typeDefinition returns the *type* (in .rsl).

    sample.trlc token positions (0-based LSP):
      line=2 col=0  → 'MyRecord'  (Record_Type reference — definition == typeDefinition)
    """

    async def test_goto_definition_on_type_ref_lands_in_rsl(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file referencing its type
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: go-to-definition (F12) is requested on the Record_Type reference
        loc = await goto_definition(client, sample_uri, line=2, col=0)
        # Then: the location resolves into the .rsl schema file
        # (for a Record_Type reference definition == typeDefinition)
        assert loc is not None
        assert "types.rsl" in loc.uri

    async def test_goto_definition_on_keyword_returns_null(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: go-to-definition (F12) is requested on a language keyword
        loc = await goto_definition(client, sample_uri, line=0, col=0)
        # Then: no location is returned
        assert loc is None


# ─── Find References ──────────────────────────────────────────────────────────


class TestFindReferences:
    """textDocument/references integration tests."""

    async def test_find_references_returns_definition_and_usage(
        self, client, types_uri, sample_uri
    ):
        """'MyRecord' appears in both types.rsl (def) and sample.trlc (use)."""
        # Given: a schema file and an instance file referencing its type
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: find-references is requested on the type declaration
        locs = await references(client, types_uri, line=27, col=5)
        # Then: at least the declaration itself is returned
        assert locs is not None and len(locs) >= 1
        uris = [loc.uri for loc in locs]
        assert any("types.rsl" in u for u in uris)

    async def test_find_references_on_keyword_returns_empty(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: find-references is requested on a language keyword
        locs = await references(client, types_uri, line=27, col=0)
        # Then: no references are returned
        assert locs == [] or locs is None


# ─── Hover on Record_Object instances ─────────────────────────────────────────


class TestHoverOnInstance:
    """Record previews over the real LSP transport."""

    async def test_hover_on_record_object_with_description_returns_result(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema defining a type with a 'description' field,
        # and an instance file with that field filled in
        open_document(client, types_uri, DESCRIBED_RSL_TEXT)
        open_document(client, sample_uri, DESCRIBED_TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: hover is requested on the instance name
        result = await hover(client, sample_uri, line=2, col=5)
        assert result.contents == types.MarkupContent(
            kind=types.MarkupKind.Markdown,
            value="**Types.doc\\_item**\n\nType: `Types.Item`\n\n"
            "### Description\n\nExplains what this item does",
        )

    async def test_hover_on_record_object_without_description_omits_fields(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema whose type has no 'description' field (MyRecord),
        # and a valid instance of that type
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: hover is requested on the instance name 'example' (line=2 col=9)
        result = await hover(client, sample_uri, line=2, col=9)
        assert result.contents == types.MarkupContent(
            kind=types.MarkupKind.Markdown,
            value="**Types.example**\n\nType: `Types.MyRecord`",
        )
