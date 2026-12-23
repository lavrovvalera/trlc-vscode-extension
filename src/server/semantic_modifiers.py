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
"""Semantic token modifiers derived from the TRLC AST and token sequence.

Identifier modifiers (``declaration``, ``abstract``, ``optional``,
``frozen``) need an AST link and are absent for lex-only fallback tokens.
``prose`` marks strings a reader treats as running text: triple-quoted
strings, values of ``Markup_String`` fields (or arrays of them), and values
of the configured description and summary fields. The field rules apply to
``.trlc`` record values only; strings inside arrays have no AST link, so the
governing field is tracked through the token sequence.
"""

from collections.abc import Collection, Sequence
from typing import Optional

import trlc.ast

from .token_utils import get_ast_entity

SEMANTIC_TOKEN_MODIFIERS = [
    "declaration",  # 1 << 0, standard
    "abstract",  # 1 << 1, standard
    "optional",  # 1 << 2, custom
    "frozen",  # 1 << 3, custom; not ``readonly``, which themes color as a constant
    "prose",  # 1 << 4, custom
]

DECLARATION = 1 << SEMANTIC_TOKEN_MODIFIERS.index("declaration")
ABSTRACT = 1 << SEMANTIC_TOKEN_MODIFIERS.index("abstract")
OPTIONAL = 1 << SEMANTIC_TOKEN_MODIFIERS.index("optional")
FROZEN = 1 << SEMANTIC_TOKEN_MODIFIERS.index("frozen")
PROSE = 1 << SEMANTIC_TOKEN_MODIFIERS.index("prose")


def _raw_text(tok) -> str:
    lexer = tok.location.lexer
    if lexer is None:
        return ""
    return lexer.content[tok.location.start_pos : tok.location.end_pos + 1]


def _is_declaration(tok, entity) -> bool:
    location = getattr(entity, "location", None)
    return (
        location is not None
        and location.file_name == tok.location.file_name
        and location.start_pos == tok.location.start_pos
    )


def _identifier_modifiers(tok, prev) -> int:
    entity = get_ast_entity(tok)
    if entity is None:
        return 0
    bits = DECLARATION if _is_declaration(tok, entity) else 0
    if isinstance(entity, trlc.ast.Record_Type) and entity.is_abstract:
        bits |= ABSTRACT
    if isinstance(entity, trlc.ast.Composite_Component):
        if entity.optional:
            bits |= OPTIONAL
        if (
            prev is not None
            and prev.kind == "KEYWORD"
            and prev.value == "freeze"
        ):
            bits |= FROZEN
    return bits


def _is_prose_field(tok, prose_fields: Collection[str]) -> bool:
    """True if strings assigned to field token *tok* are prose."""
    entity = get_ast_entity(tok) if tok.ast_link is not None else None
    if not isinstance(entity, trlc.ast.Composite_Component):
        return tok.value in prose_fields
    value_type = entity.n_typ
    if isinstance(value_type, trlc.ast.Array_Type):
        value_type = value_type.element_type
    if isinstance(value_type, trlc.ast.Builtin_Markup_String):
        return True
    return entity.name in prose_fields and isinstance(
        value_type, trlc.ast.Builtin_String
    )


def compute_token_modifiers(
    tokens: Sequence, file_name: Optional[str], prose_fields: Collection[str]
) -> dict[int, int]:
    """Map token indices to modifier bitsets (see SEMANTIC_TOKEN_MODIFIERS).

    *tokens* belong to *file_name*; *prose_fields* are field names whose
    string values count as prose. Tokens without modifiers are absent.
    """
    track_fields = (file_name or "").lower().endswith(".trlc")
    result: dict[int, int] = {}
    field: Optional[object] = None
    field_is_prose = False
    tuple_depth = 0
    prev = None
    for index, tok in enumerate(tokens):
        nxt = tokens[index + 1] if index + 1 < len(tokens) else None
        if tok.kind == "IDENTIFIER":
            bits = (
                _identifier_modifiers(tok, prev)
                if tok.ast_link is not None
                else 0
            )
            if bits:
                result[index] = bits
            if (
                track_fields
                and tuple_depth == 0
                and nxt is not None
                and nxt.kind == "ASSIGN"
            ):
                field = tok
                field_is_prose = _is_prose_field(tok, prose_fields)
        elif tok.kind in ("C_BRA", "C_KET"):
            field = None
            tuple_depth = 0
        elif tok.kind == "BRA":
            tuple_depth += 1
        elif tok.kind == "KET":
            tuple_depth = max(0, tuple_depth - 1)
        elif tok.kind == "STRING":
            if _raw_text(tok).startswith(("'''", '"""')) or (
                field is not None and tuple_depth == 0 and field_is_prose
            ):
                result[index] = PROSE
        prev = tok
    return result
