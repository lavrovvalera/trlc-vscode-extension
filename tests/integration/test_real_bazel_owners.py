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

"""Opt-in integration fixture that exercises actual Bazel XML queries."""

# pylint: disable=protected-access

import shutil
import subprocess
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from server.bazel import (
    BazelClient,
    BazelTargetManager,
    BazelTargetNotFoundError,
)
from server.bazel_owners import discover_owners
from server.language_server import TrlcLanguageServer
from server.server_config import ParseMode, ServerConfig


def _make_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    fixture = {
        "MODULE.bazel": (
            'module(name = "fixture")\n'
            'bazel_dep(name = "schema", version = "1.0")\n'
            'local_path_override(module_name = "schema", path = "schema")\n'
        ),
        ".bazelversion": "8.7.0\n",
        "BUILD.bazel": """
load(":owners.bzl", "requirements")
requirements(name = "small", srcs = ["nested/item.trlc"])
requirements(name = "large", srcs = ["nested/item.trlc", "extra.trlc", ":generated.trlc"])
filegroup(name = "group", srcs = ["nested/item.trlc"])
genrule(name = "decoy", srcs = ["nested/item.trlc"], outs = ["unused"], cmd = "touch $@")
genrule(name = "generate", outs = ["generated.trlc"], cmd = "touch $@")
""",
        "owners.bzl": """
_private_requirements = rule(
    implementation = lambda ctx: [],
    attrs = {
        "srcs": attr.label_list(allow_files = True),
        "spec": attr.label(allow_files = True),
    },
)

def requirements(name, srcs):
    _private_requirements(name = name, srcs = srcs, spec = "@schema//:types.rsl")
""",
        "nested/MODULE.bazel": 'module(name = "nested")\n',
        "nested/item.trlc": 'package Example\nItem First { text = "OK" }\n',
        "extra.trlc": "package Example\nItem Second { text = 42 }\n",
        "schema/MODULE.bazel": 'module(name = "schema", version = "1.0")\n',
        "schema/BUILD.bazel": 'exports_files(["types.rsl"])\n',
        "schema/types.rsl": "package Example\ntype Item { text String }\n",
    }
    for relative, content in fixture.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return workspace


def test_real_bazel_discovers_private_macro_owner(tmp_path, monkeypatch):
    """Discover owners and external source inputs without building outputs."""
    executable = shutil.which("bazel")
    assert executable, "The real-bazel target requires bazel on PATH"
    workspace = _make_workspace(tmp_path)
    opened = workspace / "nested/item.trlc"
    assert (
        Path(BazelClient.find_bazel_workspace(str(opened), str(workspace)))
        == workspace
    )
    client = BazelClient(str(workspace), executable)
    output_base = tmp_path / "output"
    monkeypatch.setattr(
        BazelClient, "_query_output_base", property(lambda _: str(output_base))
    )
    queries = []
    run_query = client._run_bazel_query_xml

    def capture(query):
        queries.append(query)
        return run_query(query)

    monkeypatch.setattr(client, "_run_bazel_query_xml", capture)
    try:
        manager = BazelTargetManager(client, str(workspace))
        discovery = _bind_open_file(manager, workspace, opened)
        assert discovery.outcome == "success"
        owners = discovery.owners
        ignored = discover_owners(
            manager,
            str(opened),
            ServerConfig(
                bazel_ignored_owner_classes=("_private_requirements",)
            ),
        )
        assert ignored.outcome == "excludedOwners"
        assert not ignored.eligible
        assert [owner.target.label for owner in owners] == [
            "//:small",
            "//:large",
            "//:decoy",
            "//:group",
        ]
        assert owners[0].target.macro == "requirements"
        assert owners[0].target.rule_class == "_private_requirements"
        assert {Path(path).name for path in owners[0].closure.files} == {
            "item.trlc",
            "types.rsl",
        }
        assert {Path(path).name for path in owners[1].closure.files} == {
            "item.trlc",
            "types.rsl",
            "extra.trlc",
        }
        assert all(
            owner.exclusion == "Generic Bazel rule class"
            for owner in owners[2:]
        )
        assert queries[0] == 'same_pkg_direct_rdeps("//:nested/item.trlc")'
        assert set(queries[1:]) == {'deps("//:small")', 'deps("//:large")'}
        assert len(queries) == 3
        _assert_deleted_owner(manager, workspace)
    finally:
        subprocess.run(
            [executable, f"--output_base={output_base}", "shutdown"],
            cwd=workspace,
            check=True,
            timeout=60,
        )


def _assert_deleted_owner(manager, workspace):
    build = workspace / "BUILD.bazel"
    build.write_text(
        "".join(
            line
            for line in build.read_text(encoding="utf-8").splitlines(True)
            if 'name = "large"' not in line
        ),
        encoding="utf-8",
    )
    manager.invalidate(str(build))
    with pytest.raises(BazelTargetNotFoundError):
        manager.files_for_target("//:large")


def _bind_open_file(manager, workspace, opened):
    config = ServerConfig(parse_mode=ParseMode.BAZEL)
    server = SimpleNamespace(
        workspace=SimpleNamespace(folders={workspace.as_uri(): Mock()}),
        get_config_for_uri=lambda _: config,
        work_done_progress=Mock(),
        bazel_cache=Mock(),
        bazel_discovery={},
        bazel_selections={},
    )
    server._resolve_bazel_target = partial(
        TrlcLanguageServer._resolve_bazel_target, server
    )
    server._report_bazel_discovery = partial(
        TrlcLanguageServer._report_bazel_discovery, server
    )
    uri = opened.as_uri()
    with patch(
        "server.language_server.resolve_bazel_manager", return_value=manager
    ):
        assert TrlcLanguageServer.uri_to_scope_id(server, uri)
    return server.bazel_discovery[uri]
