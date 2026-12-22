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
"""Unit tests for :mod:`server.bazel`'s manager layer.

Split out from ``test_bazel.py`` (which keeps the lower-level XML parsing /
label-resolution / run-boundary tests): this module covers
``resolve_bazel_manager`` (the single entry point), the negative-result
caching + retry policy, cross-context file collection, and invalidation.
The ``bazel`` binary itself is never invoked — the boundary is stubbed.
"""

# pylint: disable=missing-class-docstring,missing-function-docstring,protected-access

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from server.bazel import (
    BazelClient,
    BazelManagerCache,
    BazelQueryError,
    BazelQueryResult,
    BazelTargetManager,
    BazelTargetNotFoundError,
    BazelTimeoutError,
    BazelUnavailable,
    BazelWorkspaceNotFoundError,
    _is_bazel_error_retryable,
    _parse_xml_closure,
    resolve_bazel_manager,
)
from server.server_config import ServerConfig

from .conftest import patch_build_target_manager_failure


def _ls_stub():
    server = SimpleNamespace(
        bazel_cache=BazelManagerCache(),
        shown_messages=[],
    )
    server.window_show_message = server.shown_messages.append
    return server


class TestResolveBazelManager:
    """`resolve_bazel_manager` — the single entry point both scope-id
    resolution and file discovery go through: one resolution, one popup
    per distinct failure, regardless of how many callers/cycles hit it."""

    def test_success_returns_manager_without_any_popup(self, tmp_path):
        (tmp_path / "WORKSPACE").write_text("")
        ls = _ls_stub()
        fake_manager = object()
        with patch(
            "server.bazel.build_target_manager",
            return_value=fake_manager,
        ):
            result = resolve_bazel_manager(ls, str(tmp_path), ServerConfig())
        assert result is fake_manager
        assert not ls.shown_messages

    def test_no_workspace_raises_without_ever_showing_a_popup(self, tmp_path):
        """A plain, non-Bazel folder (no WORKSPACE/MODULE.bazel marker) is
        an expected outcome in a mixed workspace, not a broken-Bazel
        condition — repeated calls (as discover() makes every parse cycle)
        keep raising BazelWorkspaceNotFoundError so the caller degrades to
        directory-mode parsing, but never show a popup for it."""
        ls = _ls_stub()
        for _ in range(3):
            with pytest.raises(BazelWorkspaceNotFoundError):
                resolve_bazel_manager(ls, str(tmp_path), ServerConfig())
        assert not ls.shown_messages

    @pytest.mark.parametrize(
        "setting,value",
        [
            ("bazel_executable", "bazelisk"),
            ("bazel_rule_classes", ("custom_trlc",)),
            ("bazel_use_shared_server", True),
            ("bazel_query_timeout_seconds", 90),
        ],
    )
    def test_shared_bazel_root_keeps_folder_discovery_settings_separate(
        self, tmp_path, setting, value
    ):
        (tmp_path / "MODULE.bazel").touch()
        ls = _ls_stub()
        first = ServerConfig()
        second = replace(first, **{setting: value})
        with patch(
            "server.bazel.build_target_manager",
            side_effect=[object(), object()],
        ) as build:
            one = resolve_bazel_manager(ls, str(tmp_path / "one"), first)
            two = resolve_bazel_manager(ls, str(tmp_path / "two"), second)
            assert (
                resolve_bazel_manager(ls, str(tmp_path / "one"), first) is one
            )
            assert (
                resolve_bazel_manager(ls, str(tmp_path / "two"), second) is two
            )
        assert one is not two
        assert build.call_count == 2

    def test_query_failure_raises_and_warns_once(self, tmp_path):
        (tmp_path / "WORKSPACE").write_text("")
        ls = _ls_stub()
        with patch_build_target_manager_failure() as mock_build:
            for _ in range(2):
                with pytest.raises(BazelQueryError):
                    resolve_bazel_manager(ls, str(tmp_path), ServerConfig())
        mock_build.assert_called_once()
        assert len(ls.shown_messages) == 1

    def test_unexpected_build_exception_is_wrapped_as_unavailable(
        self, tmp_path
    ):
        (tmp_path / "WORKSPACE").write_text("")
        ls = _ls_stub()
        with patch(
            "server.bazel.build_target_manager",
            side_effect=RuntimeError("boom"),
        ):
            with pytest.raises(BazelUnavailable, match="boom"):
                resolve_bazel_manager(ls, str(tmp_path), ServerConfig())
        assert len(ls.shown_messages) == 1

    def test_workspace_lookup_exception_is_wrapped_as_unavailable(
        self, tmp_path
    ):
        ls = _ls_stub()
        with patch(
            "server.bazel.BazelClient.find_bazel_workspace",
            side_effect=RuntimeError("permission denied"),
        ):
            with pytest.raises(BazelUnavailable, match="permission denied"):
                resolve_bazel_manager(ls, str(tmp_path), ServerConfig())
        assert len(ls.shown_messages) == 1


