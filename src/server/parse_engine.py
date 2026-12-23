# *******************************************************************************
# TRLC VSCode Extension
# Copyright (C) 2023 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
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

"""Background parse engine for the TRLC language server.

:class:`ParseEngine` owns the debounce thread, the event queue, and the
full TRLC parse + diagnostic publish cycle. Per-scope state (contexts,
config) lives on :class:`~server.context_store.ContextStore`
(``ls.store``); this class only holds its own private queue/debounce
bookkeeping.
"""

import collections
import logging
import threading
import time
from collections.abc import Iterable
from functools import partial
from typing import TYPE_CHECKING, Callable

from lsprotocol.types import (
    LogMessageParams,
    MessageType,
    PublishDiagnosticsParams,
)

from .bazel import BazelUnavailable
from .message_handler import Vscode_Message_Handler
from .parse_context import ParseContext, ParseResult
from .scope_strategies import BazelScopeStrategy, get_scope_strategy
from .server_config import ParseMode
from .source_manager import Vscode_Source_Manager
from .token_utils import path_from_uri, uri_from_file

if TYPE_CHECKING:
    from .server_protocol import ServerProtocol

LOGGER = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 0.3
#: Upper bound for stop()'s join(); a hung worker logs a warning rather than
#: blocking process exit forever.
_STOP_JOIN_TIMEOUT_SECONDS = 5.0


def _diagnostics_changed(prev: list, current: list) -> bool:
    """Return ``True`` if *prev* and *current* differ in any user-visible way.

    Comparison is order-independent (set-based) so re-ordering between parse
    runs does not cause spurious re-publishes.
    """

    def _key(d):
        return (
            d.message,
            d.range.start.line,
            d.range.start.character,
            d.severity,
        )

    return {_key(d) for d in prev} != {_key(d) for d in current}


def _log_refresh_failure(future) -> None:
    """Log a client error reply to ``workspace/semanticTokens/refresh``."""
    if not future.cancelled() and future.exception() is not None:
        LOGGER.debug("Semantic tokens refresh failed: %s", future.exception())


