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
"""Integration tests for textDocument/semanticTokens/full."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

import asyncio

from server.token_utils import SEMANTIC_TOKEN_TYPES

from .conftest import RSL_TEXT, TRLC_TEXT
from .lsp_helpers import (
    change_document,
    open_document,
    semantic_tokens,
    wait_for_diagnostics,
)


def _typed_tokens(data, text):
    """Decode token *data* into {(line, col): (token text, type name)}."""
    lines = text.splitlines()
    result = {}
    line = col = 0
    for i in range(0, len(data), 5):
        delta_line, delta_col, length, token_type = data[i : i + 4]
        line += delta_line
        col = col + delta_col if delta_line == 0 else delta_col
        result[(line, col)] = (
            lines[line][col : col + length],
            SEMANTIC_TOKEN_TYPES[token_type],
        )
    return result


def _string_tokens(data):
    """Return ``(line, col, length, modifier bits)`` of string tokens."""
    result = []
    line = col = 0
    for i in range(0, len(data), 5):
        delta_line, delta_col, length, token_type, bits = data[i : i + 5]
        line += delta_line
        col = col + delta_col if delta_line == 0 else delta_col
        if SEMANTIC_TOKEN_TYPES[token_type] == "string":
            result.append((line, col, length, bits))
    return result


class TestSemanticTokens:
    async def test_returns_data_for_rsl_file(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: semantic tokens are requested for the schema file
        data = await semantic_tokens(client, types_uri)
        # Then: a non-empty, well-formed (5-tuples) token data array is returned
        assert isinstance(data, list)
        assert len(data) > 0
        assert len(data) % 5 == 0

    async def test_returns_data_for_trlc_file(
        self, client, types_uri, sample_uri
    ):
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: semantic tokens are requested for the instance file
        data = await semantic_tokens(client, sample_uri)
        # Then: a well-formed (5-tuples) token data array is returned
        assert isinstance(data, list)
        assert len(data) % 5 == 0

    async def test_token_type_indices_are_in_range(
        self, client, types_uri, sample_uri
    ):
        """Every token type index in the encoded data must be a valid index."""
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: semantic tokens are requested for the schema file
        data = await semantic_tokens(client, types_uri)
        n = len(SEMANTIC_TOKEN_TYPES)
        # Then: every encoded token-type index falls within the legend's range
        for token_type in data[3::5]:
            assert 0 <= token_type < n, (
                f"Token type {token_type} is out of range [0, {n})"
            )

    async def test_first_token_is_keyword(self, client, types_uri, sample_uri):
        """First token in types.rsl is 'package' which should be a keyword."""
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: semantic tokens are requested for the schema file
        data = await semantic_tokens(client, types_uri)
        assert len(data) >= 5
        keyword_idx = SEMANTIC_TOKEN_TYPES.index("keyword")
        first_type = data[3]
        # Then: the first token ('package') is classified as a keyword
        assert first_type == keyword_idx, (
            f"First token should be keyword ({keyword_idx}), got {first_type}"
        )

    async def test_rsl_tokens_are_more_than_trlc_tokens(
        self, client, types_uri, sample_uri
    ):
        """types.rsl defines more tokens than the short sample.trlc."""
        # Given: a schema file and an instance file, both open and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # When: semantic tokens are requested for both files
        rsl_data = await semantic_tokens(client, types_uri)
        trlc_data = await semantic_tokens(client, sample_uri)
        # Then: the larger schema file yields more tokens than the short instance file
        assert len(rsl_data) > len(trlc_data)

    async def test_legend_and_prose_modifier_over_stdio(
        self, client, types_uri, sample_uri
    ):
        # Given: a parsed record whose description spans two lines
        schema = (
            "package Mods\ntype Req {\n    description optional String\n}\n"
        )
        record = (
            "package Mods\n"
            "Req first {\n"
            "    description = '''Line one\n"
            "    line two'''\n"
            "}\n"
        )
        open_document(client, types_uri, schema)
        open_document(client, sample_uri, record)
        await wait_for_diagnostics(client, sample_uri)

        # When: the legend and the record's tokens are inspected
        legend = (
            client.initialize_result.capabilities.semantic_tokens_provider
        ).legend
        data = await semantic_tokens(client, sample_uri)

        # Then: the legend advertises the modifiers, and the description is
        # one prose token per line
        assert list(legend.token_modifiers) == [
            "declaration",
            "abstract",
            "optional",
            "frozen",
            "prose",
        ]
        prose = 1 << legend.token_modifiers.index("prose")
        assert _string_tokens(data) == [(2, 18, 11, prose), (3, 0, 15, prose)]


class TestSemanticTokensWhileEditing:
    async def test_fields_keep_their_type_before_the_next_parse(
        self, client, types_uri, sample_uri
    ):
        # Given: a parsed instance file and its AST-classified tokens
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)
        parsed = _typed_tokens(
            await semantic_tokens(client, sample_uri), TRLC_TEXT
        )

        # When: tokens are requested right after an edit, inside the parse
        # debounce, so they come from the lex-only fallback
        edited_text = TRLC_TEXT + "\nMyRecord draft {\n    x =\n"
        change_document(client, sample_uri, edited_text)
        edited = _typed_tokens(
            await semantic_tokens(client, sample_uri), edited_text
        )

        # Then: no unchanged token changes its type (dotted values such as
        # Color.Red may stay uncolored until the next parse),
        for position, token in edited.items():
            if position in parsed:
                assert token == parsed[position], position
        # and the field names in both records are still properties
        field_types = {
            token for token in edited.values() if token[0] in ("x", "y", "c")
        }
        assert field_types == {
            ("x", "property"),
            ("y", "property"),
            ("c", "property"),
        }

    async def test_new_parse_results_request_a_token_refresh(
        self, client, types_uri, sample_uri
    ):
        # Given: a client that advertises and answers semantic token refresh
        # (see the client fixture)
        # When: documents are opened and parsed
        open_document(client, types_uri, RSL_TEXT)
        open_document(client, sample_uri, TRLC_TEXT)
        await wait_for_diagnostics(client, sample_uri)

        # Then: the server asks the client to re-request semantic tokens
        async def _refreshed():
            while not client.semantic_tokens_refreshes:
                await asyncio.sleep(0.05)

        await asyncio.wait_for(_refreshed(), timeout=15.0)