class TestIsBazelErrorRetryable:
    """Check which query failures qualify for an automatic retry."""

    def test_workspace_not_found_is_not_retryable(self):
        """ "No Bazel workspace here" is a stable fact about the folder,
        not a condition that clears up between parse cycles."""
        assert not _is_bazel_error_retryable(
            BazelWorkspaceNotFoundError("/ws")
        )

    def test_timeout_is_retryable(self):
        assert _is_bazel_error_retryable(
            BazelTimeoutError("Bazel command timed out (180 s)")
        )

    def test_missing_executable_needs_explicit_refresh(self):
        assert not _is_bazel_error_retryable(
            BazelQueryError("Bazel executable not found")
        )

    def test_external_environment_failure_is_retryable(self):
        assert _is_bazel_error_retryable(
            BazelQueryError("Bazel command failed", returncode=32)
        )

    def test_other_returncode_is_not_retryable(self):
        """A real query/BUILD-file/config failure (e.g. rc=1) won't fix
        itself on the next cycle."""
        assert not _is_bazel_error_retryable(
            BazelQueryError("Bazel command failed", returncode=1)
        )

    def test_non_bazel_query_error_is_not_retryable(self):
        assert not _is_bazel_error_retryable(RuntimeError("boom"))


@pytest.mark.parametrize("query_kind", ["discovery", "deps"])
def test_timeouts_retry_at_exponential_intervals_and_recover(
    tmp_path, query_kind
):
    now = 0.0
    (tmp_path / "MODULE.bazel").touch()
    client = BazelClient(str(tmp_path))
    manager = BazelTargetManager(client, str(tmp_path))
    if query_kind == "discovery":
        xml = "<query/>"
        (tmp_path / "BUILD.bazel").touch()

        def load():
            return manager.direct_owners(str(tmp_path / "file.trlc"))
    else:
        xml = '<query><rule name="//pkg:a"/></query>'

        def load():
            return manager.files_for_target("//pkg:a")

    with (
        patch("server.bazel.monotonic", side_effect=lambda: now),
        patch.object(
            client,
            "_run_bazel_query_xml",
            side_effect=[
                *(
                    BazelTimeoutError("Bazel command timed out")
                    for _ in range(4)
                ),
                BazelQueryResult(xml),
            ],
        ) as query,
    ):
        for now, expected_calls in (
            (0, 1),
            (0.9, 1),
            (1, 2),
            (2.9, 2),
            (3, 3),
            (6.9, 3),
            (7, 4),
            (14.9, 4),
        ):
            with pytest.raises(BazelTimeoutError):
                load()
            assert query.call_count == expected_calls
        now = 15
        first = load()
        assert load() == first
        assert query.call_count == 5


