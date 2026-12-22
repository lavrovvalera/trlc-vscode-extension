# *******************************************************************************
# TRLC VSCode Extension
# Copyright (C) 2025 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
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
"""Hover handler."""

import re
from typing import Optional

import trlc.ast
from lsprotocol.types import (
    TEXT_DOCUMENT_HOVER,
    Hover,
    MarkupContent,
    MarkupKind,
    TextDocumentPositionParams,
)
from trlc.lexer import Token

from ..server_protocol import ServerProtocol
from ..token_utils import (
    get_location,
    open_source_has_changed,
    record_schema_has_changed,
    resolve_identifier_at_position,
    resolve_unresolved_record_reference,
)

_MAX_DESCRIPTION_LENGTH = 2000
_MAX_SUMMARY_LENGTH = 200
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_!\[\]~])")
_MARKDOWN_BLOCK_START = re.compile(r"^(\d*)([#\-+=.)])")


def _type_label(declared_type: trlc.ast.Type) -> str:
    if isinstance(declared_type, trlc.ast.Array_Type):
        upper = declared_type.upper_bound
        limit = "*" if upper is None else str(upper)
        element = declared_type.element_type
        assert (
            element is not None
        )  # Declared arrays always have an element type.
        return (
            f"{_type_label(element)} [{declared_type.lower_bound} .. {limit}]"
        )
    if isinstance(declared_type, trlc.ast.Union_Type):
        return "[" + ", ".join(map(_type_label, declared_type.types)) + "]"
    if isinstance(declared_type, trlc.ast.Concrete_Type):
        return declared_type.fully_qualified_name()
    return declared_type.name


def _inline_code(text: str) -> str:
    text = " ".join(text.split())
    fence = "`" * (
        max((len(run) for run in re.findall(r"`+", text)), default=0) + 1
    )
    padding = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{fence}{padding}{text}{padding}{fence}"


def _escape_markdown(text: str) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    lines = []
    for line in text.splitlines():
        line = _MARKDOWN_SPECIAL.sub(r"\\\1", line.lstrip())
        lines.append(_MARKDOWN_BLOCK_START.sub(r"\1\\\2", line))
    return "\n".join(lines)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    while True:
        suffix = f" … ({omitted} more characters)"
        prefix = text[: max(0, limit - len(suffix))].rstrip()
        updated_omitted = len(text) - len(prefix)
        if updated_omitted == omitted:
            return prefix + suffix
        omitted = updated_omitted


def _hover_markup_kind(ls: ServerProtocol) -> MarkupKind:
    text_document = ls.client_capabilities.text_document
    hover = text_document.hover if text_document is not None else None
    formats = hover.content_format if hover is not None else None
    for markup_kind in formats or (MarkupKind.PlainText,):
        if markup_kind in (MarkupKind.Markdown, MarkupKind.PlainText):
            return markup_kind
    return MarkupKind.PlainText


def _record_object_contents(
    ast_obj: trlc.ast.Record_Object,
    description_component: str,
    summary_component: str,
    markup_kind: MarkupKind,
) -> Optional[MarkupContent]:
    if not description_component:
        return None

    markdown = markup_kind == MarkupKind.Markdown
    object_name = ast_obj.fully_qualified_name()
    type_name = ast_obj.n_typ.fully_qualified_name()
    lines = [
        f"**{_escape_markdown(object_name)}**" if markdown else object_name
    ]

    summary = (
        _record_object_description(ast_obj, summary_component)
        if summary_component and summary_component != description_component
        else None
    )
    summary = " ".join((summary or "").split())
    if summary:
        summary = _truncate(summary, _MAX_SUMMARY_LENGTH)
        lines.extend(["", _escape_markdown(summary) if markdown else summary])

    lines.extend(
        [
            "",
            "Type: " + (_inline_code(type_name) if markdown else type_name),
        ]
    )

    description = _record_object_description(ast_obj, description_component)
    if description and description.strip():
        description = _truncate(description, _MAX_DESCRIPTION_LENGTH)
        lines.extend(
            [
                "",
                "### Description" if markdown else "Description:",
                "",
                _escape_markdown(description) if markdown else description,
            ]
        )

    return MarkupContent(kind=markup_kind, value="\n".join(lines))


