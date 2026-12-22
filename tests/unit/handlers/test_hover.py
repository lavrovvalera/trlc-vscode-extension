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
"""Unit tests for trlc_lsp.handlers.hover.

Token positions (0-based LSP lines/cols) in types.rsl:
  line=2 col=5  → 'MyRecord'  (Record_Type)
  line=3 col=4  → 'x'         (Composite_Component)
  line=8 col=4  → 'Color'     (Enumeration_Type)
  line=9 col=4  → 'Red'       (Enumeration_Literal_Spec)
"""

# pylint: disable=missing-class-docstring,missing-function-docstring
# Test classes are thin scenario groupings; each test method documents
# its own scenario via a Given/When/Then docstring or inline comment.

# pylint: disable=redefined-outer-name  # pytest fixture names must match the fixture function name for injection

import os
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from lsprotocol.types import (
    TEXT_DOCUMENT_HOVER,
    MarkupContent,
    MarkupKind,
    Position,
    TextDocumentIdentifier,
    TextDocumentPositionParams,
)

from server.handlers import hover as hover_mod
from server.server_config import ServerConfig
from server.token_utils import uri_from_file
from tests.unit.handlers.conftest import (
    FakeLanguageServer,
    FakeVSM,
    _parse_trlc,
)


def _hover_params(uri, line, col):
    return TextDocumentPositionParams(
        text_document=TextDocumentIdentifier(uri=uri),
        position=Position(line=line, character=col),
    )


@pytest.fixture
def hover_fn(fake_ls):
    """Hover fn."""
    hover_mod.register(fake_ls)
    return fake_ls.get_handler(TEXT_DOCUMENT_HOVER)


class TestHover:
    def test_hover_on_record_type_returns_hover_object(
        self, fake_ls, hover_fn, rsl_path
    ):
        # Given: a parsed schema file, cursor on the 'MyRecord' type
        uri = uri_from_file(rsl_path)
        params = _hover_params(uri, line=2, col=5)  # 'MyRecord'
        # When: hover is requested
        result = hover_fn(fake_ls, params)
        # Then: a hover object with a range is returned
        assert result is not None
        assert result.range is not None

    def test_hover_on_enum_type_returns_hover_object(
        self, fake_ls, hover_fn, rsl_path
    ):
        # Given: a parsed schema file, cursor on the 'Color' enum type
        uri = uri_from_file(rsl_path)
        params = _hover_params(uri, line=8, col=4)  # 'Color'
        # When: hover is requested
        result = hover_fn(fake_ls, params)
        # Then: a hover object with a range is returned
        assert result is not None
        assert result.range is not None

    def test_hover_on_builtin_returns_none(self, fake_ls, hover_fn, rsl_path):
        """Builtin types like Integer have no user-defined description."""
        # Given: a parsed schema file, cursor on the builtin 'Integer' type
        uri = uri_from_file(rsl_path)
        params = _hover_params(
            uri, line=3, col=6
        )  # 'Integer' (Builtin_Integer)
        # When: hover is requested
        result = hover_fn(fake_ls, params)
        # Then: no hover object is returned
        assert result is None

    def test_hover_on_unparsed_file_returns_none(self, fake_ls, hover_fn):
        # Given: a uri that was never parsed
        params = _hover_params("file:///nonexistent.rsl", line=0, col=0)
        # When: hover is requested against that uri
        result = hover_fn(fake_ls, params)
        # Then: no hover object is returned
        assert result is None

    def test_hover_on_keyword_returns_none(self, fake_ls, hover_fn, rsl_path):
        """KEYWORD tokens have no ast_link and must return None."""
        # Given: a parsed schema file, cursor on the 'type' keyword
        uri = uri_from_file(rsl_path)
        params = _hover_params(uri, line=2, col=0)  # 'type' keyword
        # When: hover is requested
        result = hover_fn(fake_ls, params)
        # Then: no hover object is returned
        assert result is None


# ---------------------------------------------------------------------------
# Record_Object hover: a reference/declaration's own "description" field
# (regression coverage — Record_Object has no .description Python attribute
# at all, unlike Record_Type/Tuple_Type/Composite_Component/Enumeration_Type,
# so hovering over an instance name previously always returned None).
# ---------------------------------------------------------------------------

