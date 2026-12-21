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

"""Bazel workspace integration for the TRLC language server.

Provides :class:`BazelClient` (runs ``bazel query`` to discover TRLC targets)
and :class:`BazelTargetManager` (maps Bazel targets to file sets used by
:class:`~server.scope_strategies.BazelScopeStrategy`).
"""

import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import threading
import xml.etree.ElementTree as ET
from collections.abc import Hashable
from copy import copy
from dataclasses import dataclass, field
from time import monotonic
from typing import (
    TYPE_CHECKING,
    Callable,
    Dict,
    List,
    NoReturn,
    Optional,
    Set,
    Tuple,
)

from lsprotocol.types import MessageType, ShowMessageParams

from .parse_guard import normalize_fs_path
from .server_config import DEFAULT_TRLC_RULE_CLASSES, ServerConfig

LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .server_protocol import ServerProtocol


class BazelUnavailable(Exception):
    """Bazel discovery cannot provide a usable parse scope."""


class BazelWorkspaceNotFoundError(BazelUnavailable):
    """No ``WORKSPACE``/``MODULE.bazel`` found walking up from a folder."""

    def __init__(self, folder_path: str):
        self.folder_path = folder_path
        super().__init__(f"No Bazel workspace found under {folder_path}")


class BazelQueryError(BazelUnavailable):
    """A failed query, including the command, exit code and stderr excerpt."""

    def __init__(
        self,
        reason: str,
        cmd: Optional[List[str]] = None,
        returncode: Optional[int] = None,
        stderr: str = "",
    ):
        self.reason = reason
        self.cmd = list(cmd) if cmd else []
        self.returncode = returncode
        self.stderr = stderr.strip()[:500] if stderr else ""
        detail = reason
        if returncode is not None:
            detail += f" (rc={returncode})"
        if self.cmd:
            detail += f": {' '.join(self.cmd)}"
        if self.stderr:
            detail += f"\nstderr: {self.stderr}"
        super().__init__(detail)


class BazelTargetNotFoundError(BazelUnavailable):
    """The label resolved earlier but is no longer returned by Bazel."""


class BazelTimeoutError(BazelQueryError):
    """The Bazel subprocess exceeded its configured deadline."""


@dataclass(frozen=True)
class _QueryFailure:
    """A cached failure detached from the query's original traceback."""

    error: BaseException
    retry_at: float
    retry_delay: float

    @classmethod
    def capture(
        cls, error: BaseException, previous: Optional["_QueryFailure"]
    ) -> "_QueryFailure":
        """Save the failure and calculate its next eligible retry time."""
        saved = copy(error)
        saved.args = error.args  # Custom constructors may format their args.
        if not _is_bazel_error_retryable(error):
            return cls(saved, float("inf"), 0)
        delay = min(60, previous.retry_delay * 2) if previous else 1
        return cls(saved, monotonic() + delay, delay)

    def can_retry(self) -> bool:
        """Return whether the backoff deadline has elapsed."""
        return monotonic() >= self.retry_at

    def reraise(self) -> NoReturn:
        """Raise a new instance so readers don't mutate the cached exception."""
        error = copy(self.error)
        error.args = self.error.args
        raise error


@dataclass(frozen=True)
class BazelQueryResult:
    """Bazel XML and the error text, if only partial results are usable."""

    xml: str
    partial_error: Optional[str] = None

    @property
    def warning(self) -> Optional[str]:
        """Describe partial results without treating them as a clean query."""
        if self.partial_error is None:
            return None
        return (
            f"Bazel query returned partial results (exit code 3): "
            f"{self.partial_error[:500]}"
        )


@dataclass(frozen=True)
class BazelTargetClosure:
    """Parse sources returned by a target's dependency query."""

    files: List[str]
    warning: Optional[str] = None