def test_build_invalidation_keeps_unrelated_caches(tmp_path):
    client = BazelClient(str(tmp_path))
    manager = BazelTargetManager(client, str(tmp_path))
    for package in ("own", "dependency", "unrelated"):
        path = tmp_path / package
        path.mkdir()
        (path / "BUILD.bazel").touch()
    paths = [
        str(tmp_path / pkg / "a.trlc")
        for pkg in ("own", "dependency", "unrelated")
    ]
    with (
        patch.object(
            client, "direct_owners", return_value=([], None)
        ) as owners,
        patch.object(
            client,
            "run_deps_query_xml",
            side_effect=lambda label: BazelQueryResult(
                f'<query><rule name="{label}"/>'
                + (
                    '<rule name="//dependency:schema"/>'
                    if label == "//own:a"
                    else ""
                )
                + "</query>"
            ),
        ) as deps,
    ):
        for path in paths:
            manager.direct_owners(path)
        for label in ("//own:a", "//unrelated:a"):
            manager.files_for_target(label)
        manager.invalidate(str(tmp_path / "dependency/BUILD.bazel"))
        for path in paths:
            manager.direct_owners(path)
        for label in ("//own:a", "//unrelated:a"):
            manager.files_for_target(label)
        assert [call.args[0] for call in owners.call_args_list] == [
            "//own:a.trlc",
            "//dependency:a.trlc",
            "//unrelated:a.trlc",
            "//dependency:a.trlc",
        ]
        assert [call.args[0] for call in deps.call_args_list] == [
            "//own:a",
            "//unrelated:a",
            "//own:a",
        ]


def test_created_source_invalidates_cached_closures_of_its_package(tmp_path):
    """A glob() owner's closure gains a newly created file only after its
    package is invalidated; other packages keep their cached results."""
    client = BazelClient(str(tmp_path))
    manager = BazelTargetManager(client, str(tmp_path))
    for package in ("own", "own/sub", "unrelated"):
        (tmp_path / package).mkdir(parents=True, exist_ok=True)
    (tmp_path / "own/BUILD.bazel").touch()
    (tmp_path / "unrelated/BUILD.bazel").touch()
    with patch.object(
        client,
        "run_deps_query_xml",
        side_effect=lambda label: BazelQueryResult(
            f'<query><rule name="{label}"/></query>'
        ),
    ) as deps:
        for label in ("//own:a", "//unrelated:a"):
            manager.files_for_target(label)
        manager.invalidate_source(str(tmp_path / "own/sub/new.trlc"))
        for label in ("//own:a", "//unrelated:a"):
            manager.files_for_target(label)
    assert [call.args[0] for call in deps.call_args_list] == [
        "//own:a",
        "//unrelated:a",
        "//own:a",
    ]


def test_invalidated_inflight_closure_is_never_returned(tmp_path):
    client = BazelClient(str(tmp_path))
    manager = BazelTargetManager(client, str(tmp_path))
    entered = Event()
    release = Event()
    label = "//owner:requirements"
    count = 0

    def query(_label):
        nonlocal count
        count += 1
        name = "new.rsl"
        if count == 1:
            name = "old.rsl"
            entered.set()
            assert release.wait(5)
        return BazelQueryResult(
            f'<query><rule name="{label}"/>'
            f'<source-file name="//dependency:{name}" location="{tmp_path / name}:1:1"/>'
            "</query>"
        )

    with (
        patch.object(client, "run_deps_query_xml", side_effect=query),
        ThreadPoolExecutor() as pool,
    ):
        first = pool.submit(manager.files_for_target, label)
        assert entered.wait(5)
        second = pool.submit(manager.files_for_target, label)
        manager.invalidate(str(tmp_path / "dependency/BUILD.bazel"))
        release.set()
        assert first.result(timeout=5).files == [str(tmp_path / "new.rsl")]
        assert second.result(timeout=5) == first.result()
        assert count == 2


