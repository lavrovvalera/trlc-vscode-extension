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
"""Complete unassigned components in editable record bodies."""

import logging
from bisect import bisect_left
from copy import copy
from io import StringIO

from lsprotocol.types import (
    CompletionItem,
    CompletionItemKind,
    InsertTextFormat,
    Position,
    Range,
    TextEdit,
)
from trlc import ast
from trlc.errors import Message_Handler, TRLC_Error
from trlc.lexer import Token, TRLC_Lexer
from trlc.parser import Parser

from ..server_protocol import TextDocumentProtocol, WorkspaceProtocol
from ..token_utils import (
    lookup_by_name,
    open_source_has_changed,
    position_mapper,
)

LOGGER = logging.getLogger(__name__)


def find_enclosing_brace_index(
    tokens: list[Token], from_index: int
) -> int | None:
    """Return the nearest unclosed opening brace at or before the index."""
    depth = 0
    for i in range(from_index, -1, -1):
        kind = tokens[i].kind
        if kind == "C_KET":
            depth += 1
        elif kind == "C_BRA":
            if depth == 0:
                return i
            depth -= 1
    return None


def _edit_site(
    tokens: list[Token], source: str, offset: int
) -> tuple[int, int] | None:
    index = bisect_left(
        tokens, offset, key=lambda token: token.location.start_pos
    )
    left = tokens[index - 1] if index else None
    if left is not None:
        left_end = left.location.end_pos + 1
        if left.kind == "IDENTIFIER" and offset <= left_end:
            index -= 1
            offset = left.location.start_pos
        elif offset < left_end or source[left_end:offset].strip():
            return None
        elif offset == left_end and left.kind != "C_BRA":
            return None

    right = tokens[index] if index < len(tokens) else None
    if right is not None and right.location.start_pos == offset:
        if right.kind == "IDENTIFIER":
            following = index + 1
            while (
                following < len(tokens) and tokens[following].kind == "COMMENT"
            ):
                following += 1
            if following < len(tokens) and tokens[following].kind == "ASSIGN":
                return None
            return offset, right.location.end_pos + 1
        if right.kind != "C_KET":
            return None
    return offset, offset


def _field_edit(
    tokens: list[Token], document: TextDocumentProtocol, position: Position
) -> tuple[int, Range] | None:
    source = document.source
    site = _edit_site(tokens, source, document.offset_at_position(position))
    if site is None:
        return None
    start, end = site
    position_at = position_mapper(source, document.position_codec)
    return start, Range(position_at(start), position_at(end))


class _PreviewLexer(TRLC_Lexer):
    """Give the TRLC parser private token copies for its AST links."""

    def __init__(self, messages: Message_Handler, tokens: list[Token]):
        super().__init__(messages, tokens[0].location.file_name, "")
        self._stream = iter(tokens)

    def token(self) -> Token | None:
        token = next(self._stream, None)
        return copy(token) if token is not None else None


class _PreviewParser(Parser):
    """Report unfinished nested values as normal syntax errors."""

    def parse_value(self, typ: ast.Type) -> ast.Expression:
        # TRLC's separator-form tuple parser assumes at least one token.
        if self.nt is None:
            self.mh.error(
                self.ct.location, "expected a value before end of file"
            )
        return super().parse_value(typ)


def _qualified_start(tokens: list[Token], last: int) -> int:
    while last >= 2 and (tokens[last - 2].kind, tokens[last - 1].kind) == (
        "IDENTIFIER",
        "DOT",
    ):
        last -= 2
    return last


def _known_package(tokens: list[Token], symbols: ast.Symbol_Table) -> bool:
    # Parsing an unknown TRLC package would register it in the shared table.
    if [token.kind for token in tokens[:2]] != ["KEYWORD", "IDENTIFIER"]:
        return False
    if tokens[0].value != "package":
        return False
    end = 2
    while [token.kind for token in tokens[end : end + 2]] == [
        "DOT",
        "IDENTIFIER",
    ]:
        end += 2
    name = ".".join(token.value for token in tokens[1:end:2])
    return lookup_by_name(symbols, name, ast.Package) is not None


def _matches_separator(separator: ast.Separator, prefix: str) -> bool:
    return separator.token.kind == "IDENTIFIER" and (
        separator.token.value.startswith(prefix)
    )


def _could_continue_value(value: ast.Expression, prefix: str) -> bool:
    typ = value.typ
    if isinstance(typ, ast.Union_Type):
        # A standalone reference may also be the first part of a tuple alternative.
        return any(
            _matches_separator(member.separators[0], prefix)
            for member in typ.types
            if isinstance(member, ast.Tuple_Type) and member.has_separators()
        )
    if not isinstance(value, ast.Tuple_Aggregate) or not typ.has_separators():
        return False

    # Only the next omitted separator or a separator in the last value can
    # still consume text after an otherwise complete tuple.
    last = None
    pending = None
    for item in typ.iter_sequence():
        if isinstance(item, ast.Separator):
            pending = item
        else:
            part = value.value[item.name]
            if isinstance(part, ast.Implicit_Null):
                break
            last = part
            pending = None
    return (pending is not None and _matches_separator(pending, prefix)) or (
        last is not None and _could_continue_value(last, prefix)
    )


