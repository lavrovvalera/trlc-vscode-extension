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
"""Unit tests for server.syntax_tokens."""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

import trlc.errors
import trlc.trlc

from server.parse_guard import normalize_fs_path
from server.syntax_tokens import classify_unlinked_tokens
from server.token_utils import SEMANTIC_TOKEN_TYPES, get_token_semantic_type

BASE_RSL = """package Base

type Root {
    name String
}
"""

DEMO_RSL = """package Demo
import Base

enum Level "Severity" {
    Low "lowest"
    High
}

type Item extends Base.Root {
    level Level
    parent optional Item
    links optional Item [0 .. *]
}

tuple Ref {
    item Item
    separator @
    version Integer
}

tuple Pair {
    count Integer
    other Item
}

type Holder {
    refs optional Ref [0 .. *]
    pair optional Pair
}

checks Item {
    level != Level.High, warning "high level"
}
"""

DEMO_TRLC = """package Demo
import Base

Item first {
    name = "first"
    level = Level.Low
}

Demo.Item second {
    name = "second"
    level = Demo.Level.High
    parent = first
    links = [first, Demo.first]
}

section "Group" {
    Holder bundle {
        refs = [first@1, second@2]
        pair = (1, first)
    }
}
"""


def _named(tokens, classes):
    """Return {(identifier, occurrence): type name} for classified tokens."""
    seen: dict[str, int] = {}
    named = {}
    for index, tok in enumerate(tokens):
        if tok.kind != "IDENTIFIER":
            continue
        occurrence = seen.get(tok.value, 0)
        seen[tok.value] = occurrence + 1
        if index in classes:
            named[(tok.value, occurrence)] = SEMANTIC_TOKEN_TYPES[
                classes[index]
            ]
    return named


def _classify(make_tokens, content, file_name):
    tokens = make_tokens(content, file_name)
    return _named(tokens, classify_unlinked_tokens(tokens, file_name))


class TestRecordFiles:
    def test_field_names_stay_properties_while_the_record_is_unfinished(
        self, make_tokens
    ):
        # Given: a record whose value and closing brace are still being typed
        content = (
            "package Demo\nItem first {\n    name =\n    level = Level.Low\n"
        )
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "demo.trlc")
        # Then: both assigned field names are properties
        assert named[("name", 0)] == "property"
        assert named[("level", 0)] == "property"
        assert named[("Item", 0)] == "type"
        assert named[("first", 0)] == "variable"
        assert named[("Demo", 0)] == "namespace"

    def test_dotted_values_stay_unclassified(self, make_tokens):
        # Given: dotted values that are either enum literals or package records
        content = "Item first {\n    level = Level.Low\n    links = [Pkg.other, plain]\n}\n"
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "demo.trlc")
        # Then: only the undotted record reference gets a type
        for name in ("Level", "Low", "Pkg", "other"):
            assert (name, 0) not in named
        assert named[("plain", 0)] == "variable"

    def test_tuple_separator_identifiers_stay_unclassified(self, make_tokens):
        # Given: a tuple value whose separator is the identifier x
        content = "Size box {\n    extent = 1 x 2\n}\n"
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "demo.trlc")
        # Then: the separator is not mistaken for a record reference
        assert ("x", 0) not in named

    def test_qualified_record_type_marks_package_prefix(self, make_tokens):
        # Given: a record declared with a package-qualified type
        content = "Outer.Inner.Item first {\n}\n"
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "demo.trlc")
        # Then: the prefix is a namespace and the last part the type
        assert named[("Outer", 0)] == "namespace"
        assert named[("Inner", 0)] == "namespace"
        assert named[("Item", 0)] == "type"
        assert named[("first", 0)] == "variable"

    def test_crlf_line_endings_classify_like_lf(self, make_tokens):
        # Given: the same unfinished record with LF and CRLF line endings
        content = "Item first {\n    name =\n    parent = other\n"
        # When: both are classified
        lf = _classify(make_tokens, content, "demo.trlc")
        crlf = _classify(make_tokens, content.replace("\n", "\r\n"), "d.trlc")
        # Then: the result does not depend on the line endings
        assert crlf == lf
        assert lf[("name", 0)] == "property"

    def test_uppercase_extension_is_a_record_file(self, make_tokens):
        # Given: a Windows-style upper-case .TRLC file name
        named = _classify(make_tokens, "Item first {\n x = 1\n}\n", "D.TRLC")
        # Then: record rules still apply
        assert named[("x", 0)] == "property"


class TestSchemaFiles:
    def test_schema_component_defaults_are_not_field_assignments(
        self, make_tokens
    ):
        # Given: a schema component with a default value
        content = "package Demo\ntype T {\n    x Integer = 5\n}\n"
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "demo.rsl")
        # Then: only the declared type name is classified
        assert named == {("Demo", 0): "namespace", ("T", 0): "type"}

    def test_unfinished_enumeration_stops_at_next_declaration(
        self, make_tokens
    ):
        # Given: an enumeration whose closing brace is missing
        content = "enum E {\n    A\n    B\ntype T {\n    c Integer\n}\n"
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "demo.rsl")
        # Then: literals end at the next keyword
        assert named == {
            ("E", 0): "type",
            ("A", 0): "enumMember",
            ("B", 0): "enumMember",
            ("T", 0): "type",
        }

    def test_other_extensions_only_classify_package_names(self, make_tokens):
        # Given: a file that is neither a schema nor a record file
        content = "package A.B\nimport C\nItem first {\n x = 1\n}\n"
        # When: the lex-only tokens are classified
        named = _classify(make_tokens, content, "notes.txt")
        # Then: only package and import names are namespaces
        assert named == {
            ("A", 0): "namespace",
            ("B", 0): "namespace",
            ("C", 0): "namespace",
        }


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


def test_every_syntax_type_matches_the_parsed_type(make_tokens, tmp_path):
    """The fallback may omit identifiers but must never contradict TRLC."""
    # Given: a valid schema and record file parsed by TRLC
    files = {
        "base.rsl": BASE_RSL,
        "demo.rsl": DEMO_RSL,
        "demo.trlc": DEMO_TRLC,
    }
    parsed_tokens = _parse(tmp_path, files)

    checked = 0
    for name, content in files.items():
        parsed = parsed_tokens[name]
        # When: the same text is lexed without AST links and classified
        tokens = make_tokens(content, name)
        assert [(t.kind, t.value) for t in tokens] == [
            (t.kind, t.value) for t in parsed
        ]
        # Then: each classified identifier has TRLC's own semantic type
        for index, sem_type in classify_unlinked_tokens(tokens, name).items():
            assert get_token_semantic_type(parsed[index]) == sem_type, (
                name,
                tokens[index].value,
                tokens[index].location.line_no,
            )
            checked += 1
    assert checked >= 30
