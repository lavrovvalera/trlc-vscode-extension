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
"""Fake `bazel` executable standing in for the real binary in
tests/integration/test_bazel_mode.py.

Built as a real py_binary (see the `:fake_bazel` target in tests/BUILD.bazel)
specifically so Windows gets a native launcher exe for it. Two things that
look simpler don't work there: a raw `.py` file has no shebang support on
Windows (`%1 is not a valid Win32 application`), and a `.bat` wrapper gets
silently re-parsed by cmd.exe (Windows' CreateProcess special-cases
`.bat`/`.cmd` by re-invoking them through cmd.exe with the *original*
command line) - whose tokenizer treats the unescaped `(`, `)`, and `|` in a
real `kind(...)` / `deps(...)` query string as grouping/pipe operators,
corrupting the call before this script would ever see it (observed as
bazel.py's subprocess call failing with rc=255, cmd's "was unexpected at
this time" exit code). A genuine PE binary sidesteps this entirely -
CreateProcess hands it argv directly, no shell involved.

Reads its "queried workspace" from the process's own cwd rather than argv
or an env var - BazelClient (src/server/bazel.py) always runs with
cwd=workspace_root, so this needs no extra wiring, and keeps the whole
surface free of anything a shell could reinterpret.
"""

import sys
from pathlib import Path

# Same-package reverse dependencies of example.trlc.
_QUERY_XML = """<?xml version="1.0"?>
<query_result>
  <rule class="feature_requirements" name="//pkg:feature_requirements">
    <list name="srcs">
      <label value="//pkg:example.trlc"/>
    </list>
    <list name="deps">
      <label value="//pkg:base_spec"/>
    </list>
  </rule>
</query_result>
"""

# Canned `bazel query 'deps(...)' --output=xml` result (used by
# files_for_target()'s per-target closure resolution): the same two files
# as source-file elements with resolved locations - proves BazelScopeStrategy
# pulls in the transitive dep's file via the real deps()-query path, not
# just a target's own srcs.
_DEPS_XML = """<?xml version="1.0"?>
<query_result>
  <rule class="feature_requirements" name="//pkg:feature_requirements"/>
  <source-file name="//pkg:example.trlc" location="{example_trlc}:1:1"/>
  <rule class="_trlc_specification" name="//pkg:base_spec"/>
  <source-file name="//pkg:types.rsl" location="{types_rsl}:1:1"/>
</query_result>
"""

#: Marker file (see test_bazel_mode.py's failing_bazel_workspace fixture)
#: whose presence in the queried workspace root makes every query fail,
#: simulating a broken Bazel setup.
FAIL_MARKER_NAME = ".fake_bazel_fail"
QUERY_MARKER_NAME = ".fake_bazel_queried"
SECOND_OWNER = "//pkg:other_requirements"


def main() -> int:
    """Serve one canned query response, or fail if FAIL_MARKER_NAME is present."""
    cwd = Path.cwd()
    (cwd / QUERY_MARKER_NAME).touch()
    if (cwd / FAIL_MARKER_NAME).exists():
        sys.stderr.write(
            "ERROR: no such package 'pkg': BUILD file not found\n"
        )
        return 1

    query = sys.argv[sys.argv.index("query") + 1]
    pkg = cwd / "pkg"
    graph = (pkg / "BUILD.bazel").read_text(encoding="utf-8")
    second = graph == "two owners"
    if query == 'deps("//pkg:feature_requirements")':
        sys.stdout.write(
            _DEPS_XML.format(
                example_trlc=str(pkg / "example.trlc"),
                types_rsl=str(pkg / "types.rsl"),
            )
        )
    elif query == 'same_pkg_direct_rdeps("//pkg:example.trlc")':
        sys.stdout.write(
            _QUERY_XML.replace(
                "</query_result>",
                (
                    f'<rule class="_wrapped" name="{SECOND_OWNER}">'
                    '<string name="generator_function" value="requirements"/>'
                    '<list name="srcs"><label value="//pkg:example.trlc"/>'
                    '<label value="//pkg:extra.trlc"/></list>'
                    "</rule></query_result>"
                ),
            )
            if second
            else _QUERY_XML
        )
    elif query == 'same_pkg_direct_rdeps("//pkg:extra.trlc")' and second:
        sys.stdout.write(
            f'<query><rule class="_wrapped" name="{SECOND_OWNER}">'
            '<list name="srcs"><label value="//pkg:example.trlc"/>'
            '<label value="//pkg:extra.trlc"/></list></rule></query>'
        )
    elif query == f'deps("{SECOND_OWNER}")':
        if not second and graph != "detached owner":
            sys.stdout.write("<query/>")
            sys.stderr.write(
                f"ERROR: Skipping '{SECOND_OWNER}': no such target\n"
            )
            return 3
        sys.stdout.write(
            _DEPS_XML.format(
                example_trlc=str(pkg / "example.trlc"),
                types_rsl=str(pkg / "types.rsl"),
            )
            .replace("//pkg:feature_requirements", SECOND_OWNER)
            .replace(
                "</query_result>",
                f'<source-file name="//pkg:extra.trlc" location="{pkg / "extra.trlc"}:1:1"/>'
                "</query_result>",
            )
        )
    else:
        sys.stderr.write(f"Unexpected query: {query}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