def _parse_assignment_prefix(
    parser: Parser, header: int, boundary: int
) -> ast.Record_Type | None:
    parser.parse_preamble("trlc")
    parser.cu.resolve_imports(parser.mh, parser.stab)
    while parser.nt and parser.nt.location.start_pos < header:
        parser.advance()
    if parser.nt is None or parser.nt.location.start_pos != header:
        return None

    record_type = parser.parse_qualified_name(
        parser.default_scope, ast.Record_Type
    )
    if record_type.is_abstract:
        return None
    parser.match("IDENTIFIER")
    parser.match("C_BRA")
    while parser.nt and parser.nt.location.start_pos < boundary:
        parser.match("IDENTIFIER")
        component = record_type.components.lookup(
            parser.mh, parser.ct, ast.Composite_Component
        )
        parser.match("ASSIGN")
        if parser.nt is None or parser.nt.location.start_pos >= boundary:
            return None
        value = parser.parse_value(component.n_typ)
        if parser.ct.location.end_pos >= boundary:
            return None
        if (
            parser.nt
            and parser.nt.location.start_pos == boundary
            and parser.nt.kind == "IDENTIFIER"
            and _could_continue_value(value, parser.nt.value)
        ):
            return None
    return record_type


def _record_type_at_slot(
    tokens: list[Token], symbols: ast.Symbol_Table, brace: int, boundary: int
) -> ast.Record_Type | None:
    if (
        brace < 2
        or [token.kind for token in tokens[brace - 2 : brace]]
        != ["IDENTIFIER", "IDENTIFIER"]
        or not _known_package(tokens, symbols)
    ):
        return None
    parent = find_enclosing_brace_index(tokens, brace - 1)
    if parent is not None and not (
        parent >= 2
        and tokens[parent - 2].kind == "KEYWORD"
        and tokens[parent - 2].value == "section"
        and tokens[parent - 1].kind == "STRING"
    ):
        return None

    header = tokens[_qualified_start(tokens, brace - 2)].location.start_pos
    messages = Message_Handler(out=StringIO(), brief=True)
    lexer = _PreviewLexer(messages, tokens)
    parser = _PreviewParser(
        messages, symbols, lexer.file_name, False, False, lexer=lexer
    )
    try:
        return _parse_assignment_prefix(parser, header, boundary)
    except TRLC_Error as error:
        LOGGER.debug("Skipping assignment completion: %s", error.message)
        return None


def _record_assignments(tokens: list[Token], brace: int) -> set[str]:
    # Values cannot contain assignment tokens. Keep recognizing explicit
    # field names even if an earlier value has a missing closing delimiter.
    assigned = set()
    for index in range(brace + 1, len(tokens) - 1):
        left, right = tokens[index], tokens[index + 1]
        if left.kind in ("C_BRA", "C_KET"):
            break
        if left.kind == "IDENTIFIER" and right.kind == "ASSIGN":
            assigned.add(left.value)
    return assigned


def _schema_has_changed(
    workspace: WorkspaceProtocol, record_type: ast.Record_Type | None
) -> bool:
    while record_type is not None:
        if open_source_has_changed(workspace, record_type.location):
            return True
        record_type = record_type.parent
    return False


def _item(
    component: ast.Composite_Component, edit_range: Range
) -> CompletionItem:
    # TRLC 3.0.1 has no non-null component defaults.
    default = getattr(component, "default_value", None)
    if component.optional:
        detail = "Optional"
    elif default is not None:
        detail = "Has default"
    else:
        detail = "Required"
    return CompletionItem(
        label=component.name,
        kind=CompletionItemKind.Field,
        detail=detail,
        sort_text=f"{int(detail != 'Required')}{component.name}",
        insert_text_format=InsertTextFormat.Snippet,
        text_edit=TextEdit(edit_range, f"{component.name} = ${{1:value}}"),
    )


def field_assignment_items(
    tokens: list[Token],
    symbols: ast.Symbol_Table,
    workspace: WorkspaceProtocol,
    uri: str,
    position: Position,
) -> list[CompletionItem]:
    """Find a field slot in live tokens and resolve it against the scope's schema."""
    try:
        edit = _field_edit(tokens, workspace.get_text_document(uri), position)
    except OSError as error:
        LOGGER.debug("Skipping assignment completion for %s: %s", uri, error)
        return []
    if edit is None:
        return []
    start, edit_range = edit
    # Keep comments for the caret check, but ignore them in grammar lookups.
    code = [token for token in tokens if token.kind != "COMMENT"]
    index = bisect_left(
        code, start, key=lambda token: token.location.start_pos
    )
    brace = find_enclosing_brace_index(code, index - 1)
    if brace is None:
        return []
    record_type = _record_type_at_slot(code, symbols, brace, start)
    if record_type is None:
        return []
    if _schema_has_changed(workspace, record_type):
        LOGGER.debug(
            "Skipping assignment completion: waiting for schema reparse"
        )
        return []

    assigned = _record_assignments(code, brace)
    return [
        _item(component, edit_range)
        for component in record_type.all_components()
        if component.name not in assigned
        and not record_type.is_frozen(component)
    ]