class TestParseXmlSourceFiles:
    """`_parse_xml_closure` — the `<source-file location="...">`
    extraction `files_for_target` relies on for its `deps()`-based
    closure, including a location string pointing outside the workspace
    root (an external Bzlmod repo's checkout) that `label_to_abs_path`'s
    traversal guard would have rejected."""

    def test_extracts_trlc_and_rsl_paths(self, tmp_path):
        trlc = tmp_path / "pkg" / "a.trlc"
        rsl = tmp_path / "pkg" / "a.rsl"
        xml = f"""<?xml version="1.0"?>
<query_result>
  <rule name="//pkg:a"/>
  <source-file name="//pkg:a.trlc" location="{trlc}:1:1"/>
  <source-file name="//pkg:a.rsl" location="{rsl}:1:1"/>
</query_result>
"""
        assert _parse_xml_closure(BazelQueryResult(xml), "//pkg:a").files == [
            str(trlc),
            str(rsl),
        ]

    def test_filters_out_non_trlc_files(self, tmp_path):
        """A target's transitive deps() closure also includes build-tool
        files (.py, .yaml, bootstrap templates, ...) — confirmed live
        against a real repo; only .trlc/.rsl are parse-relevant."""
        trlc = tmp_path / "pkg" / "a.trlc"
        renderer = tmp_path / "tool" / "renderer.py"
        config = tmp_path / "cfg" / "x.yaml"
        xml = f"""<?xml version="1.0"?>
<query_result>
  <rule name="//pkg:a"/>
  <source-file name="//pkg:a.trlc" location="{trlc}:1:1"/>
  <source-file name="//tool:renderer.py" location="{renderer}:1:1"/>
  <source-file name="//cfg:x.yaml" location="{config}:1:1"/>
</query_result>
"""
        assert _parse_xml_closure(BazelQueryResult(xml), "//pkg:a").files == [
            str(trlc)
        ]

    def test_resolves_a_cross_repo_location_outside_the_workspace_root(
        self, tmp_path
    ):
        """Bazel's own `location` for an external-repo file lands under its
        real checkout (e.g. `.../external/<repo>+/...`), nowhere near the
        main repo's workspace_root — unlike `label_to_abs_path`, this
        extraction has no traversal guard rejecting it, since Bazel already
        resolved the real path itself."""
        schema = tmp_path / "cache" / "external" / "schema+" / "model.rsl"
        xml = f"""<?xml version="1.0"?>
<query_result>
  <rule name="//pkg:a"/>
  <source-file name="@schema//:model.rsl" location="{schema}:1:1"/>
</query_result>
"""
        assert _parse_xml_closure(BazelQueryResult(xml), "//pkg:a").files == [
            str(schema)
        ]

    def test_active_target_without_trlc_sources_is_not_missing(self):
        xml = '<query><rule name="//pkg:a"/></query>'
        assert not _parse_xml_closure(BazelQueryResult(xml), "//pkg:a").files

    def test_malformed_xml_is_not_treated_as_no_files(self):
        with pytest.raises(BazelQueryError, match="Invalid Bazel"):
            _parse_xml_closure(BazelQueryResult("<not><valid"), "//pkg:a")

    def test_empty_partial_query_does_not_claim_a_target_disappeared(self):
        result = BazelQueryResult("<query/>", "ERROR: error loading package")
        closure = _parse_xml_closure(result, "//pkg:a")
        assert not closure.files
        assert "error loading package" in closure.warning

    @pytest.mark.parametrize("xml", ["", "<query/>"])
    def test_reports_missing_label_after_long_partial_error(self, xml):
        result = BazelQueryResult(
            xml,
            f"ERROR: {'x' * 600}\nERROR: Skipping '//pkg:a': no such target",
        )
        with pytest.raises(BazelTargetNotFoundError, match="no longer exists"):
            _parse_xml_closure(result, "//pkg:a")