@dataclass
class BazelTarget:
    """Represents a Bazel target that owns TRLC/RSL files."""

    label: str  # e.g. "//score/path/req:feature_requirements"
    package: str  # e.g. "score/path/req"
    name: str  # e.g. "feature_requirements"
    rule_class: str  # e.g. "_trlc_requirement"
    srcs: List[str] = field(default_factory=list)  # file labels in srcs
    deps: List[str] = field(default_factory=list)  # dep target labels
    specs: List[str] = field(default_factory=list)  # spec target labels


@dataclass
class BazelTargetFiles:
    """A Bazel target plus its resolved parse-relevant file set."""

    target: BazelTarget
    # Absolute paths to all files needed to parse this target
    absolute_srcs: List[str]


#: POSIX only (see _run_bazel) - Windows native launchers need PYTHONPATH.
_PYTHON_ENV_VARS_TO_STRIP = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONSAFEPATH",
    "PYTHONNOUSERSITE",
    "__PYVENV_LAUNCHER__",
)


class BazelClient:
    """Thin Bazel client using a single XML query to discover TRLC targets."""

    #: Fallback subprocess timeout (seconds) when no *query_timeout_seconds*
    #: is passed in — kept for callers/tests that construct a BazelClient
    #: directly without a ServerConfig. See ServerConfig.bazel_query_timeout_seconds
    #: for why the real default is well above a typical warm-server query.
    DEFAULT_QUERY_TIMEOUT_SECONDS = 180

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def __init__(
        self,
        workspace_root: str,
        bazel_executable: str = "bazel",
        rule_classes: Optional[List[str]] = None,
        use_shared_server: bool = False,
        query_timeout_seconds: int = DEFAULT_QUERY_TIMEOUT_SECONDS,
    ):
        self.workspace_root = os.path.abspath(workspace_root)
        self.bazel_executable = bazel_executable
        self.rule_classes = rule_classes or list(DEFAULT_TRLC_RULE_CLASSES)
        self.use_shared_server = use_shared_server
        self.query_timeout_seconds = query_timeout_seconds
        self._discovery: Optional[Tuple[List[BazelTarget], Optional[str]]] = (
            None
        )
        self._query_lock = threading.Lock()

    @property
    def _query_output_base(self) -> Optional[str]:
        """Dedicated Bazel output base for LSP queries."""
        if self.use_shared_server:
            return None
        ws_hash = hashlib.md5(self.workspace_root.encode()).hexdigest()
        base = os.path.join(tempfile.gettempdir(), f"trlc_lsp_{ws_hash}")
        return base

    @staticmethod
    def find_bazel_workspace(
        file_path: str, workspace_folder: Optional[str] = None
    ) -> Optional[str]:
        """Prefer the editor folder's enclosing root over a nested module."""
        if workspace_folder:
            outer = BazelClient.find_bazel_workspace(workspace_folder)
            if outer is not None:
                return outer

        boundary = (
            os.path.abspath(workspace_folder) if workspace_folder else None
        )
        current = os.path.abspath(file_path)
        outer = None
        while current != boundary:
            if BazelClient._is_dir_bazel_workspace(current):
                if boundary is None:
                    return current
                outer = current
            parent = os.path.dirname(current)
            if parent == current:  # filesystem root
                break
            current = parent
        return outer

    def is_bazel_workspace(self) -> bool:
        """Return True if workspace_root contains Bazel workspace markers."""
        return self._is_dir_bazel_workspace(self.workspace_root)

    @staticmethod
    def _is_dir_bazel_workspace(dir_path: str) -> bool:
        if not os.path.isdir(dir_path):
            return False
        for marker in (
            "WORKSPACE",
            "WORKSPACE.bazel",
            "MODULE.bazel",
            "REPO.bazel",
        ):
            if os.path.exists(os.path.join(dir_path, marker)):
                return True
        return False

    def label_to_abs_path(
        self, label: str, workspace_root: str = None
    ) -> Optional[str]:
        """Convert Bazel file label to absolute filesystem path.

        Returns ``None`` for labels that don't start with ``//`` or that would
        resolve outside *workspace_root* (path-traversal guard: labels come
        from ``bazel query`` output over the user's BUILD files, but a crafted
        or buggy label must never escape the workspace root).
        """
        root = workspace_root or self.workspace_root
        if not label.startswith("//"):
            return None
        rest = label[2:]
        if ":" in rest:
            package, name = rest.split(":", 1)
        else:
            parts = rest.rsplit("/", 1)
            package = parts[0] if len(parts) > 1 else ""
            name = parts[-1]
        # Reject traversal segments before joining.
        if ".." in package.split("/") or ".." in name.split("/"):
            LOGGER.debug("Rejecting label with traversal segment: %s", label)
            return None
        candidate = os.path.realpath(os.path.join(root, package, name))
        root_real = os.path.realpath(root)
        if os.path.commonpath([candidate, root_real]) != root_real:
            LOGGER.debug("Rejecting label escaping workspace: %s", label)
            return None
        return candidate

    def find_trlc_targets(self) -> List[BazelTarget]:
        """Return all TRLC Bazel targets; cached after first call."""
        with self._query_lock:
            if self._discovery is not None:
                return list(self._discovery[0])

            rule_pattern = "|".join(sorted(self.rule_classes))
            # Raises BazelQueryError on failure; an empty (but successful)
            # query result is a valid "no targets" answer, not an error.
            result = self._run_bazel_query_xml(
                f'kind("{rule_pattern}", //...)'
            )
            targets = (
                _parse_xml_targets(result.xml, self.rule_classes)
                if result.xml
                else []
            )
            self._discovery = (targets, result.warning)
            LOGGER.info(
                "Bazel discovery returned %d TRLC targets", len(targets)
            )
            return list(targets)

    @property
    def discovery_warning(self) -> Optional[str]:
        """Warning from the cached discovery, if it was partial."""
        with self._query_lock:
            return self._discovery[1] if self._discovery is not None else None

    def clear_cache(self):
        """Discard cached target list so next call re-queries."""
        with self._query_lock:
            self._discovery = None

    def run_deps_query_xml(self, label: str) -> BazelQueryResult:
        """Query a target's dependencies, including external repositories."""
        return self._run_bazel_query_xml(f'deps("{label}")')

    def _run_bazel_query_xml(self, query: str) -> BazelQueryResult:
        """Run a Bazel query with XML output and keep-going enabled."""
        cmd = [
            self.bazel_executable,
            "query",
            query,
            "--output=xml",
            "--noshow_progress",
            "--keep_going",
        ]
        if self._query_output_base:
            cmd.insert(1, f"--output_base={self._query_output_base}")
        return self._run_bazel(cmd)

    def _run_bazel(self, cmd: List[str]) -> BazelQueryResult:
        """Execute cmd and preserve whether its XML is partial.

        Raises :class:`BazelQueryError` on any failure (timeout, missing
        executable, OS error, non-tolerated exit code) so callers can tell
        a broken Bazel apart from a query that legitimately found nothing.
        """
        env = os.environ.copy()
        if sys.platform != "win32":
            for var in _PYTHON_ENV_VARS_TO_STRIP:
                env.pop(var, None)
        try:
            result = subprocess.run(
                cmd,
                cwd=self.workspace_root,
                capture_output=True,
                text=True,
                timeout=self.query_timeout_seconds,
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired as e:
            raise BazelTimeoutError(
                f"Bazel command timed out ({self.query_timeout_seconds} s)",
                cmd=cmd,
            ) from e
        except FileNotFoundError as e:
            raise BazelQueryError(
                f"Bazel executable not found: {self.bazel_executable}",
                cmd=cmd,
            ) from e
        except OSError as e:
            raise BazelQueryError(
                f"Bazel command OS error: {e}", cmd=cmd
            ) from e
        # rc=3 is "partial success" under --keep_going; its stdout is usable.
        if result.returncode not in (0, 3):
            raise BazelQueryError(
                "Bazel command failed",
                cmd=cmd,
                returncode=result.returncode,
                stderr=result.stderr,
            )
        partial_error = None
        if result.returncode == 3:
            stderr = result.stderr.strip()
            errors = [
                line
                for line in stderr.splitlines()
                if line.startswith("ERROR:")
            ]
            partial_error = "\n".join(errors) or stderr or "no error text"
        return BazelQueryResult(result.stdout, partial_error)


#: Reject implausibly large `bazel query --output=xml` output before parsing.
#: A real workspace's target graph, even a huge one, is a few MB at most; this
#: is defense-in-depth against a corrupted/adversarial output (e.g. entity
#: expansion / "billion laughs" style blowup) causing unbounded memory use in
#: xml.etree, without adding a defusedxml dependency (which would need a
#: Bazel pip-lock regen this change can't perform).
_MAX_XML_BYTES = 64 * 1024 * 1024


def _query_xml_root(xml_text: str) -> ET.Element:
    if len(xml_text) > _MAX_XML_BYTES:
        raise BazelQueryError(
            f"Bazel query XML output is too large ({len(xml_text)} bytes)"
        )
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise BazelQueryError(f"Invalid Bazel query XML: {e}") from e
    if root.tag not in ("query", "query_result"):
        raise BazelQueryError(f"Invalid Bazel query XML root: {root.tag}")
    return root


def _parse_xml_targets(
    xml_text: str, rule_classes: List[str]
) -> List[BazelTarget]:
    """Parse bazel query --output=xml into BazelTarget list."""
    root = _query_xml_root(xml_text)
    allowed = frozenset(rule_classes)
    targets = []
    for rule_elem in root.findall("rule"):
        rule_class = rule_elem.get("class", "")
        label = rule_elem.get("name", "")
        if not label or rule_class not in allowed:
            continue

        rest = label.lstrip("/")
        if ":" in rest:
            package, name = rest.split(":", 1)
        else:
            package, name = rest, rest.split("/")[-1]

        srcs = _list_attr_from_elem(rule_elem, "srcs")
        deps = _list_attr_from_elem(rule_elem, "deps")
        specs = _list_attr_from_elem(rule_elem, "spec")

        targets.append(
            BazelTarget(
                label=label,
                package=package,
                name=name,
                rule_class=rule_class,
                srcs=srcs,
                deps=deps,
                specs=specs,
            )
        )

    return targets


def _parse_xml_closure(
    result: BazelQueryResult, label: str
) -> BazelTargetClosure:
    """Extract absolute ``.trlc``/``.rsl`` file paths from a ``bazel query
    --output=xml`` result's ``<source-file>`` elements.

    Each element's ``location`` attribute is Bazel's own resolved
    ``"<abs path>:<line>:<col>"`` — correct across repository boundaries
    (e.g. landing inside ``external/<repo>+/...``) without this extension
    having to reimplement Bazel's external-repo checkout layout itself.
    """
    root = (
        _query_xml_root(result.xml)
        if result.xml or result.partial_error is None
        else None
    )

    paths: List[str] = []
    for elem in root.findall("source-file") if root is not None else ():
        location = elem.get("location", "")
        # location is "<path>:<line>:<col>"; rsplit from the right so a
        # Windows drive-letter colon (C:\...) is never mistaken for the
        # line/col separator.
        path = location.rsplit(":", 2)[0] if location else ""
        if path.endswith((".trlc", ".rsl")):
            paths.append(path)
    if not paths:
        label_found = root is not None and any(
            node.get("name") == label for node in root
        )
        missing = (
            f"Skipping '{label}': no such target",
            f"Skipping '{label}': no such package",
        )
        if not label_found and (
            result.partial_error is None
            or any(reason in result.partial_error for reason in missing)
        ):
            detail = f"Bazel target no longer exists: {label}"
            if result.warning:
                detail += f"\n{result.warning}"
            raise BazelTargetNotFoundError(detail)
    return BazelTargetClosure(paths, result.warning)


def _list_attr_from_elem(rule_elem: ET.Element, attr_name: str) -> List[str]:
    """Extract list of label values for attr_name from a rule element.

    Filters by attribute value in Python rather than interpolating
    *attr_name* into an XPath predicate, so this is safe even if a future
    caller passes an untrusted name.
    """
    values: List[str] = []
    for lst in rule_elem.findall("list"):
        if lst.get("name") != attr_name:
            continue
        for lbl in lst.findall("label"):
            v = lbl.get("value", "")
            if v:
                values.append(v)
    for single in rule_elem.findall("label"):
        if single.get("name") != attr_name:
            continue
        v = single.get("value", "")
        if v and v not in values:
            values.append(v)
        break
    return values


class BazelTargetManager:
    """Maps Bazel target labels to their resolved parse-relevant file sets.

    ``_lock`` guards the target index. A separate lock serializes dependency
    queries without blocking readers of the index. First-build
    serialization for a *fresh* manager is not this class's job — see
    :meth:`build_targets`.
    """

    def __init__(
        self,
        bazel_client: BazelClient,
        workspace_root: str,
    ):
        self.bazel_client = bazel_client
        self.workspace_root = workspace_root
        self._lock = threading.RLock()
        self._targets: Dict[str, BazelTargetFiles] = {}
        self._file_to_targets: Dict[str, List[str]] = {}
        self._closure_lock = threading.Lock()
        self._closures: Dict[str, BazelTargetClosure | _QueryFailure] = {}

    @property
    def discovery_warning(self) -> Optional[str]:
        """Warning for a partial workspace-wide target query, if any."""
        return self.bazel_client.discovery_warning

    @property
    def targets(self) -> Dict[str, BazelTargetFiles]:
        """Every built target, keyed by label."""
        with self._lock:
            return dict(self._targets)

    @property
    def file_to_targets(self) -> Dict[str, List[str]]:
        """Every known file path, mapped to the target labels that own it."""
        with self._lock:
            return dict(self._file_to_targets)

    def is_bazel_workspace(self) -> bool:
        """Return True if the workspace root contains a Bazel workspace file."""
        return self.bazel_client.is_bazel_workspace()

    def build_targets(self) -> List[BazelTarget]:
        """Discover all TRLC Bazel targets and build the file→target map.

        The cache's single-flight build completes before the manager is
        shared. This lock protects the indexes, not the initial build.
        """
        with self._lock:
            if self._targets:
                return [tf.target for tf in self._targets.values()]

        if not self.bazel_client.is_bazel_workspace():
            LOGGER.debug("Not a Bazel workspace; target build skipped")
            return []

        all_targets: Dict[str, BazelTarget] = {
            t.label: t for t in self.bazel_client.find_trlc_targets()
        }
        targets: Dict[str, BazelTargetFiles] = {}
        file_to_targets: Dict[str, List[str]] = {}

        for label, _target in all_targets.items():
            raw_paths = self._collect_files_for_target(
                label, all_targets, visited=set()
            )
            seen: Set[str] = set()
            unique_srcs: List[str] = []
            for p in raw_paths:
                norm = normalize_fs_path(p)
                if norm not in seen:
                    seen.add(norm)
                    abs_p = os.path.abspath(p)
                    if os.path.exists(abs_p):
                        unique_srcs.append(abs_p)
                    else:
                        LOGGER.debug("Target file missing: %s", abs_p)

            target_files = BazelTargetFiles(
                target=all_targets[label], absolute_srcs=unique_srcs
            )
            targets[label] = target_files

            for src_path in unique_srcs:
                key = normalize_fs_path(src_path)
                file_to_targets.setdefault(key, []).append(label)
                LOGGER.debug("Mapped %s -> target %s", src_path, label)

        with self._lock:
            self._targets = targets
            self._file_to_targets = file_to_targets

        LOGGER.info("Built %d TRLC targets", len(targets))
        return list(all_targets.values())

    def _collect_files_for_target(
        self,
        label: str,
        all_targets: Dict[str, BazelTarget],
        visited: Set[str],
    ) -> List[str]:
        """Recursively collect all file paths needed to parse label."""
        if label in visited:
            return []
        visited.add(label)

        target = all_targets.get(label)
        if target is None:
            # The workspace-wide query doesn't index external targets.
            # This ownership index is best effort; scope discovery will
            # report failures from the owning target's full deps() query.
            try:
                return self.files_for_target(label).files
            except BazelUnavailable:
                return []

        files: List[str] = []

        for src_label in target.srcs:
            path = self.bazel_client.label_to_abs_path(
                src_label, self.workspace_root
            )
            if path:
                files.append(path)

        for spec_label in target.specs:
            spec_target = all_targets.get(spec_label)
            if spec_target:
                for src_label in spec_target.srcs:
                    path = self.bazel_client.label_to_abs_path(
                        src_label, self.workspace_root
                    )
                    if path:
                        files.append(path)
            files.extend(
                self._collect_files_for_target(
                    spec_label, all_targets, visited
                )
            )

        for dep_label in target.deps:
            files.extend(
                self._collect_files_for_target(dep_label, all_targets, visited)
            )

        return files

    def targets_for_file(self, file_path: str) -> List[str]:
        """Return target labels that include file_path."""
        key = normalize_fs_path(file_path)
        with self._lock:
            return list(self._file_to_targets.get(key, []))

    def files_for_target(self, target_label: str) -> BazelTargetClosure:
        """Return every file in *target_label*'s full transitive parse
        closure (srcs + specs + deps, including cross-repository labels).

        Resolved lazily via :meth:`_resolve_target_closure` — only the one
        target actually being discovered pays for a `bazel query deps()`
        call, not every target in the workspace — and memoized per label
        until :meth:`invalidate`.
        """
        with self._closure_lock:
            cached = self._closures.get(target_label)
            if isinstance(cached, BazelTargetClosure):
                return BazelTargetClosure(list(cached.files), cached.warning)
            if cached is not None and not cached.can_retry():
                cached.reraise()
            try:
                closure = self._resolve_target_closure(target_label)
            except BazelUnavailable as error:
                self._closures[target_label] = _QueryFailure.capture(
                    error, cached
                )
                raise
            self._closures[target_label] = closure
            return BazelTargetClosure(list(closure.files), closure.warning)

    def _resolve_target_closure(self, label: str) -> BazelTargetClosure:
        """Resolve parse inputs using Bazel's full dependency graph."""
        return _parse_xml_closure(
            self.bazel_client.run_deps_query_xml(label), label
        )

    def invalidate(self):
        """Clear all cached target information."""
        self.bazel_client.clear_cache()
        with self._lock:
            self._targets = {}
            self._file_to_targets = {}
        with self._closure_lock:
            self._closures.clear()
        LOGGER.info("TRLC target cache invalidated")


def build_target_manager(
    bazel_ws: str, config: "ServerConfig"
) -> BazelTargetManager:
    """Build a :class:`BazelTargetManager` for *bazel_ws* from *config*.

    Constructs the :class:`BazelClient`, runs the initial ``build_targets()``
    (populating the file→target map used by scope resolution), and returns the
    ready manager. Shared by both the language server's ``_resolve_bazel_target``
    and :class:`~server.scope_strategies.BazelScopeStrategy` so they use one
    cached instance (and therefore one ``bazel query``) per workspace.
    """
    client = BazelClient(
        workspace_root=bazel_ws,
        bazel_executable=config.bazel_executable,
        rule_classes=config.bazel_rule_classes,
        use_shared_server=config.bazel_use_shared_server,
        query_timeout_seconds=config.bazel_query_timeout_seconds,
    )
    manager = BazelTargetManager(client, bazel_ws)
    manager.build_targets()
    return manager


def resolve_bazel_manager(
    ls: "ServerProtocol",
    folder_path: str,
    config: ServerConfig,
    workspace_folder: Optional[str] = None,
) -> BazelTargetManager:
    """Single entry point for turning *folder_path* into a built
    :class:`BazelTargetManager`, or raising :class:`BazelUnavailable`.

    Both scope-id resolution (``TrlcLanguageServer._resolve_bazel_target``)
    and file discovery (``BazelScopeStrategy.discover``) go through this
    instead of each independently walking the filesystem for a workspace
    root and calling ``bazel query`` — so a workspace's Bazel state
    (usable or broken) is resolved and cached exactly once, and both
    callers agree on when it's usable.

    Report a changed failure reason for the effective cache key, then
    re-raise. A missing workspace marker is normal in a mixed workspace
    and is re-raised without a popup so callers can use directory mode.
    """
    # find_bazel_workspace is a filesystem walk (no subprocess), but it's
    # still wrapped: a raise here (permissions, etc.) must go through the
    # same single popup + no-fallback path as every other failure kind,
    # not bypass it as a raw, unlabelled exception.
    try:
        bazel_ws = BazelClient.find_bazel_workspace(
            folder_path, workspace_folder
        )
        lookup_error: Optional[BaseException] = None
    except Exception as e:  # pylint: disable=broad-exception-caught  # unified unavailable boundary — see factory() below
        LOGGER.exception("Bazel workspace lookup failed for %s", folder_path)
        bazel_ws = None
        lookup_error = e
    cache_key = (
        bazel_ws or folder_path,
        config.bazel_executable,
        tuple(config.bazel_rule_classes),
        config.bazel_use_shared_server,
        config.bazel_query_timeout_seconds,
    )

    def factory() -> BazelTargetManager:
        if lookup_error is not None:
            raise BazelUnavailable(
                f"Bazel workspace lookup failed: {lookup_error}"
            ) from lookup_error
        if bazel_ws is None:
            raise BazelWorkspaceNotFoundError(folder_path)
        try:
            return build_target_manager(bazel_ws, config)
        except BazelUnavailable:
            raise
        except Exception as e:  # pylint: disable=broad-exception-caught  # Bazel/TRLC may raise anything; unified unavailable boundary
            LOGGER.exception("Bazel target build failed for %s", bazel_ws)
            raise BazelUnavailable(f"Bazel target build failed: {e}") from e

    try:
        return ls.bazel_cache.get_or_build(
            cache_key,
            factory,
            wait_seconds=config.bazel_query_timeout_seconds + 10,
        )
    except BazelWorkspaceNotFoundError:
        # Quiet: see this function's docstring. No popup, no warning log —
        # this is the expected shape for a non-Bazel folder in a mixed
        # workspace, not a broken-Bazel condition.
        raise
    except BazelUnavailable:
        fresh_error = ls.bazel_cache.consume_error_for_warning(cache_key)
        if fresh_error is not None:
            LOGGER.warning(
                "Bazel unavailable for %s: %s", folder_path, fresh_error
            )
            action = (
                "Bazel parsing can retry on the next parse after a delay."
                if _is_bazel_error_retryable(fresh_error)
                else "Bazel parsing unavailable for this workspace until fixed "
                "and reparsed."
            )
            ls.window_show_message(
                ShowMessageParams(
                    type=MessageType.Error,
                    message=f"TRLC: {fresh_error}; {action}",
                )
            )
        raise


def _is_bazel_error_retryable(error: BaseException) -> bool:
    """Retry subprocess deadlines and Bazel external-environment failures."""
    return isinstance(error, BazelTimeoutError) or (
        isinstance(error, BazelQueryError) and error.returncode == 32
    )


# pylint: disable-next=too-few-public-methods  # data-only slot, not a service object
class _CacheEntry:
    """One per-workspace slot in :class:`BazelManagerCache`."""

    __slots__ = ("ready", "manager", "failure", "stale")

    def __init__(self):
        self.ready = threading.Event()
        self.manager: Optional[BazelTargetManager] = None
        self.failure: Optional[_QueryFailure] = None
        #: Set by clear() if this entry was still building when clear() ran
        #: (see BazelManagerCache.clear's docstring for why it isn't just
        #: dropped immediately like a finished entry would be).
        self.stale = False


class BazelManagerCache:
    """Single-flight manager cache keyed by root and discovery settings."""

    _DEFAULT_BUILD_WAIT_SECONDS = (
        BazelClient.DEFAULT_QUERY_TIMEOUT_SECONDS + 10
    )

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: Dict[Hashable, _CacheEntry] = {}
        self._reported_errors: Dict[Hashable, str] = {}
        self._scope_warnings: Dict[str, str] = {}

    def update_scope_warning(
        self, scope_id: str, reason: Optional[str]
    ) -> bool:
        """Return true only when a scope enters a different warning state."""
        with self._lock:
            if reason is None:
                self._scope_warnings.pop(scope_id, None)
                return False
            if self._scope_warnings.get(scope_id) == reason:
                return False
            self._scope_warnings[scope_id] = reason
            return True

    def get_or_build(
        self,
        cache_key: Hashable,
        factory: Callable[[], BazelTargetManager],
        wait_seconds: Optional[float] = None,
    ) -> BazelTargetManager:
        """Return the cached manager for *cache_key*, building it via
        *factory* (outside the lock) if this is the first caller.

        *wait_seconds* bounds how long a non-builder caller waits for the
        in-flight build; callers should pass the configured
        ``bazel_query_timeout_seconds`` (plus a small margin) so the waiter
        never gives up before the builder itself would have timed out.
        """
        with self._lock:
            entry = self._entries.get(cache_key)
            previous = (
                entry.failure if entry and entry.ready.is_set() else None
            )
            is_builder = entry is None or (
                previous is not None and previous.can_retry()
            )
            if is_builder:
                entry = _CacheEntry()
                self._entries[cache_key] = entry
        if is_builder:
            try:
                entry.manager = factory()
            except BaseException as e:
                entry.failure = _QueryFailure.capture(e, previous)
                raise
            finally:
                with self._lock:
                    if entry.stale:
                        del self._entries[cache_key]
                    elif entry.failure is None:
                        self._reported_errors.pop(cache_key, None)
                    entry.ready.set()
        elif not entry.ready.wait(
            wait_seconds
            if wait_seconds is not None
            else self._DEFAULT_BUILD_WAIT_SECONDS
        ):
            raise BazelQueryError(
                f"Timed out waiting for the Bazel manager build of {cache_key}"
            )
        if entry.failure is not None:
            entry.failure.reraise()
        return entry.manager

    def consume_error_for_warning(
        self, cache_key: Hashable
    ) -> Optional[BaseException]:
        """Return the cached error if its reason differs from the last report."""
        with self._lock:
            entry = self._entries.get(cache_key)
            if entry is None or entry.failure is None:
                return None
            error = entry.failure.error
            reason = str(error)
            if self._reported_errors.get(cache_key) == reason:
                return None
            self._reported_errors[cache_key] = reason
            return error

    def clear(self, *, reset_scope_warnings: bool = False) -> None:
        """Invalidate discovery; only Parse All resets the warning history.

        A build in flight evicts itself when done so a new caller cannot
        launch a duplicate query while the old one is still running.
        """
        with self._lock:
            still_building = {}
            for cache_key, entry in self._entries.items():
                if entry.ready.is_set():
                    continue
                entry.stale = True
                still_building[cache_key] = entry
            self._entries = still_building
            if reset_scope_warnings:
                self._scope_warnings.clear()
                self._reported_errors.clear()