REQ_RSL = """\
package ReqPkg

type Req {
    description "Long explanation." String
    summary "Short label." optional String
    tags optional String [0 .. *]
}

type Alternative {
    value Integer
    tags optional String [0 .. *]
    extra_01 optional String
    extra_02 optional String
    extra_03 optional String
    extra_04 optional String
    extra_05 optional String
    extra_06 optional String
    extra_07 optional String
    extra_08 optional String
    extra_09 optional String
    extra_10 optional String
    extra_11 optional String
}

tuple VersionedRef {
    item Req
    separator @
    version Integer
}

type CompReq extends Req {
    derived_from "Feature behind this record." Req
    labels optional String [0 .. *]
    related [Req, Alternative] [1 .. 3]
    versioned optional VersionedRef
}
"""

REQ_TRLC = """\
package ReqPkg

Req FeatA {
    description = "Feature A shall work."
    summary = "Short version."
}

CompReq CompB {
    description = "Comp B shall do Y."
    derived_from = FeatA
    summary = "Local summary."
    labels = ["one"]
    related = [FeatA]
    versioned = FeatA@2
}

Alternative Alt {
    value = 42
    tags = ["one", "two", "three", "four", "five", "six"]
    extra_01 = "short"
    extra_02 = "two"
    extra_03 = "three"
    extra_04 = "four"
    extra_05 = "five"
    extra_06 = "six"
    extra_07 = "seven"
    extra_08 = "eight"
    extra_09 = "nine"
    extra_10 = "ten"
    extra_11 = "eleven"
}
"""


@pytest.fixture(scope="module")
def req_parsed(tmp_path_factory):
    """A real parse of REQ_RSL/REQ_TRLC: a Req type with a description
    field, one FeatA instance, and a CompReq instance whose derived_from
    references FeatA by name."""
    tmp_dir = tmp_path_factory.mktemp("hover_req_parse")
    stab, all_files, _, trlc_file = _parse_trlc(
        REQ_RSL, "req schema.rsl", REQ_TRLC, "req.trlc", tmp_dir
    )
    return stab, all_files, trlc_file


@pytest.fixture
def req_ls(req_parsed):
    stab, all_files, trlc_file = req_parsed
    vsm = FakeVSM(stab=stab, all_files=all_files)
    ls = FakeLanguageServer()
    ls.client_capabilities = SimpleNamespace(
        text_document=SimpleNamespace(
            hover=SimpleNamespace(
                content_format=[MarkupKind.Markdown, MarkupKind.PlainText]
            )
        )
    )
    ls.open_scope("req-scope", uri_from_file(trlc_file), REQ_TRLC, vsm)
    return ls, trlc_file


def _parsed_object(ls, uri, trlc_file, name):
    parsed = (
        ls.get_context_for_uri(uri)
        .snapshot()
        .vsm.all_files[os.path.normcase(trlc_file)]
    )
    return next(item for item in parsed.cu.items if item.name == name)


@pytest.mark.parametrize(
    ("line", "type_label", "optional", "doc"),
    [
        (9, "ReqPkg.Req", "no", "Feature behind this record."),
        (10, "String", "yes", "Short label."),
        (11, "String [0 .. *]", "yes", ""),
        (12, "[ReqPkg.Req, ReqPkg.Alternative] [1 .. 3]", "no", ""),
    ],
)
def test_field_hover_shows_declared_schema(
    req_ls, line, type_label, optional, doc
):
    ls, trlc_file = req_ls
    hover_mod.register(ls)
    request = ls.get_handler(TEXT_DOCUMENT_HOVER)
    result = request(ls, _hover_params(uri_from_file(trlc_file), line, 5))
    assert result is not None
    expected = f"Type: {type_label}\nOptional: {optional}"
    if doc:
        expected += f"\n\n{doc}"
    assert result.contents == MarkupContent(MarkupKind.PlainText, expected)


def test_field_hover_does_not_use_stale_assignment_link(req_ls):
    ls, trlc_file = req_ls
    uri = uri_from_file(trlc_file)
    params = _hover_params(uri, 10, 5)
    hover_mod.register(ls)
    request = ls.get_handler(TEXT_DOCUMENT_HOVER)
    assert request(ls, params) is not None

    ls.workspace.get_text_document.side_effect = None
    ls.workspace.get_text_document.return_value.source = REQ_TRLC.replace(
        'summary = "Local summary."', 'unknown = "Local summary."'
    )
    assert request(ls, params) is None


