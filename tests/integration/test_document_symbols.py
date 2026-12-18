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
"""Exercise the native document outline over stdio."""

from lsprotocol import types
from pytest_lsp import LanguageClient

from .lsp_helpers import (
    change_document,
    clear_diagnostics,
    open_document,
    wait_for_diagnostics,
)

SCHEMA = """\
package Types
enum Color { Red Blue }
tuple Pair { left Integer right Integer }
type Item { value Integer }
checks Item { value >= 0, "non-negative" }
checks Item { value < 100, "below limit" }
"""

RECORDS = """\
package Types
section "Outer" {
    section "Inner" {
        Item example { value = 3 }
    }
    section "Empty" {}
}
"""


async def _symbols(client: LanguageClient, uri: str):
    return await client.text_document_document_symbol_async(
        types.DocumentSymbolParams(
            text_document=types.TextDocumentIdentifier(uri=uri)
        )
    )


async def _assert_record_outline(client: LanguageClient, uri: str, shift: int):
    (outer,) = await _symbols(client, uri)
    assert outer.name == "Outer"
    assert outer.range == types.Range(
        types.Position(1 + shift, 0), types.Position(6 + shift, 1)
    )
    inner, empty = outer.children
    assert (inner.name, empty.name, empty.children or []) == (
        "Inner",
        "Empty",
        [],
    )
    (record,) = inner.children
    assert (record.name, record.detail) == ("example", "Item")
    assert record.range == types.Range(
        types.Position(3 + shift, 8), types.Position(3 + shift, 34)
    )
    assert record.selection_range == types.Range(
        types.Position(3 + shift, 13), types.Position(3 + shift, 20)
    )


async def test_outline_is_document_local_and_follows_unsaved_edits(
    client, types_uri, sample_uri
):
    """Expose only the requested document and recover after a parse error."""
    assert client.initialize_result.capabilities.document_symbol_provider
    open_document(client, types_uri, SCHEMA, language_id="rsl")
    open_document(client, sample_uri, RECORDS)
    schema_diagnostics = await wait_for_diagnostics(client, types_uri)
    assert not any(
        diagnostic.severity == types.DiagnosticSeverity.Error
        for diagnostic in schema_diagnostics
    )
    assert not any(
        diagnostic.severity == types.DiagnosticSeverity.Error
        for diagnostic in await wait_for_diagnostics(client, sample_uri)
    )

    schema = await _symbols(client, types_uri)
    assert [symbol.name for symbol in schema] == [
        "Color",
        "Pair",
        "Item",
        "checks Item",
        "checks Item",
    ]
    assert [symbol.selection_range.start.line for symbol in schema] == [
        1,
        2,
        3,
        4,
        5,
    ]
    await _assert_record_outline(client, sample_uri, shift=0)

    broken = RECORDS.replace(
        'section "Outer"', 'Item unfinished {\nsection "Outer"'
    )
    clear_diagnostics(client, sample_uri)
    change_document(client, sample_uri, broken)
    assert any(
        diagnostic.severity == types.DiagnosticSeverity.Error
        for diagnostic in await wait_for_diagnostics(client, sample_uri)
    )
    await _assert_record_outline(client, sample_uri, shift=1)
