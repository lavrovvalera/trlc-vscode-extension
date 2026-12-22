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
from server.parse_guard import normalize_fs_path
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
        .vsm.all_files[normalize_fs_path(trlc_file)]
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


FEAT_A_CARD = (
    "**ReqPkg.FeatA**\n\n"
    "Short version.\n\n"
    "Type: `ReqPkg.Req`\n\n"
    "### Description\n\n"
    "Feature A shall work."
)


def _record_hover(ls, trlc_file, line, name, start=0):
    hover_mod.register(ls)
    hover_fn = ls.get_handler(TEXT_DOCUMENT_HOVER)
    col = REQ_TRLC.splitlines()[line].index(name, start)
    return hover_fn(ls, _hover_params(uri_from_file(trlc_file), line, col))


class TestHoverOnRecordObject:
    def test_hover_on_reference_shows_id_summary_type_and_description(
        self, req_ls
    ):
        ls, trlc_file = req_ls

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        assert result.contents == MarkupContent(
            MarkupKind.Markdown, FEAT_A_CARD
        )

    def test_hover_uses_plain_text_for_clients_without_markdown(self, req_ls):
        ls, trlc_file = req_ls
        ls.client_capabilities.text_document.hover.content_format = [
            MarkupKind.PlainText
        ]

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        assert result.contents == MarkupContent(
            MarkupKind.PlainText,
            "ReqPkg.FeatA\n\n"
            "Short version.\n\n"
            "Type: ReqPkg.Req\n\n"
            "Description:\n\n"
            "Feature A shall work.",
        )

    def test_hover_on_declaration_shows_the_same_card(self, req_ls):
        ls, trlc_file = req_ls

        result = _record_hover(ls, trlc_file, 2, "FeatA")

        assert result is not None
        assert result.contents.value == FEAT_A_CARD

    def test_hover_omits_other_fields(self, req_ls):
        ls, trlc_file = req_ls

        result = _record_hover(ls, trlc_file, 7, "CompB")

        assert result is not None
        assert result.contents.value == (
            "**ReqPkg.CompB**\n\n"
            "Local summary.\n\n"
            "Type: `ReqPkg.CompReq`\n\n"
            "### Description\n\n"
            "Comp B shall do Y."
        )

    def test_custom_description_component_is_not_repeated_as_summary(
        self, req_ls
    ):
        ls, trlc_file = req_ls
        ls.config = ServerConfig(hover_description_component="summary")

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        assert result.contents.value == (
            "**ReqPkg.FeatA**\n\n"
            "Type: `ReqPkg.Req`\n\n"
            "### Description\n\n"
            "Short version."
        )

    def test_custom_summary_component(self, req_ls):
        ls, trlc_file = req_ls
        ls.config = ServerConfig(
            hover_description_component="summary",
            hover_summary_component="description",
        )

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        assert result.contents.value.startswith(
            "**ReqPkg.FeatA**\n\nFeature A shall work.\n\nType:"
        )

    @pytest.mark.parametrize(
        "config",
        [
            ServerConfig(),
            ServerConfig(hover_summary_component=""),
            ServerConfig(hover_summary_component="value"),
            ServerConfig(hover_description_component="value"),
        ],
        ids=[
            "missing",
            "summary-disabled",
            "non-string-summary",
            "non-string-description",
        ],
    )
    def test_missing_or_non_string_text_is_omitted(self, req_ls, config):
        ls, trlc_file = req_ls
        ls.config = config

        result = _record_hover(ls, trlc_file, 16, "Alt", len("Alternative "))

        assert result is not None
        assert result.contents.value == (
            "**ReqPkg.Alt**\n\nType: `ReqPkg.Alternative`"
        )

    def test_empty_description_component_disables_the_feature(self, req_ls):
        ls, trlc_file = req_ls
        ls.config = ServerConfig(hover_description_component="")

        assert _record_hover(ls, trlc_file, 9, "FeatA") is None

    def test_hover_does_not_show_stale_target_values(self, req_ls):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        ls.workspace.text_documents[unquote(uri)].source = REQ_TRLC.replace(
            '"Feature A shall work."', '"Changed before reparsing."'
        )

        assert _record_hover(ls, trlc_file, 9, "FeatA") is None

    def test_hover_waits_for_changed_record_schema(self, req_ls):
        ls, trlc_file = req_ls
        schema_uri = unquote(
            uri_from_file(
                os.path.join(os.path.dirname(trlc_file), "req schema.rsl")
            )
        )
        assert _record_hover(ls, trlc_file, 9, "FeatA") is not None
        ls.workspace.text_documents[schema_uri] = SimpleNamespace(
            source=REQ_RSL.replace("summary ", "title ")
        )

        assert _record_hover(ls, trlc_file, 9, "FeatA") is None

    def test_record_markdown_is_escaped(self, req_ls, monkeypatch):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        feat_a = _parsed_object(ls, uri, trlc_file, "FeatA")
        monkeypatch.setattr(
            feat_a.field["description"],
            "value",
            "Use **bold** <tag> & text.\n\n1. [label](command:example)",
        )
        monkeypatch.setattr(
            feat_a.field["summary"], "value", "# left\n  `right`"
        )

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        assert (
            r"Use \*\*bold\*\* &lt;tag&gt; &amp; text."
            in result.contents.value
        )
        assert r"1\. \[label\](command:example)" in result.contents.value
        assert "\n\n" + r"\# left \`right\`" + "\n\n" in result.contents.value

    def test_long_summary_is_truncated(self, req_ls, monkeypatch):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        feat_a = _parsed_object(ls, uri, trlc_file, "FeatA")
        monkeypatch.setattr(feat_a.field["summary"], "value", "x" * 300)

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        summary = result.contents.value.split("\n\n")[1]
        assert len(summary) == 200
        assert summary.endswith("more characters)")

    def test_long_description_is_truncated(self, req_ls, monkeypatch):
        ls, trlc_file = req_ls
        uri = uri_from_file(trlc_file)
        feat_a = _parsed_object(ls, uri, trlc_file, "FeatA")
        monkeypatch.setattr(feat_a.field["description"], "value", "x" * 2100)

        result = _record_hover(ls, trlc_file, 9, "FeatA")

        assert result is not None
        assert "… (124 more characters)" in result.contents.value
        description = result.contents.value.split(
            "### Description\n\n", maxsplit=1
        )[1]
        assert len(description) == 2000
