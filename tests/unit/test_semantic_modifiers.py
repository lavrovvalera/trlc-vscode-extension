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
"""Unit tests for server.semantic_modifiers."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

import pytest
import trlc.errors
import trlc.trlc

from server.parse_guard import normalize_fs_path
from server.semantic_modifiers import (
    ABSTRACT,
    DECLARATION,
    FROZEN,
    OPTIONAL,
    PROSE,
    compute_token_modifiers,
)

PROSE_FIELDS = frozenset({"description", "summary"})

DOC_RSL = """package Doc

abstract type Base "Shared fields" {
    description optional Markup_String
    notes optional Markup_String [0 .. *]
    summary optional String
    tag String
    count optional Integer
}

tuple Pair {
    label String
    weight Integer
}

type Req extends Base {
    freeze tag = "fixed"
    pair optional Pair
    title String
}
"""

DOC_TRLC = '''package Doc

Req first {
    description = """Multi-line
    prose"""
    notes = ["note a", "note b"]
    summary = "short"
    title = "Not prose"
    pair = ("label", 1)
    count = 3
}
'''


def _parse(tmp_path, files):
    """Parse *files* with TRLC; return {file name: parsed token list}."""
    mh = trlc.errors.Message_Handler()
    sm = trlc.trlc.Source_Manager(mh=mh, verify_mode=False)
    paths = {}
    for name, content in files.items():
        path = normalize_fs_path(str(tmp_path / name))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        sm.register_file(path)
        paths[name] = path
    assert sm.process() is not None
    assert mh.errors == 0
    return {
        name: sm.all_files[path].lexer.tokens for name, path in paths.items()
    }


def _bits(tokens, file_name, value, occurrence=0, prose=PROSE_FIELDS):
    """Return the modifier bits of the *occurrence*-th token with *value*."""
    modifiers = compute_token_modifiers(tokens, file_name, prose)
    matches = [i for i, tok in enumerate(tokens) if tok.value == value]
    return modifiers.get(matches[occurrence], 0)


@pytest.fixture(name="parsed")
def _parsed(tmp_path):
    return _parse(tmp_path, {"doc.rsl": DOC_RSL, "doc.trlc": DOC_TRLC})


class TestIdentifierModifiers:
    def test_declarations_are_marked_only_where_defined(self, parsed):
        # Given: a parsed schema and record file
        rsl, trlc_tokens = parsed["doc.rsl"], parsed["doc.trlc"]
        # When/Then: definitions carry `declaration`, references do not
        assert _bits(rsl, "doc.rsl", "Base") & DECLARATION
        assert not _bits(rsl, "doc.rsl", "Base", 1) & DECLARATION
        assert _bits(rsl, "doc.rsl", "title") & DECLARATION
        assert _bits(trlc_tokens, "doc.trlc", "first") & DECLARATION
        assert not _bits(trlc_tokens, "doc.trlc", "title") & DECLARATION
        assert not _bits(trlc_tokens, "doc.trlc", "Req") & DECLARATION

    def test_abstract_types_are_marked_at_definition_and_use(self, parsed):
        # Given/When/Then: both occurrences of the abstract type are
        # `abstract`, the concrete type is not
        rsl = parsed["doc.rsl"]
        assert _bits(rsl, "doc.rsl", "Base") & ABSTRACT
        assert _bits(rsl, "doc.rsl", "Base", 1) & ABSTRACT
        assert not _bits(rsl, "doc.rsl", "Req") & ABSTRACT
        assert not _bits(parsed["doc.trlc"], "doc.trlc", "Req") & ABSTRACT

    def test_optional_fields_are_marked_in_schema_and_records(self, parsed):
        # Given/When/Then: optional components are `optional` wherever they
        # appear; mandatory ones are not
        rsl, trlc_tokens = parsed["doc.rsl"], parsed["doc.trlc"]
        assert _bits(rsl, "doc.rsl", "summary") & OPTIONAL
        assert _bits(trlc_tokens, "doc.trlc", "summary") & OPTIONAL
        assert not _bits(rsl, "doc.rsl", "title") & OPTIONAL
        assert not _bits(trlc_tokens, "doc.trlc", "title") & OPTIONAL

    def test_frozen_marks_the_field_after_freeze(self, parsed):
        # Given/When/Then: only the frozen occurrence of `tag` is `frozen`
        rsl = parsed["doc.rsl"]
        assert not _bits(rsl, "doc.rsl", "tag") & FROZEN
        assert _bits(rsl, "doc.rsl", "tag", 1) & FROZEN


class TestProse:
    def test_prose_strings_in_parsed_records(self, parsed):
        # Given: the parsed record file
        tokens = parsed["doc.trlc"]
        strings = {
            tok.value: _bits(tokens, "doc.trlc", tok.value)
            for tok in tokens
            if tok.kind == "STRING"
        }
        # When/Then: triple-quoted, Markup_String (and arrays of it) and the
        # configured summary are prose; other strings and tuple members not
        assert strings == {
            "Multi-line\nprose": PROSE,
            "note a": PROSE,
            "note b": PROSE,
            "short": PROSE,
            "Not prose": 0,
            "label": 0,
        }

    def test_configured_fields_follow_the_setting(self, parsed):
        # Given: no configured prose fields
        tokens = parsed["doc.trlc"]
        # When/Then: the String-typed summary is no longer prose, while the
        # Markup_String description still is
        assert _bits(tokens, "doc.trlc", "short", prose=set()) == 0
        assert _bits(tokens, "doc.trlc", "note a", prose=set()) == PROSE

    def test_configured_non_string_field_is_not_prose(self, parsed):
        # Given/When/Then: naming an Integer field changes nothing
        tokens = parsed["doc.trlc"]
        modifiers = compute_token_modifiers(tokens, "doc.trlc", {"count"})
        number = next(i for i, t in enumerate(tokens) if t.value == 3)
        assert number not in modifiers

    def test_schema_strings_are_not_field_values(self, parsed):
        # Given/When/Then: the type description and the frozen value in the
        # schema are not prose, even if `tag` were a configured field
        rsl = parsed["doc.rsl"]
        assert _bits(rsl, "doc.rsl", "Shared fields") == 0
        assert _bits(rsl, "doc.rsl", "fixed", prose={"tag"}) == 0

    def test_lex_only_fallback_marks_prose_by_name_and_quotes(
        self, make_tokens
    ):
        # Given: an unparsed record buffer, lexed without AST links
        content = (
            "Req first {\n"
            '    summary = "short"\n'
            "    title = '''long\ntext'''\n"
            '    other = "plain"\n'
            "}\n"
        )
        tokens = make_tokens(content, "doc.trlc")
        # When: modifiers are computed
        modifiers = compute_token_modifiers(tokens, "doc.trlc", PROSE_FIELDS)
        # Then: only the configured field value and the triple-quoted
        # string are prose; identifiers have no modifiers without the AST
        assert {tokens[i].value: bits for i, bits in modifiers.items()} == {
            "short": PROSE,
            "long\ntext": PROSE,
        }
