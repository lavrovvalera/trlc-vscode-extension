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
"""Unit tests for whitespace-preserving TRLC formatting."""

# pylint: disable=missing-function-docstring

from unittest.mock import Mock

import pytest
import trlc.errors
import trlc.lexer
from lsprotocol import types
from pygls.workspace.position_codec import PositionCodec
from trlc.trlc import Source_Manager

from server.handlers.formatting import format_source, register


def _signature(source):
    lexer = trlc.lexer.TRLC_Lexer(
        trlc.errors.Message_Handler(), "sample.trlc", source
    )
    result = []
    while (token := lexer.token()) is not None:
        result.append((token.kind, token.value, token.location.text()))
    return result


def test_formats_record_fields_and_operators_idempotently(tmp_path):
    source = (
        'package Samples\nItem sample{name="alpha" count=- 1 '
        'labels=["a","b"]}\n'
    )
    expected = (
        "package Samples\nItem sample {\n"
        '    name = "alpha"\n'
        "    count = -1\n"
        '    labels = ["a", "b"]\n'
        "}\n"
    )
    schema = tmp_path / "types.rsl"
    schema.write_text(
        "package Samples\ntype Item { name String count Integer labels String [1 .. 3] }\n",
        encoding="utf-8",
    )
    records = tmp_path / "sample.trlc"
    records.touch()

    formatted = format_source(source, "sample.trlc")

    assert formatted == expected
    assert format_source(formatted, "sample.trlc") == formatted
    assert _signature(source) == _signature(formatted)
    snapshots = []
    for text in (source, formatted):
        manager = Source_Manager(
            trlc.errors.Message_Handler(), verify_mode=False
        )
        assert manager.register_file(str(schema))
        assert manager.register_file(str(records), text)
        symbols = manager.process()
        assert symbols is not None
        snapshots.append(
            [
                (obj.name, obj.n_typ.name, obj.to_python_dict())
                for obj in symbols.iter_record_objects()
            ]
        )
    assert (
        snapshots[0]
        == snapshots[1]
        == [
            (
                "sample",
                "Item",
                {"name": "alpha", "count": -1, "labels": ["a", "b"]},
            )
        ]
    )


def test_preserves_comment_and_triple_quoted_string_text():
    source = (
        'package Samples\nItem sample{value="""first line\n'
        '  second line"""// keep this\n'
        "/* block\n comment */ next=2}\n"
    )

    formatted = format_source(source, "sample.trlc")

    assert formatted != source
    assert '"""first line\n  second line"""' in formatted
    assert "// keep this" in formatted
    assert "/* block\n comment */" in formatted
    assert _signature(source) == _signature(formatted)


def test_uses_document_indentation_options():
    source = "package Samples\nItem sample{x=1}\n"

    formatted = format_source(
        source, "sample.trlc", tab_size=2, insert_spaces=False
    )

    assert formatted == "package Samples\nItem sample {\n\tx = 1\n}\n"


@pytest.mark.parametrize(
    "separator",
    ["@", ":", ";"],
)
def test_formats_symbol_tuple_separators_without_spaces(separator):
    source = f"package Samples\nItem sample{{value=1 {separator} -2}}\n"
    expected = (
        f"package Samples\nItem sample {{\n    value = 1{separator}-2\n}}\n"
    )

    formatted = format_source(source, "sample.trlc")

    assert formatted == expected
    assert _signature(source) == _signature(formatted)


def test_formats_reference_tuple_array_without_spaces_around_at():
    source = (
        'package Samples\nsection "Group" {\n\n'
        "    Item sample {\n"
        "        links = [Catalog.First @ 24,Catalog.Second @ 25]\n"
        "    }\n\n}\n"
    )
    expected = (
        'package Samples\nsection "Group" {\n'
        "    Item sample {\n"
        "        links = [Catalog.First@24, Catalog.Second@25]\n"
        "    }\n}\n"
    )

    formatted = format_source(source, "sample.trlc")

    assert formatted == expected
    assert format_source(formatted, "sample.trlc") == formatted
    assert _signature(source) == _signature(formatted)


def test_keeps_spaces_around_identifier_tuple_separator():
    source = "package Samples\nItem sample{value=1 units 2}\n"

    formatted = format_source(source, "sample.trlc")

    assert "value = 1 units 2" in formatted


def test_strips_trailing_spaces_after_last_token():
    source = "package Samples\nItem sample {\n    x = 1\n}  \t\n\n"

    assert (
        format_source(source, "sample.trlc")
        == "package Samples\nItem sample {\n    x = 1\n}\n"
    )