class TestGetFilesForContextClosure:
    """`BazelTargetManager.files_for_target` — the new lazy,
    `deps()`-based closure resolution (round 2), replacing the old
    `_contexts`/`absolute_srcs` lookup that couldn't see cross-repo labels.
    """

    @pytest.fixture
    def deps_query(self, tmp_path):
        source = tmp_path / "ws" / "pkg" / "a.trlc"
        schema = tmp_path / "cache" / "external" / "schema+" / "model.rsl"

        def result(query):
            label = query.removeprefix('deps("').removesuffix('")')
            return BazelQueryResult(f"""<?xml version="1.0"?>
<query_result>
  <rule name="{label}"/>
  <source-file name="//pkg:a.trlc" location="{source}:1:1"/>
  <source-file name="@schema//:model.rsl" location="{schema}:1:1"/>
</query_result>
""")

        with patch.object(
            BazelClient, "_run_bazel_query_xml", side_effect=result
        ) as query:
            yield query, [str(source), str(schema)]

    def _manager(self, tmp_path):
        workspace = tmp_path / "ws"
        client = BazelClient(workspace_root=str(workspace))
        return BazelTargetManager(client, str(workspace))

    def test_resolves_via_a_deps_query_not_the_kind_query(
        self, tmp_path, deps_query
    ):
        """Confirms files_for_target actually issues `deps("<label>")`
        — not the blanket `kind(pattern, //...)` build_targets() uses —
        which is what lets it cross repository boundaries."""
        query, expected_files = deps_query
        manager = self._manager(tmp_path)
        files = manager.files_for_target("//pkg:requirements").files
        query.assert_called_once_with('deps("//pkg:requirements")')
        assert files == expected_files

    def test_memoizes_per_label_across_repeated_calls(
        self, tmp_path, deps_query
    ):
        """A second call for the same label must not re-spawn `bazel
        query` — closure resolution is one subprocess per label, not per
        parse cycle."""
        query, _ = deps_query
        manager = self._manager(tmp_path)
        manager.files_for_target("//pkg:requirements")
        manager.files_for_target("//pkg:requirements")
        query.assert_called_once()

    def test_different_labels_are_resolved_independently(
        self, tmp_path, deps_query
    ):
        query, _ = deps_query
        manager = self._manager(tmp_path)
        manager.files_for_target("//pkg:a")
        manager.files_for_target("//pkg:b")
        assert [call.args[0] for call in query.call_args_list] == [
            'deps("//pkg:a")',
            'deps("//pkg:b")',
        ]

    def test_invalidate_clears_the_memoized_closure_cache(
        self, tmp_path, deps_query
    ):
        query, _ = deps_query
        manager = self._manager(tmp_path)
        manager.files_for_target("//pkg:requirements")
        manager.invalidate()
        manager.files_for_target("//pkg:requirements")
        assert query.call_count == 2

    @pytest.mark.parametrize(
        "error", [None, "ERROR: Skipping '//pkg:nothing': no such target"]
    )
    def test_empty_deps_result_for_removed_target_names_the_target(
        self, tmp_path, error
    ):
        manager = self._manager(tmp_path)
        with patch.object(
            BazelClient,
            "_run_bazel_query_xml",
            return_value=BazelQueryResult("<query/>", error),
        ):
            with pytest.raises(
                BazelTargetNotFoundError,
                match="Bazel target no longer exists: //pkg:nothing",
            ):
                manager.files_for_target("//pkg:nothing")


def test_canonical_labels_are_invalidated_like_plain_labels(tmp_path):
    """Bazel may print main-repository labels as ``@@//pkg:name``; BUILD
    invalidation must still match them."""
    client = BazelClient(str(tmp_path))
    manager = BazelTargetManager(client, str(tmp_path))
    for package in ("own", "dependency"):
        (tmp_path / package).mkdir()
        (tmp_path / package / "BUILD.bazel").touch()
    with patch.object(
        client,
        "run_deps_query_xml",
        side_effect=lambda label: BazelQueryResult(
            f'<query><rule name="{label}"/>'
            '<rule name="@@//dependency:schema"/></query>'
        ),
    ) as deps:
        for build in ("own", "dependency"):
            manager.files_for_target("@@//own:a")
            manager.invalidate(str(tmp_path / build / "BUILD.bazel"))
        manager.files_for_target("@@//own:a")
    assert deps.call_count == 3
