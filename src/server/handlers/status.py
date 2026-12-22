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

"""Custom requests for the client's scope status, files and Bazel selection."""

from dataclasses import dataclass
from typing import TypedDict

from lsprotocol.types import INITIALIZE, DiagnosticSeverity, InitializeParams

from ..parse_context import ParseResult
from ..server_config import ParseMode, ServerConfig
from ..server_protocol import ServerProtocol

SCOPE_STATUS_METHOD = "trlc/scopeStatus"
SCOPE_FILES_METHOD = "trlc/scopeFiles"
SCOPE_DETAILS_METHOD = "trlc/scopeDetails"
BAZEL_SCOPE_METHOD = "trlc/bazelScope"
SET_BAZEL_OWNER_METHOD = "trlc/setBazelOwner"
BAZEL_OWNER_REMOVED_METHOD = "trlc/bazelOwnerRemoved"


@dataclass
class ScopeStatusParams:
    """Identify the client's active document."""

    uri: str


@dataclass
class BazelOwnerParams:
    """An explicit label, or null to restore default owner selection."""

    uri: str
    label: str | None = None


class BazelOwnerInfo(TypedDict):
    """One candidate in the explain response."""

    label: str
    ruleClass: str
    macro: str | None
    closureSize: int | None
    exclusion: str | None


class BazelScopeInfo(TypedDict):
    """The latest discovery and the already-parsed owner, if any."""

    root: str | None
    outcome: str
    detail: str | None
    selectedOwner: str | None
    publishedOwner: str | None
    preferredOwner: str | None
    owners: list[BazelOwnerInfo]


def _initialize_bazel_owners(
    ls: ServerProtocol, params: InitializeParams
) -> None:
    options = params.initialization_options
    if not isinstance(options, dict):
        return
    selections = options.get("bazelOwners")
    if not isinstance(selections, dict):
        return
    ls.bazel_selections.update(
        {
            uri: label
            for uri, label in selections.items()
            if isinstance(uri, str)
            and uri.startswith("file:")
            and isinstance(label, str)
            and label.startswith("//")
            and ":" in label
            and not any(char in label for char in '"\\\n\r')
        }
    )


def _count_by_severity(diagnostics: dict, severity: DiagnosticSeverity) -> int:
    return sum(
        1
        for file_diagnostics in diagnostics.values()
        for d in file_diagnostics
        if d.severity == severity
    )


def _unbound_bazel_status(ls: ServerProtocol, uri: str) -> dict | None:
    config: ServerConfig = ls.get_config_for_uri(uri)
    if config.parse_mode != ParseMode.BAZEL or uri not in ls.fh.snapshot():
        return None
    return {
        "scopeId": "",
        "parseMode": ParseMode.BAZEL.value,
        "scopeSourceOrigin": config.scope_source_origin,
        "verifyMode": config.verify_mode,
        "fileCount": 0,
        "openFileCount": 1,
        "errorCount": 0,
        "warningCount": 0,
        "fallbackReason": None,
    }


def _scope_snapshot(
    ls: ServerProtocol, uri: str
) -> tuple[dict | None, ParseResult | None]:
    context = ls.get_context_for_uri(uri)
    result = context.snapshot() if context is not None else None
    if context is None or result is None or result.parse_mode is None:
        return _unbound_bazel_status(ls, uri), None

    mode = result.parse_mode
    owner = result.bazel_owners.get(uri)
    if mode == ParseMode.BAZEL and not (owner or result.fallback_reason):
        return _unbound_bazel_status(ls, uri), None
    if mode == ParseMode.AUTO:
        mode = ParseMode.WORKSPACE
    status = {
        "scopeId": context.scope_id,
        "parseMode": (ParseMode.BAZEL if owner else mode).value,
        "scopeSourceOrigin": result.scope_source_origin,
        "verifyMode": result.vsm.verify_mode,
        "fileCount": len(result.vsm.all_files),
        "openFileCount": ls.store.open_file_count(context),
        "errorCount": _count_by_severity(
            result.diagnostics, DiagnosticSeverity.Error
        ),
        "warningCount": _count_by_severity(
            result.diagnostics, DiagnosticSeverity.Warning
        ),
        "fallbackReason": result.fallback_reason,
        "bazelOwner": (
            {"label": owner.label, "index": owner.index, "count": owner.count}
            if owner
            else None
        ),
    }
    return status, result


def register(server: "ServerProtocol") -> None:
    """Register the scope and Bazel requests on *server*."""

    server.feature(INITIALIZE)(_initialize_bazel_owners)

    @server.feature(BAZEL_SCOPE_METHOD)
    def bazel_scope(ls, params: ScopeStatusParams) -> BazelScopeInfo | None:
        """Return the last discovery; do not block on Bazel from LSP handlers."""
        uri = params.uri
        if ls.get_config_for_uri(uri).parse_mode != ParseMode.BAZEL:
            return None
        discovery = ls.bazel_discovery.get(uri)
        if discovery is None:
            return {
                "root": None,
                "outcome": "pending",
                "detail": None,
                "selectedOwner": None,
                "publishedOwner": None,
                "preferredOwner": ls.bazel_selections.get(uri),
                "owners": [],
            }
        context = ls.get_context_for_uri(uri)
        position = (
            context.snapshot().bazel_owners.get(uri) if context else None
        )
        return {
            "root": discovery.root,
            "outcome": discovery.outcome,
            "detail": discovery.detail,
            "selectedOwner": discovery.selected,
            "publishedOwner": position.label if position else None,
            "preferredOwner": ls.bazel_selections.get(uri),
            "owners": [
                {
                    "label": owner.target.label,
                    "ruleClass": owner.target.rule_class,
                    "macro": owner.target.macro,
                    "closureSize": len(owner.closure.files)
                    if owner.closure
                    else None,
                    "exclusion": owner.exclusion,
                }
                for owner in discovery.owners
            ],
        }

    @server.feature(SET_BAZEL_OWNER_METHOD)
    def set_bazel_owner(ls, params: BazelOwnerParams) -> bool:
        """Schedule selection and diagnostic reconciliation on the worker.

        Clearing is accepted in every mode so a reset made while another
        source is active cannot resurface once Bazel is chosen again.
        """
        if params.label is not None:
            if ls.get_config_for_uri(params.uri).parse_mode != ParseMode.BAZEL:
                return False
            discovery = ls.bazel_discovery.get(params.uri)
            if discovery is None or not any(
                owner.target.label == params.label
                for owner in discovery.eligible
            ):
                return False
        ls.queue_event("bazel_owner", params.uri, params.label)
        return True

    @server.feature(SCOPE_STATUS_METHOD)
    def scope_status(ls, params: ScopeStatusParams):
        """Return the lightweight status for the active editor."""
        status, _ = _scope_snapshot(ls, params.uri)
        return status

    @server.feature(SCOPE_DETAILS_METHOD)
    def scope_details(ls, params: ScopeStatusParams):
        """Read status and files from the same published parse."""
        status, result = _scope_snapshot(ls, params.uri)
        return {
            "status": status,
            "files": sorted(result.vsm.all_files) if result else [],
        }

    @server.feature(SCOPE_FILES_METHOD)
    def scope_files(ls, params: ScopeStatusParams):
        """Return every file path in *params.uri*'s scope, or ``None`` if
        the uri isn't part of any active scope. On-demand and separate from
        :func:`scope_status` (which fires on every diagnostics change) so
        the lightweight status ping never carries a potentially large file
        list.
        """
        context = ls.get_context_for_uri(params.uri)
        if context is None:
            return None
        return {"files": sorted(context.snapshot().vsm.all_files)}