@pytest.mark.parametrize(
    ("eol", "ending"),
    [
        ("\n", ""),
        ("\n", "\n"),
        ("\n", "\n\n\n"),
        ("\n", " \t\n\n"),
        ("\r\n", ""),
        ("\r\n", "\r\n"),
        ("\r\n", "\r\n\r\n\r\n"),
        ("\r\n", " \t\r\n\r\n"),
        ("\r", ""),
        ("\r", "\r"),
        ("\r", "\r\r\r"),
        ("\r", " \t\r\r"),
    ],
)
def test_ends_nonempty_document_with_one_line_ending(eol, ending):
    source = f"package Samples{eol}Item sample{{x=1}}  \t{ending}"
    expected = (
        eol.join(["package Samples", "Item sample {", "    x = 1", "}"]) + eol
    )

    formatted = format_source(source, "sample.trlc")

    assert formatted == expected
    assert formatted.endswith(eol)
    assert not formatted.endswith(eol * 2)


def test_normalizes_whitespace_only_document_but_leaves_empty_document_empty():
    assert format_source("", "sample.trlc") == ""
    assert format_source(" \t\r\n\r\n", "sample.trlc") == "\r\n"


def test_preserves_header_and_multiline_array_layout_with_crlf():
    source = (
        "/* header */\r\npackage Samples\r\nimport Types\r\n\r\n"
        'section "Group" {\r\nTypes.Item example {labels=[\r\n'
        '"a",\r\n"b"\r\n] count /* units */ =2\r\n}\r\n}'
    )
    expected = (
        "/* header */\r\npackage Samples\r\nimport Types\r\n\r\n"
        'section "Group" {\r\n  Types.Item example {\r\n    labels = [\r\n'
        '      "a",\r\n      "b"\r\n    ]\r\n'
        "    count /* units */ = 2\r\n  }\r\n}\r\n"
    )
    assert format_source(source, "sample.trlc", tab_size=2) == expected
    assert format_source(expected, "sample.trlc", tab_size=2) == expected


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_removes_blank_lines_at_block_boundaries(eol):
    source = (
        'package Samples\nsection "Outer" {\n \t\n'
        '    section "Inner" /* heading */ {\n\n\n'
        "        // Records\n"
        "        Item first {\n\n"
        "            value = 1\n\n        }\n\n"
        "        Item second {}\n\n    }\n\n}\n"
    ).replace("\n", eol)
    expected = (
        'package Samples\nsection "Outer" {\n'
        '    section "Inner" /* heading */ {\n'
        "        // Records\n"
        "        Item first {\n\n"
        "            value = 1\n        }\n\n"
        "        Item second {}\n    }\n}\n"
    ).replace("\n", eol)

    assert format_source(source, "sample.trlc") == expected
    assert format_source(expected, "sample.trlc") == expected


def test_does_not_format_lexically_or_structurally_malformed_source():
    lexically_malformed = 'Item sample { value = "unterminated\n'
    unclosed_brace = "Item sample { value=1\n"
    mismatched_delimiters = "Item sample { value=[1 }\n"
    unclosed_comment = "Item sample{x=1} /* unfinished"

    assert (
        format_source(lexically_malformed, "sample.trlc")
        == lexically_malformed
    )
    assert format_source(unclosed_brace, "sample.trlc") == unclosed_brace
    assert (
        format_source(mismatched_delimiters, "sample.trlc")
        == mismatched_delimiters
    )
    assert format_source(unclosed_comment, "sample.trlc") == unclosed_comment


@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
def test_handler_formats_buffer_with_utf16_end_position(fake_ls, eol):
    source = f'package Samples{eol}Item example{{label="value"}} // \U0001f642'
    register(fake_ls)
    fake_ls.workspace.get_text_document.side_effect = lambda _uri: Mock(
        source=source, position_codec=PositionCodec()
    )
    handler = fake_ls.get_handler(types.TEXT_DOCUMENT_FORMATTING)
    options = types.FormattingOptions(tab_size=2, insert_spaces=True)
    edits = handler(
        fake_ls,
        types.DocumentFormattingParams(
            types.TextDocumentIdentifier(uri="file:///sample.trlc"), options
        ),
    )
    assert edits == [
        types.TextEdit(
            types.Range(types.Position(0, 0), types.Position(1, 33)),
            f'package Samples{eol}Item example {{{eol}  label = "value"{eol}}} // \U0001f642{eol}',
        )
    ]
    assert not handler(
        fake_ls,
        types.DocumentFormattingParams(
            types.TextDocumentIdentifier(uri="file:///types.rsl"), options
        ),
    )