def test_field_hover_does_not_show_stale_declaring_schema(req_ls):
    ls, trlc_file = req_ls
    params = _hover_params(uri_from_file(trlc_file), 10, 5)
    hover_mod.register(ls)
    request = ls.get_handler(TEXT_DOCUMENT_HOVER)
    assert request(ls, params) is not None

    schema_uri = unquote(
        uri_from_file(
            os.path.join(os.path.dirname(trlc_file), "req schema.rsl")
        )
    )
    ls.workspace.text_documents[schema_uri] = SimpleNamespace(
        source=REQ_RSL.replace("optional String", "optional Integer")
    )
    assert request(ls, params) is None


class TestHoverOnRecordObject:
    def test_hover_on_reference_shows_target_objects_description(self, req_ls):
        """A reference hover includes the target identity and populated fields."""
        # Given: a real parse, cursor on "FeatA" inside CompB's derived_from
        ls, trlc_file = req_ls
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]  # '    derived_from = FeatA'
        col = line.index("FeatA")

        # When: hover is requested
        result = hover_fn(ls, _hover_params(uri, line=9, col=col))

        # Then: FeatA's description and other populated values are shown
        assert result is not None
        assert result.contents.kind == MarkupKind.Markdown
        assert result.contents.value == (
            "**ReqPkg.FeatA**\n\n"
            "Type: `ReqPkg.Req`\n\n"
            "### Description\n\n"
            "Feature A shall work.\n\n"
            "### Fields\n\n"
            "| Field | Value |\n"
            "| --- | --- |\n"
            "| `summary` | `Short version.` |"
        )

    def test_hover_uses_plain_text_for_clients_without_markdown(self, req_ls):
        ls, trlc_file = req_ls
        ls.client_capabilities.text_document.hover.content_format = [
            MarkupKind.PlainText
        ]
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]
        col = line.index("FeatA")

        result = hover_fn(ls, _hover_params(uri, line=9, col=col))

        assert result is not None
        assert result.contents.kind == MarkupKind.PlainText
        assert result.contents.value == (
            "ReqPkg.FeatA\n\n"
            "Type: ReqPkg.Req\n\n"
            "Description:\n\n"
            "Feature A shall work.\n\n"
            "Fields:\n\n"
            "- summary: Short version."
        )

    def test_hover_on_declaration_shows_its_own_description(self, req_ls):
        # Given: a real parse, cursor on "FeatA" at its own declaration
        ls, trlc_file = req_ls
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[2]  # 'Req FeatA {'
        col = line.index("FeatA")

        # When: hover is requested
        result = hover_fn(ls, _hover_params(uri, line=2, col=col))

        # Then: its own description and other populated values are shown
        assert result is not None
        assert "**ReqPkg.FeatA**" in result.contents.value
        assert "Feature A shall work." in result.contents.value
        assert "| `summary` | `Short version.` |" in result.contents.value

    def test_hover_includes_populated_inherited_fields(self, req_ls):
        ls, trlc_file = req_ls
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[7]  # 'CompReq CompB {'
        col = line.index("CompB")

        result = hover_fn(ls, _hover_params(uri, line=7, col=col))

        assert result is not None
        assert "**ReqPkg.CompB**" in result.contents.value
        assert "Comp B shall do Y." in result.contents.value
        assert "| `summary` | `Local summary.` |" in result.contents.value
        assert "| `derived_from` | `ReqPkg.FeatA` |" in result.contents.value
        assert "| `versioned` | `ReqPkg.FeatA @ 2` |" in result.contents.value

    def test_custom_description_component_name(self, req_ls):
        """trlcServer.hover.descriptionComponent lets a schema that doesn't
        use "description" as its summary field name still get hover
        previews — genericizes what would otherwise be a hardcoded
        assumption about one project's naming convention."""
        # Given: a config naming "summary" instead of the default "description"
        ls, trlc_file = req_ls
        ls.config = ServerConfig(hover_description_component="summary")
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]  # '    derived_from = FeatA'
        col = line.index("FeatA")

        # When: hover is requested
        result = hover_fn(ls, _hover_params(uri, line=9, col=col))

        # Then: the configured component is shown as the description
        assert result is not None
        assert "### Description\n\nShort version." in result.contents.value
        assert "Feature A shall work." in result.contents.value
        assert "| `summary` |" not in result.contents.value

    def test_hover_without_description_still_shows_object_details(
        self, req_ls
    ):
        ls, trlc_file = req_ls
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[16]  # 'Alternative Alt {'
        col = line.index("Alt", len("Alternative "))

        result = hover_fn(ls, _hover_params(uri, line=16, col=col))

        assert result is not None
        assert "**ReqPkg.Alt**" in result.contents.value
        assert "Type: `ReqPkg.Alternative`" in result.contents.value
        assert "| `value` | `42` |" in result.contents.value
        assert "### Description" not in result.contents.value
        assert "| `tags` | `[one, two, three, four, five, … (+1 more)]` |" in (
            result.contents.value
        )

    def test_non_string_description_component_remains_a_field(self, req_ls):
        ls, trlc_file = req_ls
        ls.config = ServerConfig(hover_description_component="value")
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[16]
        col = line.index("Alt", len("Alternative "))

        result = hover_fn(ls, _hover_params(uri, line=16, col=col))

        assert result is not None
        assert "### Description" not in result.contents.value
        assert "| `value` | `42` |" in result.contents.value

    def test_empty_description_component_disables_the_feature(self, req_ls):
        """An empty trlcServer.hover.descriptionComponent falls all the way
        through to the pre-existing AttributeError-caught path — same
        "nothing to show" result as before this feature existed, not an
        error."""
        # Given: the feature explicitly disabled
        ls, trlc_file = req_ls
        ls.config = ServerConfig(hover_description_component="")
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]  # '    derived_from = FeatA'
        col = line.index("FeatA")

        # When: hover is requested
        result = hover_fn(ls, _hover_params(uri, line=9, col=col))

        # Then: no hover is shown
        assert result is None

    def test_hover_does_not_show_stale_target_values(self, req_ls):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]  # '    derived_from = FeatA'
        col = line.index("FeatA")
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        ls.workspace.text_documents[unquote(uri)].source = REQ_TRLC.replace(
            '"Feature A shall work."', '"Changed before reparsing."'
        )

        assert hover_fn(ls, _hover_params(uri, line=9, col=col)) is None

    def test_hover_waits_for_changed_record_schema(self, req_ls):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        params = _hover_params(uri, 9, REQ_TRLC.splitlines()[9].index("FeatA"))
        schema_uri = unquote(
            uri_from_file(
                os.path.join(os.path.dirname(trlc_file), "req schema.rsl")
            )
        )
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        assert hover_fn(ls, params) is not None
        ls.workspace.text_documents[schema_uri] = SimpleNamespace(
            source=REQ_RSL.replace("summary ", "title ")
        )

        assert hover_fn(ls, params) is None

    def test_record_markdown_is_escaped(self, req_ls, monkeypatch):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]
        col = line.index("FeatA")
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        feat_a = _parsed_object(ls, uri, trlc_file, "FeatA")
        monkeypatch.setattr(
            feat_a.field["description"],
            "value",
            "Use **bold** <tag> & text.\n\n1. [label](command:example)",
        )
        monkeypatch.setattr(feat_a.field["summary"], "value", "left | `right`")

        result = hover_fn(ls, _hover_params(uri, line=9, col=col))

        assert result is not None
        assert (
            r"Use \*\*bold\*\* &lt;tag&gt; &amp; text."
            in result.contents.value
        )
        assert r"1\. \[label\](command:example)" in result.contents.value
        assert (
            r"| `summary` | `` left \| `right` `` |" in result.contents.value
        )

    def test_field_count_and_value_are_bounded(self, req_ls, monkeypatch):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[16]
        col = line.index("Alt", len("Alternative "))
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        alt = _parsed_object(ls, uri, trlc_file, "Alt")
        monkeypatch.setattr(alt.field["extra_01"], "value", "x" * 300)

        result = hover_fn(ls, _hover_params(uri, line=16, col=col))

        assert result is not None
        field_line = next(
            line
            for line in result.contents.value.splitlines()
            if line.startswith("| `extra_01`")
        )
        rendered_value = field_line.removesuffix(" |").split(" | ")[1]
        assert len(rendered_value) - 2 <= 200
        assert "*1 more field not shown*" in result.contents.value
        assert "`extra_11`" not in result.contents.value

    def test_long_description_is_truncated(self, req_ls, monkeypatch):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        line = REQ_TRLC.splitlines()[9]
        col = line.index("FeatA")
        hover_mod.register(ls)
        hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
        feat_a = _parsed_object(ls, uri, trlc_file, "FeatA")
        monkeypatch.setattr(feat_a.field["description"], "value", "x" * 2100)

        result = hover_fn(ls, _hover_params(uri, line=9, col=col))

        assert result is not None
        assert "… (124 more characters)" in result.contents.value
        description = result.contents.value.split(
            "### Description\n\n", maxsplit=1
        )[1].split("\n\n### Fields", maxsplit=1)[0]
        assert len(description) == 2000