class ParseEngine:  # pylint: disable=too-many-instance-attributes  # one thread + its queue/sync primitives is genuinely this much state
    """Debounce loop + TRLC parse cycle.

    The engine starts a single long-lived daemon thread (``start()``) that
    waits on a :class:`threading.Event`, applies a debounce delay, drains
    the event queue, and then runs the full parse + diagnostic publish cycle.

    Call :meth:`stop` to signal the worker thread to exit cleanly.
    """

    # One param per constructor input, plus the two injectable factories —
    # defaults preserve the exact prior behavior (direct construction);
    # tests can substitute doubles instead of the real VSM/message handler.
    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def __init__(
        self,
        ls: "ServerProtocol",
        debounce_seconds: float = DEBOUNCE_SECONDS,
        sleep_fn: Callable[[float], None] = time.sleep,
        message_handler_factory: Callable[[], Vscode_Message_Handler] = (
            Vscode_Message_Handler
        ),
        vsm_factory: Callable[..., Vscode_Source_Manager] = (
            Vscode_Source_Manager
        ),
    ):
        self._ls = ls
        self._debounce_seconds = debounce_seconds
        # Injectable so tests can drive the debounce loop deterministically
        # (an event-based fake) instead of racing real wall-clock sleeps.
        self._sleep_fn = sleep_fn
        # Injectable so _build_vsm depends on these as abstractions rather
        # than constructing the concrete classes directly; defaults are the
        # real implementations, same as _sleep_fn's own default.
        self._message_handler_factory = message_handler_factory
        self._vsm_factory = vsm_factory

        self._queue: collections.deque = collections.deque()
        self._queue_lock: threading.Lock = threading.Lock()
        self._trigger: threading.Event = threading.Event()
        self._stop: threading.Event = threading.Event()
        self._dirty_uris: set = set()
        self._unbound_bazel_uris: set[str] = set()
        # scope_id -> last successfully-parsed input signature. Lets a scope
        # whose inputs are byte-identical to last cycle skip the expensive
        # re-parse (see _validate_scope). Only written after a successful
        # process()+swap, so a failed parse always retries next cycle.
        self._scope_signatures: dict = {}
        # Set at the end of every drain+validate iteration; tests wait on
        # this instead of sleeping to know a cycle has actually completed.
        self.cycle_complete: threading.Event = threading.Event()
        self._worker: threading.Thread = threading.Thread(
            target=self._run, name="TRLC Parser Thread", daemon=True
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start the background worker thread."""
        self._worker.start()

    def stop(
        self, join: bool = True, timeout: float = _STOP_JOIN_TIMEOUT_SECONDS
    ) -> None:
        """Signal the worker thread to exit, and (by default) wait for it.

        Waiting for the thread avoids the process tearing down mid-publish
        (a killed daemon thread can leave diagnostics half-published or a
        parse cycle half-run). If the worker doesn't exit within *timeout*,
        a warning is logged and this returns anyway — shutdown must not
        hang forever on a stuck worker.
        """
        self._stop.set()
        self._trigger.set()  # wake it up so it notices _stop immediately
        if join and self._worker.is_alive():
            self._worker.join(timeout)
            if self._worker.is_alive():
                LOGGER.warning(
                    "TRLC parser thread did not exit within %.1fs of stop()",
                    timeout,
                )

    def queue_event(self, kind: str, uri=None, content=None) -> None:
        """Enqueue a parse event and wake the worker thread.

        *kind* is one of ``"open"``, ``"change"``, ``"delete"``,
        ``"reparse"``, ``"parse_all"``, or ``"reparse_files"``.
        """
        with self._queue_lock:
            self._queue.appendleft((kind, uri, content))
            self._trigger.set()

    # ------------------------------------------------------------------
    # Worker thread
    # ------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            self._trigger.wait()
            if self._stop.is_set():
                return
            self._trigger.clear()
            # Debounce: let rapid keystrokes settle before parsing.
            while True:
                self._sleep_fn(self._debounce_seconds)
                if self._stop.is_set():
                    return
                if not self._trigger.is_set():
                    break
                self._trigger.clear()
            try:
                self._drain_and_validate()
            except Exception:  # pylint: disable=broad-exception-caught
                # The worker thread must never die: a crash here would
                # silently stop ALL parsing for the rest of the session with
                # no diagnostics and no recovery. Log and keep looping.
                LOGGER.exception("Unhandled error in parse cycle; continuing")
            finally:
                # Signalled every iteration (success or failure) so tests
                # can wait for "a cycle ran" deterministically instead of
                # sleeping and hoping.
                self.cycle_complete.set()

    def _drain_and_validate(self) -> None:
        """Apply editor events and rebind scopes before parsing."""
        while True:
            with self._queue_lock:
                if not self._queue:
                    return
                events = self._queue
                self._queue = collections.deque()

            opened, refresh, removed = self._apply_events(reversed(events))
            if refresh is not None:
                if refresh in ("reparse", "parse_all"):
                    self._ls.bazel_cache.clear(
                        reset_scope_warnings=refresh == "parse_all"
                    )
                files = self._ls.fh.snapshot()
                self._dirty_uris.update(files)
                self._bind_open_files(files, files, removed)
            elif candidates := opened | self._unbound_bazel_uris:
                files = self._ls.fh.snapshot()
                self._bind_open_files(
                    files, (uri for uri in files if uri in candidates), removed
                )
            self.validate(removed)

    def _apply_events(
        self, events: Iterable[tuple[str, str, str]]
    ) -> tuple[set[str], str | None, set[str]]:
        opened = set()
        refresh = None
        removed = set()
        for action, uri, content in events:
            if action in ("open", "change"):
                self._ls.fh.update_files(uri, content)
                if uri:
                    self._dirty_uris.add(uri)
                    if action == "open":
                        opened.add(uri)
            elif action in ("reparse", "parse_all"):
                if refresh != "parse_all":
                    refresh = action
            elif action in ("bazel_build", "bazel_source"):
                if self._invalidate_bazel(action, path_from_uri(uri)):
                    refresh = refresh or action
            elif action == "bazel_owner":
                if content is None:
                    self._ls.bazel_selections.pop(uri, None)
                else:
                    self._ls.bazel_selections[uri] = content
                refresh = refresh or action
            elif action == "delete":
                self._ls.fh.delete_files(uri)
                self._remove_open_file(uri, removed)
                self._dirty_uris.discard(uri)
                opened.discard(uri)
                self._unbound_bazel_uris.discard(uri)
                self._ls.bazel_discovery.pop(uri, None)
        return opened, refresh, removed

    def _invalidate_bazel(self, action: str, path: str) -> bool:
        """Invalidate cached Bazel discovery for a changed BUILD or source
        file; return whether open files need rebinding."""
        if action == "bazel_build":
            self._ls.bazel_cache.invalidate_build(path)
            return True
        return self._ls.bazel_cache.invalidate_source(path)

    def _remove_open_file(self, uri: str, removed: set[str]) -> None:
        store = self._ls.store
        context = store.get_context_for_uri(uri)
        store.remove_file(uri)
        if context is not None and not store.open_file_count(context):
            self._scope_signatures.pop(context.scope_id, None)
            removed.update(context.snapshot().diagnostics)

    def _bind_open_files(
        self, files: dict[str, str], uris: Iterable[str], removed: set[str]
    ) -> None:
        ls = self._ls
        for uri in uris:
            old_scope = ls.store.scope_id_for_uri(uri)
            scope_id = ls.uri_to_scope_id(uri)
            if (
                scope_id is None
                and ls.get_config_for_uri(uri).parse_mode == ParseMode.BAZEL
            ):
                self._unbound_bazel_uris.add(uri)
            else:
                self._unbound_bazel_uris.discard(uri)
            if old_scope == scope_id:
                continue
            if old_scope:
                self._remove_open_file(uri, removed)
                removed.add(uri)
            if scope_id:
                self._dirty_uris.add(uri)
                ls.store.add_file(
                    scope_id,
                    uri,
                    files[uri],
                    partial(self._new_context, scope_id, uri),
                )

    def _new_context(self, scope_id: str, uri: str) -> ParseContext:
        _, vsm, config = self._create_vsm(uri)
        return ParseContext(
            scope_id=scope_id,
            result=ParseResult(vsm=vsm),
            parse_mode=config.parse_mode,
        )

    # ------------------------------------------------------------------
    # Parse + publish
    # ------------------------------------------------------------------

    def validate(self, removed: set[str] | None = None) -> None:
        """Parse active scopes, then reconcile diagnostics for removed inputs."""
        contexts_to_validate = self._ls.store.snapshot_contexts()
        removed = removed or set()
        if not contexts_to_validate:
            self._dirty_uris.clear()
            self._publish_removed_diagnostics(removed)
            return

        # Drop signatures for scopes that no longer exist, so a scope_id that
        # is destroyed and later recreated never reuses a stale signature.
        self._scope_signatures = {
            scope_id: sig
            for scope_id, sig in self._scope_signatures.items()
            if scope_id in contexts_to_validate
        }

        # Snapshot dirty set before building diagnostics. No lock: _dirty_uris
        # (like _scope_signatures above) is worker-thread-private — only this
        # thread's _drain_and_validate/validate ever touch it, since
        # LanguageServer deliberately has no main-thread validate() wrapper
        # (see docs/ARCHITECTURE.md, Concurrency). _queue_lock guards only
        # _queue itself (see queue_event/_drain_and_validate).
        dirty_uris = self._dirty_uris.copy()
        self._dirty_uris.clear()

        parsed_any = False
        for scope_id, context in contexts_to_validate.items():
            try:
                parsed_any |= self._validate_scope(
                    scope_id, context, dirty_uris, removed
                )
            except Exception:  # pylint: disable=broad-exception-caught
                # Isolate scopes: a parse failure in one scope must not abort
                # the whole cycle or starve other scopes of diagnostics.
                LOGGER.exception(
                    "Failed to validate scope %s; skipping", scope_id
                )

        self._publish_removed_diagnostics(removed)
        if parsed_any:
            self._request_semantic_tokens_refresh()
        self._ls.window_log_message(
            LogMessageParams(
                type=MessageType.Log, message="TRLC: Diagnostics published"
            )
        )

    def _request_semantic_tokens_refresh(self) -> None:
        """Ask the client to re-request semantic tokens after a new parse.

        Tokens served while a parse was pending come from the lex-only
        fallback; a refresh lets the client replace them with AST-classified
        ones. Only sent when the client advertises
        ``workspace.semanticTokens.refreshSupport``.
        """
        capabilities = getattr(self._ls, "client_capabilities", None)
        workspace = getattr(capabilities, "workspace", None)
        semantic_tokens = getattr(workspace, "semantic_tokens", None)
        if getattr(semantic_tokens, "refresh_support", None) is not True:
            return
        try:
            future = self._ls.workspace_semantic_tokens_refresh(None)
        except Exception:  # pylint: disable=broad-exception-caught
            # A refresh is only a hint; never let it break publishing.
            LOGGER.debug("Semantic tokens refresh not sent", exc_info=True)
            return
        future.add_done_callback(_log_refresh_failure)

    def _publish_removed_diagnostics(self, removed: set[str]) -> None:
        if not removed:
            return
        ls = self._ls
        retained = {}
        for context in ls.store.snapshot_contexts().values():
            for uri, diagnostics in context.snapshot().diagnostics.items():
                if uri in removed:
                    retained.setdefault(uri, diagnostics)
        for uri in removed:
            # A file can disappear from one target but stay in another.
            # Prefer its own open scope's diagnostics if still available.
            owner = ls.store.get_context_for_uri(uri)
            diagnostics = owner.snapshot().diagnostics if owner else None
            ls.text_document_publish_diagnostics(
                PublishDiagnosticsParams(
                    uri=uri,
                    diagnostics=(
                        diagnostics.get(uri, [])
                        if diagnostics is not None
                        else (
                            []
                            if uri in self._unbound_bazel_uris
                            else retained.get(uri, [])
                        )
                    ),
                )
            )

    def _create_vsm(self, sample_uri: str):
        """Create a fresh (message handler, VSM, config) triple for
        *sample_uri*'s current configuration — not yet registered with any
        files. Uses the injected factories rather than constructing the
        concrete classes directly (see :meth:`__init__`)."""
        ls = self._ls
        config = ls.get_config_for_uri(sample_uri)
        vmh = self._message_handler_factory()
        vsm = self._vsm_factory(
            vmh,
            ls.fh,
            ls,
            verify_mode=config.verify_mode,
            exclude_patterns=getattr(config, "exclude_patterns", []),
        )
        return vmh, vsm, config

    def _build_vsm(self, scope_id: str, sample_uri: str):
        """Create a fresh VSM for *scope_id* and run file discovery.

        Returns ``(vmh, vsm, fallback_reason, config)`` with all inputs registered
        but **not** yet parsed — the caller decides whether ``vsm.process()``
        is needed based on the input signature. ``fallback_reason`` is
        whatever :meth:`~server.scope_strategies.ScopeStrategy.discover`
        returned — non-``None`` only when BAZEL mode fell back to a
        different strategy this cycle (see that method's own docstring).

        Returns ``None`` instead when BAZEL mode's discovery hit
        :class:`~server.bazel.BazelUnavailable` (no workspace
        found, or the query failed) — the caller must skip this scope's
        cycle entirely rather than swap in a wrongly-empty parse; see
        :meth:`_validate_scope`.
        """
        ls = self._ls
        vmh, vsm, config = self._create_vsm(sample_uri)
        strategy = get_scope_strategy(config.parse_mode)
        if isinstance(strategy, BazelScopeStrategy):
            discovery = getattr(ls, "bazel_discovery", {}).get(sample_uri)
            if (
                discovery
                and discovery.selected
                == strategy.target_label_from_scope_id(scope_id)
                and (closure := discovery.selected_closure())
            ):
                strategy.register_closure(vsm, ls, closure.files)
                return vmh, vsm, None, config
        scope_root = strategy.scope_root(scope_id, sample_uri)
        try:
            fallback_reason = strategy.discover(
                vsm, scope_root, config, ls, scope_id
            )
        except BazelUnavailable:
            return None
        return vmh, vsm, fallback_reason, config

    # One careful sequential atomic-swap + diagnostic-diff pass; splitting
    # it risks the ordering the comments below call out as load-bearing.
    # pylint: disable-next=too-many-locals
    def _validate_scope(
        self,
        scope_id: str,
        context: ParseContext,
        dirty_uris: set,
        removed: set[str],
    ) -> bool:
        """Validate a single scope and publish its diagnostics.

        Returns ``True`` when a new parse result was published.
        """
        ls = self._ls

        sample_uri = ls.store.sample_uri(context)

        built = self._build_vsm(scope_id, sample_uri)
        if built is None:
            # BAZEL mode's discovery hit BazelUnavailable this cycle (see
            # _build_vsm) — the popup already fired; skip this scope
            # entirely so its previously-published ParseResult (if any)
            # stays live instead of being swapped for an empty one.
            return False
        vmh, vsm, fallback_reason, config = built

        # Reuse the last parse only if both inputs and verification agree.
        signature = (vsm.verify_mode, vsm.compute_input_signature())
        prev_signature = self._scope_signatures.get(scope_id)
        scope_input_uris = {uri_from_file(path) for path in vsm.all_files}
        scope_touched = bool(dirty_uris & scope_input_uris)
        if (
            prev_signature is not None
            and prev_signature == signature
            and not scope_touched
        ):
            return False

        vsm.process()

        new_all_files = {
            key.replace("\\", "/"): value
            for key, value in vsm.all_files.items()
        }

        # URIs parsed in this scope (all receive publishDiagnostics)
        scope_parsed_uris = {uri_from_file(path) for path in new_all_files}

        # Build new diagnostic state for this scope
        new_diagnostic_state: dict = {
            uri: vmh.diagnostics.get(uri, []) for uri in scope_parsed_uris
        }
        new_diagnostic_state.update(vmh.diagnostics)

        # Snapshot previous diagnostics before overwriting, to skip
        # publishing URIs whose diagnostics didn't actually change.
        prev_diagnostic_state = context.snapshot().diagnostics

        # Update context: symbol table + diagnostics as a single wholesale
        # swap (never mutated in place, and published as ONE ParseResult
        # reference rather than two separate field assignments) so handler
        # reads on other threads never observe a half-built vsm or a torn
        # vsm/diagnostics pair. See parse_context.ParseResult.
        context.result = ParseResult(
            vsm=vsm,
            diagnostics=new_diagnostic_state,
            fallback_reason=fallback_reason,
            bazel_owners=self._bazel_owner_positions(context),
            parse_mode=config.parse_mode,
            scope_source_origin=config.scope_source_origin,
        )

        # Record the signature only after a successful process()+swap, so a
        # parse that raised (and was skipped by the per-scope guard) always
        # retries next cycle instead of being wrongly treated as up-to-date.
        self._scope_signatures[scope_id] = signature

        removed.update(
            prev_diagnostic_state.keys() - new_diagnostic_state.keys()
        )

        # Publish every currently-known URI (not just scope_parsed_uris —
        # vmh.diagnostics can carry entries for files that error out before
        # they make it into vsm.all_files) when its diagnostics changed, when
        # it's new (prev is None), or when it was explicitly edited this
        # cycle (dirty_uris) — an unsaved edit that leaves diagnostics
        # unchanged (e.g. close-then-reopen of a clean file) still gets a
        # fresh publish so the client's view can't go stale.
        for uri, diagnostics in new_diagnostic_state.items():
            owner_scope = ls.store.scope_id_for_uri(uri)
            if context.parse_mode == ParseMode.BAZEL and (
                uri in self._unbound_bazel_uris
                or (owner_scope is not None and owner_scope != scope_id)
            ):
                continue
            prev = prev_diagnostic_state.get(uri)
            if (
                prev is None
                or _diagnostics_changed(prev, diagnostics)
                or uri in dirty_uris
            ):
                if owner_scope == scope_id:
                    removed.discard(uri)
                ls.text_document_publish_diagnostics(
                    PublishDiagnosticsParams(uri=uri, diagnostics=diagnostics)
                )
        return True

    def _bazel_owner_positions(self, context: ParseContext):
        if context.parse_mode != ParseMode.BAZEL:
            return {}
        label = BazelScopeStrategy.target_label_from_scope_id(context.scope_id)
        discoveries = self._ls.bazel_discovery
        return {
            uri: position
            for uri in context.open_files
            if (discovery := discoveries.get(uri)) is not None
            and (position := discovery.position()) is not None
            and position.label == label
        }