def _component_contents(
    ls: ServerProtocol, token: Token, component: trlc.ast.Composite_Component
) -> Optional[MarkupContent]:
    if token.ast_link is None or open_source_has_changed(
        ls.workspace, component.location
    ):
        return None
    optional = "yes" if component.optional else "no"
    text = f"Type: {_type_label(component.n_typ)}\nOptional: {optional}"
    if component.description:
        text += f"\n\n{component.description}"
    return MarkupContent(kind=MarkupKind.PlainText, value=text)


def _record_object_description(
    ast_obj: trlc.ast.Record_Object, component_name: str
) -> Optional[str]:
    """Read a schema-specific text component only from a string field."""
    value = ast_obj.field.get(component_name)
    if not isinstance(value, trlc.ast.String_Literal):
        return None
    return value.value


def register(server: "ServerProtocol") -> None:
    """Register the hover handler on *server*."""

    @server.feature(TEXT_DOCUMENT_HOVER)
    def hover(ls, params: TextDocumentPositionParams):
        """
        Provides user defined description from Record_Type, Tuple_Type,
        Enumeration_Type and Enumeration_Literal_Spec at
        the identifier token at a given cursor position associated with the
        described AST object. Linked components show their declared schema.
        Record names and references show a preview of the resolved record.

        Falls back to a lex-only pass plus name-based symbol lookup (see
        :func:`~server.token_utils.resolve_identifier_at_position`) when the
        file (or another file in the same scope) currently has a syntax
        error that dropped it out of the last full parse — otherwise a
        wholly valid identifier would silently show nothing just because
        TRLC's ``Source_Manager.process()`` keeps no partial AST for a file
        with an error.

        Also falls back to a by-name lookup (see
        :func:`~server.token_utils.resolve_unresolved_record_reference`)
        when the token resolves to an unresolved ``Record_Reference`` — e.g.
        a valid, later entry in a ``derived_from`` list left unresolved
        because an earlier, unrelated entry in the same list broke TRLC's
        deferred resolution pass — same fallback navigation uses.
        """
        resolved = resolve_identifier_at_position(
            ls, params, greedy=False, kinds=("IDENTIFIER",)
        )
        if resolved is None:
            return None
        cur_tok, ast_obj = resolved
        if ast_obj is None:
            ast_obj = resolve_unresolved_record_reference(cur_tok.ast_link)

        tok_loc = get_location(cur_tok)
        tok_rng = tok_loc.range
        if isinstance(ast_obj, trlc.ast.Composite_Component):
            contents = _component_contents(ls, cur_tok, ast_obj)
            return (
                None
                if contents is None
                else Hover(contents=contents, range=tok_rng)
            )

        if isinstance(ast_obj, trlc.ast.Record_Object):
            if open_source_has_changed(
                ls.workspace, ast_obj.location
            ) or record_schema_has_changed(ls.workspace, ast_obj.n_typ):
                return None
            config = ls.get_config_for_uri(params.text_document.uri)
            contents = _record_object_contents(
                ast_obj,
                config.hover_description_component,
                config.hover_summary_component,
                _hover_markup_kind(ls),
            )
            return (
                None
                if contents is None
                else Hover(contents=contents, range=tok_rng)
            )

        if isinstance(
            ast_obj,
            (
                trlc.ast.Composite_Type,
                trlc.ast.Enumeration_Type,
                trlc.ast.Enumeration_Literal_Spec,
            ),
        ):
            return Hover(contents=ast_obj.description, range=tok_rng)
        return None
