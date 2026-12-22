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
    Generic,
    List,
    NoReturn,
    Optional,
    TypeVar,
)

from lsprotocol.types import MessageType, ShowMessageParams

from .parse_guard import normalize_fs_path
from .server_config import ServerConfig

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
    packages: frozenset[str] = frozenset()


@dataclass
class BazelTarget:  # pylint: disable=too-many-instance-attributes
    """Represents a Bazel target that owns TRLC/RSL files."""

    label: str  # e.g. "//score/path/req:feature_requirements"
    package: str  # e.g. "score/path/req"
    name: str  # e.g. "feature_requirements"
    rule_class: str  # e.g. "_trlc_requirement"
    srcs: List[str] = field(default_factory=list)  # file labels in srcs
    deps: List[str] = field(default_factory=list)  # dep target labels
    specs: List[str] = field(default_factory=list)  # spec target labels
    macro: Optional[str] = None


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

    DEFAULT_QUERY_TIMEOUT_SECONDS = 180

    # pylint: disable-next=too-many-arguments,too-many-positional-arguments
    def __init__(
        self,
        workspace_root: str,
        bazel_executable: str = "bazel",
        use_shared_server: bool = False,
        query_timeout_seconds: int = DEFAULT_QUERY_TIMEOUT_SECONDS,
    ):
        self.workspace_root = os.path.abspath(workspace_root)
        self.bazel_executable = bazel_executable
        self.use_shared_server = use_shared_server
        self.query_timeout_seconds = query_timeout_seconds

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

    def package_directory(self, path: str) -> Optional[str]:
        """Return the directory of the nearest enclosing BUILD file."""
        root = os.path.abspath(self.workspace_root)
        directory = os.path.dirname(os.path.abspath(path))
        if (
            os.path.splitdrive(root)[0].lower()
            != os.path.splitdrive(directory)[0].lower()
        ):
            return None
        while os.path.normcase(root) == os.path.normcase(
            os.path.commonpath((root, directory))
        ):
            if any(
                os.path.isfile(os.path.join(directory, name))
                for name in ("BUILD.bazel", "BUILD")
            ):
                return directory
            if os.path.normcase(directory) == os.path.normcase(root):
                break
            directory = os.path.dirname(directory)
        return None

    def package_file_label(self, path: str) -> Optional[str]:
        """Return the source label relative to the nearest enclosing BUILD."""
        directory = self.package_directory(path)
        if directory is None:
            return None
        package = os.path.relpath(
            directory, os.path.abspath(self.workspace_root)
        )
        package = "" if package == "." else package.replace(os.sep, "/")
        name = os.path.relpath(os.path.abspath(path), directory)
        return f"//{package}:{name.replace(os.sep, '/')}"

    def direct_owners(
        self, file_label: str
    ) -> tuple[list[BazelTarget], Optional[str]]:
        """Query direct reverse dependencies within the source's package."""
        if '"' in file_label or "\\" in file_label or "\n" in file_label:
            raise BazelQueryError(
                f"Unsupported Bazel source label: {file_label!r}"
            )
        result = self._run_bazel_query_xml(
            f'same_pkg_direct_rdeps("{file_label}")'
        )
        if result.partial_error and _only_missing_source(
            result.partial_error, file_label
        ):
            return [], None
        return (
            _parse_xml_targets(result.xml)
            if result.xml or not result.warning
            else [],
            result.warning,
        )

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


def _only_missing_source(partial_error: str, file_label: str) -> bool:
    """True if every reported error just says *file_label* is not declared.

    Matched on the label (in any main-repository spelling) and the stable
    "no such target" phrase rather than the full message, whose wording
    differs between Bazel versions.
    """
    package_and_name = file_label[2:]
    errors = [line for line in partial_error.splitlines() if line.strip()]
    return bool(errors) and all(
        "no such target" in line
        and any(
            f"'{prefix}{package_and_name}'" in line
            for prefix in ("//", "@//", "@@//")
        )
        for line in errors
    )


def normalize_main_label(label: str) -> str:
    """Spell a main-repository label as ``//pkg:name``, whether Bazel printed
    it as ``//``, ``@//`` or ``@@//``."""
    for prefix in ("@@//", "@//"):
        if label.startswith(prefix):
            return label[len(prefix) - 2 :]
    return label


