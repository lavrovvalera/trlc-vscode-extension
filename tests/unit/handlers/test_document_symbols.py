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
"""Test document symbol requests with live buffers."""

# pylint: disable=missing-function-docstring

from unittest.mock import Mock

from lsprotocol import types
from pygls.workspace.position_codec import PositionCodec

from server.handlers import document_symbols


def _symbols(fake_ls, filename, source):
    document_symbols.register(fake_ls)
    fake_ls.workspace.get_text_document.side_effect = lambda _uri: Mock(
        source=source, position_codec=PositionCodec()
    )
    return fake_ls.get_handler(types.TEXT_DOCUMENT_DOCUMENT_SYMBOL)(
        fake_ls,
        types.DocumentSymbolParams(
            text_document=types.TextDocumentIdentifier(f"file:///{filename}")
        ),
    )


def _range(line, col, end_line, end_col):
    return types.Range(
        types.Position(line, col), types.Position(end_line, end_col)
    )


def test_trlc_outline_has_nested_and_empty_sections(fake_ls):
    source = (
        'package Demo\r\nsection "Outer \U0001f642" {\r\n'
        '    section "Empty" {} /* ignored } */\r\n'
        '    section "Inner" { /* \U0001f642 */ Library.Sub.Item Sample {\r\n'
        '        text = """fake } section"""\r\n'
        "    } }\r\n}\r\n"
    )
    (outer,) = _symbols(fake_ls, "outline.trlc", source)
    assert outer.name == "Outer \U0001f642"
    assert outer.kind == types.SymbolKind.Namespace
    assert outer.range == _range(1, 0, 6, 1)
    assert outer.selection_range == _range(1, 8, 1, 18)
    empty, inner = outer.children
    assert empty.name == "Empty"
    assert empty.range == _range(2, 4, 2, 22)
    assert empty.children == []
    assert inner.name == "Inner"
    (record,) = inner.children
    assert record.name == "Sample"
    assert record.kind == types.SymbolKind.Object
    assert record.detail == "Library.Sub.Item"
    assert record.range == _range(3, 31, 5, 5)
    assert record.selection_range == _range(3, 48, 3, 54)


def test_rsl_outline_preserves_repeated_checks_and_declaration_ranges(fake_ls):
    source = (
        "package Demo\n"
        'enum Color "Available colors" { Red }\n'
        "tuple Pair { left Integer right Integer }\n"
        "abstract type Base {}\n"
        'final type Item "description" extends Demo.Types.Base {\n}\n'
        'checks Item { true, "first" }\n'
        'checks Item { false, "second" }\n'
    )
    enum, pair, base, item, first, second = _symbols(
        fake_ls, "schema.rsl", source
    )
    assert [
        (s.name, s.kind) for s in (enum, pair, base, item, first, second)
    ] == [
        ("Color", types.SymbolKind.Enum),
        ("Pair", types.SymbolKind.Struct),
        ("Base", types.SymbolKind.Class),
        ("Item", types.SymbolKind.Class),
        ("checks Item", types.SymbolKind.Function),
        ("checks Item", types.SymbolKind.Function),
    ]
    assert item.range == _range(4, 0, 5, 1)
    assert item.selection_range == _range(4, 11, 4, 15)
    assert first.range == _range(6, 0, 6, 29)
    assert first.selection_range == _range(6, 7, 6, 11)
    assert second.range == _range(7, 0, 7, 31)
    assert second.selection_range == _range(7, 7, 7, 11)


def test_outline_recovers_intact_declarations_around_unclosed_blocks(fake_ls):
    source = (
        'package Demo\nsection "Incomplete" {\n'
        "    Item Before {}\n"
        "    Item Broken { labels = [\n"
        "    Item After {}\n"
        '    section "Closed" { Item Nested {} }\n'
        "    Item Unfinished {\n"
    )
    before, after, closed = _symbols(fake_ls, "broken.trlc", source)
    assert [before.name, after.name, closed.name] == [
        "Before",
        "After",
        "Closed",
    ]
    assert before.range == _range(2, 4, 2, 18)
    assert after.range == _range(4, 4, 4, 17)
    assert [child.name for child in closed.children] == ["Nested"]


def test_outline_skips_non_trlc_documents(fake_ls):
    assert not _symbols(fake_ls, "example.txt", 'section "Example" {}')
