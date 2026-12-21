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
# useful, but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
# General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with TRLC. If not, see <https://www.gnu.org/licenses/>.
# *******************************************************************************

"""Opt-in integration fixture that exercises actual Bazel XML queries."""

# pylint: disable=protected-access

import shutil
import subprocess
from pathlib import Path

from server.bazel import BazelClient, BazelTargetManager
from server.bazel_owners import discover_owners
from server.server_config import ServerConfig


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
        "nested/item.trlc": "package Example\n",
        "extra.trlc": "package Example\n",
        "schema/MODULE.bazel": 'module(name = "schema", version = "1.0")\n',
        "schema/BUILD.bazel": 'exports_files(["types.rsl"])\n',
        "schema/types.rsl": "package Example\n",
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
        discovery = discover_owners(manager, str(opened), ServerConfig())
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
    finally:
        subprocess.run(
            [executable, f"--output_base={output_base}", "shutdown"],
            cwd=workspace,
            check=True,
            timeout=60,
        )