# Bound memory spent on malformed or unexpectedly large query output.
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
    xml_text: str, rule_classes: Optional[List[str]] = None
) -> List[BazelTarget]:
    """Parse bazel query --output=xml into BazelTarget list."""
    root = _query_xml_root(xml_text)
    allowed = frozenset(rule_classes) if rule_classes is not None else None
    targets = []
    for rule_elem in root.findall("rule"):
        rule_class = rule_elem.get("class", "")
        label = rule_elem.get("name", "")
        if not label or (allowed is not None and rule_class not in allowed):
            continue

        rest = label.lstrip("/")
        if ":" in rest:
            package, name = rest.split(":", 1)
        else:
            package, name = rest, rest.split("/")[-1]

        srcs = _list_attr_from_elem(rule_elem, "srcs")
        deps = _list_attr_from_elem(rule_elem, "deps")
        specs = _list_attr_from_elem(rule_elem, "spec")

        macro = rule_elem.find("string[@name='generator_function']")
        targets.append(
            BazelTarget(
                label=label,
                package=package,
                name=name,
                rule_class=rule_class,
                srcs=srcs,
                deps=deps,
                specs=specs,
                macro=macro.get("value") or None
                if macro is not None
                else None,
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

    paths: Dict[str, str] = {}
    packages = frozenset(
        normalize_main_label(name).split(":", 1)[0]
        for elem in (() if root is None else root)
        if (name := elem.get("name", "")).startswith(("//", "@//", "@@//"))
    )
    for elem in root.findall("source-file") if root is not None else ():
        location = elem.get("location", "")
        # location is "<path>:<line>:<col>"; rsplit from the right so a
        # Windows drive-letter colon (C:\...) is never mistaken for the
        # line/col separator.
        path = location.rsplit(":", 2)[0] if location else ""
        if os.path.isabs(path) and path.endswith((".trlc", ".rsl")):
            paths.setdefault(normalize_fs_path(path), path)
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
    return BazelTargetClosure(list(paths.values()), result.warning, packages)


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


_T = TypeVar("_T")


@dataclass
class _QuerySlot(Generic[_T]):
    ready: threading.Event = field(default_factory=threading.Event)
    result: _T | None = None
    failure: _QueryFailure | None = None
    stale: bool = False


class _QueryCache(Generic[_T]):
    """Single-flight per label, with invalidation that never waits on Bazel."""

    def __init__(self, timeout: float):
        self._lock = threading.Lock()
        self._entries: dict[str, _QuerySlot[_T]] = {}
        self._timeout = timeout

    def get(self, key: str, query: Callable[[], _T]) -> _T:
        """Return the current result, or re-query if invalidated in flight."""
        while True:
            with self._lock:
                slot = self._entries.get(key)
                previous = (
                    slot.failure if slot and slot.ready.is_set() else None
                )
                run = slot is None or (
                    previous is not None and previous.can_retry()
                )
                if run:
                    slot = self._entries[key] = _QuerySlot()
            if run:
                try:
                    slot.result = query()
                except BazelUnavailable as error:
                    slot.failure = _QueryFailure.capture(error, previous)
                finally:
                    with self._lock:
                        if slot.stale or (
                            slot.result is None and slot.failure is None
                        ):
                            slot.stale = True
                            del self._entries[key]
                        slot.ready.set()
            elif not slot.ready.wait(self._timeout):
                raise BazelQueryError(
                    f"Timed out waiting for Bazel query: {key}"
                )
            with self._lock:
                if slot.stale or self._entries.get(key) is not slot:
                    continue
                if slot.failure:
                    slot.failure.reraise()
                assert slot.result is not None
                return slot.result

    def invalidate(self, affected: Callable[[str, _T | None], bool]) -> None:
        """Drop affected entries or mark them stale while their query finishes."""
        with self._lock:
            for key, slot in list(self._entries.items()):
                if affected(key, slot.result if slot.ready.is_set() else None):
                    slot.stale = True
                    if slot.ready.is_set():
                        del self._entries[key]


class BazelTargetManager:
    """Cache direct owners per source label and resolved closures per owner."""

    def __init__(self, bazel_client: BazelClient, workspace_root: str):
        self.bazel_client = bazel_client
        self.workspace_root = workspace_root
        timeout = bazel_client.query_timeout_seconds + 10
        self._owners: _QueryCache[tuple[list[BazelTarget], str | None]] = (
            _QueryCache(timeout)
        )
        self._closures: _QueryCache[BazelTargetClosure] = _QueryCache(timeout)

    def source_label(self, file_path: str) -> str | None:
        """Return *file_path*'s label in its enclosing Bazel package."""
        return self.bazel_client.package_file_label(file_path)

    def direct_owners(
        self, file_path: str
    ) -> tuple[list[BazelTarget], str | None]:
        """Return direct rules and any partial query warning."""
        label = self.source_label(file_path)
        if label is None:
            return [], None
        return self._owners.get(
            label, lambda: self.bazel_client.direct_owners(label)
        )

    def files_for_target(self, target_label: str) -> BazelTargetClosure:
        """Return the owner's transitive parse inputs and query warning."""
        closure = self._closures.get(
            target_label, lambda: self._resolve_target_closure(target_label)
        )
        return BazelTargetClosure(
            list(closure.files), closure.warning, closure.packages
        )

    def _resolve_target_closure(self, label: str) -> BazelTargetClosure:
        """Resolve parse inputs using Bazel's full dependency graph."""
        return _parse_xml_closure(
            self.bazel_client.run_deps_query_xml(label), label
        )

    def invalidate(self, build_path: str | None = None) -> None:
        """Invalidate one package and its dependents, or the entire root."""
        if build_path is None:
            self._owners.invalidate(lambda *_: True)
            self._closures.invalidate(lambda *_: True)
            return
        directory = os.path.dirname(normalize_fs_path(build_path))
        root = normalize_fs_path(self.workspace_root)
        if directory != root and not directory.startswith(
            root.rstrip(os.sep) + os.sep
        ):
            return
        relative = os.path.relpath(directory, root).replace(os.sep, "/")
        package = "//" if relative == "." else f"//{relative}"

        def source_under_package(label: str, _result: object) -> bool:
            owner_pkg, name = label[2:].split(":", 1)
            source = "/".join(filter(None, (owner_pkg, name)))
            return label.split(":", 1)[0] == package or source.startswith(
                package[2:] + "/"
            )

        self._owners.invalidate(source_under_package)
        self._closures.invalidate(
            lambda label, result: (
                normalize_main_label(label).split(":", 1)[0] == package
                or result is None
                or result.warning is not None
                or package in result.packages
                or any(
                    normalize_fs_path(path).startswith(
                        directory.rstrip(os.sep) + os.sep
                    )
                    for path in result.files
                )
            )
        )

    def invalidate_source(self, source_path: str) -> bool:
        """Invalidate the package of a created or deleted source file, whose
        glob-based owners may now list a different set of files. Returns
        whether the file is inside one of this root's packages."""
        directory = self.bazel_client.package_directory(source_path)
        if directory is None:
            return False
        self.invalidate(os.path.join(directory, "BUILD"))
        return True


def build_target_manager(
    bazel_ws: str, config: "ServerConfig"
) -> BazelTargetManager:
    """Build a manager without querying until a file is opened."""
    client = BazelClient(
        workspace_root=bazel_ws,
        bazel_executable=config.bazel_executable,
        use_shared_server=config.bazel_use_shared_server,
        query_timeout_seconds=config.bazel_query_timeout_seconds,
    )
    return BazelTargetManager(client, bazel_ws)


def resolve_bazel_manager(
    ls: "ServerProtocol",
    folder_path: str,
    config: ServerConfig,
    workspace_folder: Optional[str] = None,
) -> BazelTargetManager:
    """Resolve the workspace and report only changed manager failures."""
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
        config.bazel_rule_classes,
        config.bazel_ignored_owner_classes,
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
                    if isinstance(entry.manager, BazelTargetManager):
                        entry.manager.invalidate()
                    continue
                entry.stale = True
                still_building[cache_key] = entry
            self._entries = still_building
            if reset_scope_warnings:
                self._scope_warnings.clear()
                self._reported_errors.clear()

    def invalidate_build(self, path: str) -> None:
        """Invalidate package data in each configuration of its root."""
        self._invalidate_ready(lambda manager: manager.invalidate(path))

    def invalidate_source(self, path: str) -> bool:
        """Invalidate the package containing a created or deleted source.

        Returns whether any cached Bazel discovery covered it, so callers
        outside Bazel mode can skip rebinding every open file.
        """
        return any(
            self._invalidate_ready(
                lambda manager: manager.invalidate_source(path)
            )
        )

    def _invalidate_ready(
        self, invalidate: Callable[[BazelTargetManager], Optional[bool]]
    ) -> List[Optional[bool]]:
        with self._lock:
            return [
                invalidate(entry.manager)
                for entry in self._entries.values()
                if entry.ready.is_set()
                and isinstance(entry.manager, BazelTargetManager)
            ]
