/* -------------------------------------------------------------------------
 * TRLC VSCode Extension
 * Copyright (C) 2025 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
 *
 * This file is part of the TRLC VSCode Extension.
 *
 * The TRLC VSCode Extension is free software: you can redistribute it
 * and/or modify it under the terms of the GNU General Public License
 * as published by the Free Software Foundation, either version 3 of
 * the License, or (at your option) any later version.
 *
 * The TRLC VSCode Extension is distributed in the hope that it will be
 * useful, but WITHOUT ANY WARRANTY; without even the implied warranty
 * of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
 * General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with TRLC. If not, see <https://www.gnu.org/licenses/>.
 * ----------------------------------------------------------------------- */
"use strict";

import * as assert from "assert";
import type { Memento } from "vscode";

import { formatBazelScope, pruneBazelOwners, removeMissingBazelOwner, storeBazelOwner, storedBazelOwners } from "../bazelScope";
import { formatStatusBarDisplay, scopeDetailsEntries, ScopeStatus, toScopeFileItems, type ScopeDetailsItem } from "../statusBarFormat";
import {
    applyScopeSource,
    bazelTargetEntries,
    detectScopeSources,
    localScopeSource,
    scopeConfiguration,
    scopeSourceEntries,
    ScopeSourcePrompt,
} from "../scopeSource";
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "fs";
import { tmpdir } from "os";
import { join } from "path";

function workspaceState(): Memento {
    const values = new Map<string, unknown>();
    function get<T>(key: string): T | undefined;
    function get<T>(key: string, fallback: T): T;
    function get<T>(key: string, fallback?: T): T | undefined {
        return values.has(key) ? values.get(key) as T : fallback;
    }
    return {
        keys: () => [...values.keys()],
        get,
        update: async (key, value) => { values.set(key, value); },
    };
}

describe("scope source configuration", () => {
    it("merges local choice over explicit settings over automatic fallback", () => {
        const defaults = { parseMode: "auto", verify: false, bazel: { executable: "bazel" } };
        const settings = { globalValue: "repo", workspaceFolderValue: "directory" } as const;
        assert.deepStrictEqual(scopeConfiguration(defaults, undefined, undefined), {
            ...defaults, scopeSourceOrigin: "auto",
        });
        assert.deepStrictEqual(scopeConfiguration(defaults, undefined, settings), {
            ...defaults, parseMode: "directory", scopeSourceOrigin: "setting",
        });
        assert.deepStrictEqual(scopeConfiguration(defaults, { mode: "repo", origin: "chosen" }, settings), {
            ...defaults, parseMode: "repo", scopeSourceOrigin: "chosen",
        });
        assert.strictEqual(defaults.parseMode, "auto");
    });

    it("lets a later explicit setting win over earlier Bazel consent", () => {
        const consent = { mode: "bazel", origin: "auto" } as const;
        assert.deepStrictEqual(scopeConfiguration({}, consent, undefined), {
            parseMode: "bazel", scopeSourceOrigin: "auto",
        });
        assert.deepStrictEqual(scopeConfiguration({}, consent, { globalValue: "auto" }), {
            parseMode: "bazel", scopeSourceOrigin: "auto",
        });
        assert.deepStrictEqual(scopeConfiguration({}, consent, { workspaceValue: "repo" }), {
            parseMode: "repo", scopeSourceOrigin: "setting",
        });
    });

    it("detects markers without invoking Bazel or changing any settings", async () => {
        const root = mkdtempSync(join(tmpdir(), "trlc-source-"));
        try {
            const folder = join(root, "project");
            mkdirSync(folder);
            assert.deepStrictEqual(detectScopeSources(folder), []);
            writeFileSync(join(root, "MODULE.bazel"), "");
            const candidates = detectScopeSources(folder);
            assert.deepStrictEqual(candidates, ["bazel"]);
            const state = workspaceState();
            const offer = new ScopeSourcePrompt();
            let prompts = 0;
            assert.strictEqual(await offer.offer(state, folder, candidates, "workspace", async () => {
                assert.fail("Explicit mode should suppress detection prompt");
            }), false);
            const later = async () => { prompts++; return "later" as const; };
            assert.strictEqual(await offer.offer(state, folder, candidates, undefined, later), false);
            assert.strictEqual(await offer.offer(state, folder, candidates, undefined, later), false);
            assert.strictEqual(prompts, 1);
            assert.deepStrictEqual(state.keys(), []);
            assert.strictEqual(scopeConfiguration({}, localScopeSource(state, folder), undefined).parseMode, "auto");
            assert.strictEqual(await new ScopeSourcePrompt().offer(state, folder, candidates, undefined, async () => "bazel"), true);
            assert.deepStrictEqual(localScopeSource(state, folder), { mode: "bazel", origin: "auto" });
            assert.strictEqual(scopeConfiguration({}, localScopeSource(state, folder), undefined).parseMode, "bazel");
            assert.strictEqual(scopeConfiguration({}, localScopeSource(state, root), undefined).parseMode, "auto");
            assert.strictEqual(await new ScopeSourcePrompt().offer(state, folder, candidates, undefined, later), false);
        } finally {
            rmSync(root, { recursive: true });
        }
    });
});

describe("scope source picker", () => {
    const bazel = {
        root: "/ws", outcome: "success" as const, detail: null, selectedOwner: "//pkg:a",
        publishedOwner: "//pkg:a", preferredOwner: null,
        owners: [
            { label: "//pkg:a", ruleClass: "_rule", macro: "reqs", closureSize: 3, exclusion: null },
            { label: "//pkg:b", ruleClass: "doc", macro: null, closureSize: 2, exclusion: null },
            { label: "//pkg:files", ruleClass: "filegroup", macro: null, closureSize: null, exclusion: "Generic" },
        ],
    };
    const labels = (entries: ReturnType<typeof scopeSourceEntries>) =>
        entries.map(entry => "separator" in entry ? `-- ${entry.separator}` : entry.label);

    it("offers Bazel without owners until Bazel is the active source", () => {
        const entries = scopeSourceEntries({
            candidates: ["bazel"], setting: undefined, choice: undefined, bazel: undefined, ownerOverride: undefined,
        });
        assert.deepStrictEqual(labels(entries), [
            "Automatic (recommended)", "-- Bazel targets", "Bazel targets", "-- Other",
            "All TRLC files in this folder", "Files in this directory only", "Open files and their schemas",
            "-- ", "Reset to automatic",
        ]);
        assert.match((entries[0] as { description: string }).description, /Bazel workspace detected/);
    });

    it("lists eligible targets with the default marked and file counts", () => {
        const entries = scopeSourceEntries({
            candidates: ["bazel"], setting: undefined, choice: { mode: "bazel", origin: "auto" }, bazel,
            ownerOverride: undefined,
        }).filter(entry => !("separator" in entry) && entry.action.type === "owner");
        assert.deepStrictEqual(entries.map(entry => "action" in entry && [entry.label, entry.detail, entry.action]), [
            ["//pkg:a", "Default target · Current parsed scope", { type: "owner", label: "//pkg:a" }],
            ["//pkg:b", undefined, { type: "owner", label: "//pkg:b" }],
        ]);
        assert.match((entries[1] as { description: string }).description, /2 parse files/);
    });

    it("offers a target-only picker without mixing in scope source choices", () => {
        const entries = bazelTargetEntries(scopeSourceEntries({
            candidates: ["bazel"], setting: undefined, choice: { mode: "bazel", origin: "auto" }, bazel,
            ownerOverride: undefined,
        }));
        assert.deepStrictEqual(labels(entries), ["-- Bazel targets", "//pkg:a", "//pkg:b"]);
        assert.ok(entries.every(entry => "separator" in entry || entry.action.type === "owner"));
    });

    it("summarizes the scope, then actions, then files, and distinguishes published and pending targets", () => {
        const entries = scopeDetailsEntries({
            status: status({
                parseMode: "bazel", bazelOwner: { index: 1, count: 2, label: "//pkg:a" },
            }),
            files: ["/ws/pkg/model.rsl", "/ws/pkg/item.trlc"],
        }, { ...bazel, selectedOwner: "//pkg:b" }, "/ws", "/ws/pkg");

        assert.deepStrictEqual(
            entries.filter(entry => "separator" in entry),
            [{ separator: "Scope" }, { separator: "Actions" }, { separator: "Files in scope (2)" }],
        );
        const groupStarts = entries.flatMap((entry, index) => "separator" in entry && index > 0 ? [index] : []);
        assert.ok(groupStarts.every(index => {
            const previous = entries[index - 1];
            return !("separator" in previous) && previous.label === "" && !previous.action && !previous.path;
        }));
        const rows = entries.filter((entry): entry is ScopeDetailsItem => !("separator" in entry));
        const value = (label: string) => rows.find(entry => entry.label.endsWith(label))?.description;
        assert.strictEqual(value(" Bazel target"), "//pkg:a");
        assert.strictEqual(value(" Selected target (not yet published)"), "//pkg:b");
        assert.strictEqual(value(" Parse summary"), "3 files · 0 errors · 0 warnings");
        const actions = rows.filter(entry => entry.action).map(entry => entry.action);
        assert.deepStrictEqual(actions, ["targets", "source", "files", "bazel"]);
        assert.ok(entries.findIndex(entry => "action" in entry && entry.action === "targets")
            < entries.findIndex(entry => "path" in entry && entry.path !== undefined));
        const files = rows.filter(entry => entry.path);
        assert.deepStrictEqual(files.map(file => file.label), ["$(file) item.trlc", "$(symbol-structure) model.rsl"]);
        assert.ok(files.every(file => file.detail === undefined));
    });

    it("shows the actual directory on fallback without calling it a Bazel root", () => {
        const entries = scopeDetailsEntries({
            status: status({ parseMode: "bazel", fallbackReason: "No Bazel workspace found" }),
            files: [],
        }, undefined, "/ws", "/ws/pkg");
        const rows = entries.filter((entry): entry is ScopeDetailsItem => !("separator" in entry));
        assert.strictEqual(rows.find(entry => entry.label.endsWith(" Directory"))?.description, "/ws/pkg");
        assert.strictEqual(
            rows.find(entry => entry.label.endsWith(" Directory fallback"))?.description, "No Bazel workspace found",
        );
        assert.ok(!rows.some(entry => entry.label.endsWith(" Bazel root") || entry.action === "targets"));
    });

    it("stores choices per folder and owners per file, and Reset restores automatic", async () => {
        const state = workspaceState();
        const context = { candidates: ["bazel" as const], setting: undefined };
        assert.deepStrictEqual(
            await applyScopeSource(state, "file:///a", "file:///a/x.trlc", { type: "mode", mode: "repo" }, context),
            { configChanged: true, owner: undefined },
        );
        await applyScopeSource(state, "file:///b", "file:///b/y.trlc", { type: "automatic" }, context);
        assert.deepStrictEqual(localScopeSource(state, "file:///a"), { mode: "repo", origin: "chosen" });
        assert.deepStrictEqual(localScopeSource(state, "file:///b"), { mode: "bazel", origin: "auto" });
        assert.deepStrictEqual(
            await applyScopeSource(state, "file:///b", "file:///b/y.trlc", { type: "owner", label: "//pkg:b" }, context),
            { configChanged: false, owner: "//pkg:b" },
        );
        assert.strictEqual(storedBazelOwners(state)["file:///b/y.trlc"], "//pkg:b");
        assert.deepStrictEqual(
            await applyScopeSource(state, "file:///b", "file:///b/y.trlc", { type: "reset" }, context),
            { configChanged: true, owner: null },
        );
        assert.strictEqual(localScopeSource(state, "file:///b"), undefined);
        assert.deepStrictEqual(storedBazelOwners(state), {});
        assert.deepStrictEqual(localScopeSource(state, "file:///a"), { mode: "repo", origin: "chosen" });
        assert.strictEqual(scopeConfiguration({}, localScopeSource(state, "file:///b"), undefined).parseMode, "auto");
    });

    it("lets an explicit setting win when automatic is chosen", async () => {
        const state = workspaceState();
        await applyScopeSource(state, "file:///a", "file:///a/x.trlc", { type: "mode", mode: "repo" }, {
            candidates: ["bazel"], setting: "directory",
        });
        const applied = await applyScopeSource(state, "file:///a", "file:///a/x.trlc", { type: "automatic" }, {
            candidates: ["bazel"], setting: "directory",
        });
        assert.deepStrictEqual(applied, { configChanged: true, owner: undefined });
        assert.strictEqual(
            scopeConfiguration({}, localScopeSource(state, "file:///a"), { workspaceValue: "directory" }).parseMode,
            "directory",
        );
    });
});

function status(overrides: Partial<ScopeStatus> = {}): ScopeStatus {
    return {
        scopeId: "file:///ws",
        parseMode: "directory",
        verifyMode: true,
        fileCount: 3,
        openFileCount: 1,
        errorCount: 0,
        warningCount: 0,
        fallbackReason: null,
        ...overrides,
    };
}

describe("formatStatusBarDisplay", () => {
    it("keeps the status text compact and identifies the published Bazel target in the tooltip", () => {
        const display = formatStatusBarDisplay({ active: false }, status({
            parseMode: "bazel", scopeSourceOrigin: "auto", bazelOwner: { index: 1, count: 2, label: "//pkg:owner" },
        }));
        assert.strictEqual(display.text, "$(check) TRLC");
        assert.match(display.tooltip, /\*\*Source:\*\* Bazel · automatic detection/);
        assert.match(display.tooltip, /\*\*Bazel target:\*\* `\/\/pkg:owner`/);
    });
    it("keeps the status text unchanged when Bazel has only one eligible target", () => {
        const display = formatStatusBarDisplay({ active: false }, status({
            parseMode: "bazel", bazelOwner: { index: 1, count: 1, label: "//pkg:only" },
        }));
        assert.strictEqual(display.text, "$(check) TRLC");
        assert.match(display.tooltip, /\*\*Bazel target:\*\* `\/\/pkg:only`/);
    });
    it("shows a spinner and percentage while parsing", () => {
        const display = formatStatusBarDisplay({ active: true, percentage: 42 }, null);

        assert.match(display.text, /^\$\(sync~spin\) TRLC 42%$/);
    });

    describe("Bazel owner workspace state", () => {
        it("prunes saved choices only for files that no longer exist", async () => {
            const state = workspaceState();
            await storeBazelOwner(state, "file:///ws/kept.trlc", "//pkg:a");
            await storeBazelOwner(state, "file:///ws/gone.trlc", "//pkg:b");
            await pruneBazelOwners(state, uri => uri.endsWith("kept.trlc"));
            assert.deepStrictEqual(storedBazelOwners(state), { "file:///ws/kept.trlc": "//pkg:a" });
        });

        it("restores per-file preferences and clears only the matching deleted choice", async () => {
            const values = new Map<string, unknown>();
            function get<T>(key: string): T | undefined;
            function get<T>(key: string, fallback: T): T;
            function get<T>(key: string, fallback?: T): T | undefined {
                return values.has(key) ? values.get(key) as T : fallback;
            }
            const state: Memento = {
                keys: () => [...values.keys()],
                get,
                update: async (key, value) => {
                    if (value === undefined) {
                        values.delete(key);
                    } else {
                        values.set(key, value);
                    }
                },
            };
            const a = "file:///ws/a.trlc";
            const b = "file:///ws/b.trlc";
            await storeBazelOwner(state, a, "//pkg:a");
            await storeBazelOwner(state, b, "//pkg:b");
            await removeMissingBazelOwner(state, a, "//pkg:previous");
            assert.deepStrictEqual(storedBazelOwners(state), { [a]: "//pkg:a", [b]: "//pkg:b" });
            await removeMissingBazelOwner(state, a, "//pkg:a");
            assert.deepStrictEqual(storedBazelOwners(state), { [b]: "//pkg:b" });
            await storeBazelOwner(state, b, null);
            assert.deepStrictEqual(storedBazelOwners(state), {});
        });

        it("explains exclusions as well as the pending and published targets", () => {
            const result = formatBazelScope("file:///ws/a.trlc", {
                root: "/ws", outcome: "partial", detail: "Error loading a dependency",
                selectedOwner: "//:new", publishedOwner: "//:old", preferredOwner: "//:new",
                owners: [
                    { label: "//:new", ruleClass: "_impl", macro: "wrapper", closureSize: 2, exclusion: null },
                    { label: "//:group", ruleClass: "filegroup", macro: null, closureSize: null, exclusion: "Generic" },
                ],
            });
            assert.match(result, /Partial Bazel query result/);
            assert.match(result, /Published target: \/\/:old/);
            assert.match(result, /Eligible: \/\/:new \(_impl, macro wrapper; 2 parse files\)/);
            assert.match(result, /Excluded: \/\/:group \(filegroup; Generic\)/);
        });
    });

    it("shows a spinner without a percentage when none is reported", () => {
        const display = formatStatusBarDisplay({ active: true }, null);

        assert.strictEqual(display.text, "$(sync~spin) TRLC");
    });

    it("reports 'no scope' when idle and the uri has no active scope", () => {
        const display = formatStatusBarDisplay({ active: false }, null);

        assert.strictEqual(display.text, "$(circle-slash) TRLC");
        assert.match(display.tooltip, /Not parsed/);
    });

    it("uses the same compact parsed state regardless of TRLC diagnostics", () => {
        const display = formatStatusBarDisplay({ active: false }, status({ errorCount: 2 }));

        assert.strictEqual(display.text, "$(check) TRLC");
        assert.match(display.tooltip, /2 errors · 0 warnings/);
    });

    it("formats scope details as readable Markdown with action links", () => {
        const display = formatStatusBarDisplay(
            { active: false },
            status({ scopeId: "file:///ws/pkg", parseMode: "bazel", verifyMode: false, errorCount: 1, warningCount: 2 })
        );

        assert.match(display.tooltip, /^\*\*TRLC\*\* · \$\(check\) \*\*Parse scope published\*\*/);
        assert.match(display.tooltip, /\*\*Source:\*\* Bazel · /);
        assert.match(display.tooltip, /\*\*Files:\*\* 3 \(1 open\)  \n/);
        assert.match(display.tooltip, /\*\*Diagnostics:\*\* 1 error · 2 warnings — listed in Problems/);
        assert.doesNotMatch(display.tooltip.split("\n")[0], /Problems/);
        assert.match(display.tooltip, /\*\*Verify \(CVC5\):\*\* off/);
        assert.match(display.tooltip, /\[\$\(list-unordered\) Scope details\]\(command:extension\.showTrlcScopeDetails\)/);
        assert.match(display.tooltip, /\(command:extension\.selectTrlcScopeSource\)/);
        assert.doesNotMatch(display.tooltip, /file:\/\/\/ws\/pkg/);
    });

    it("escapes Markdown in reasons reported by Bazel", () => {
        const display = formatStatusBarDisplay(
            { active: false },
            status({ fallbackReason: "ERROR: [x] *bad*\nsecond line" }),
        );

        assert.match(display.tooltip, /ERROR: \\\[x\\\] \\\*bad\\\*  \nsecond line/);
    });

    it("shows a compact warning state when a fallback happened", () => {
        const display = formatStatusBarDisplay(
            { active: false },
            status({
                parseMode: "bazel",
                fileCount: 4,
                fallbackReason: "No TRLC targets found in Bazel query",
            })
        );

        assert.strictEqual(display.text, "$(warning) TRLC fallback");
    });

    it("includes the fallback reason in the tooltip", () => {
        const display = formatStatusBarDisplay(
            { active: false },
            status({
                parseMode: "bazel",
                fallbackReason: "Bazel query failed: timed out",
            })
        );

        assert.match(
            display.tooltip,
            /Fell back to directory-mode parsing:\*\* Bazel query failed: timed out/
        );
    });

    it("does not mention a fallback in the tooltip when none happened", () => {
        const display = formatStatusBarDisplay({ active: false }, status());

        assert.doesNotMatch(display.tooltip, /Fell back/);
    });
});

describe("toScopeFileItems", () => {
    it("splits each path into a filename label and directory description", () => {
        const items = toScopeFileItems(["/ws/pkg/a.trlc"]);

        assert.deepStrictEqual(items, [
            { label: "a.trlc", description: "/ws/pkg", path: "/ws/pkg/a.trlc" },
        ]);
    });

    it("handles Windows-style backslash separators", () => {
        const items = toScopeFileItems(["C:\\ws\\pkg\\a.rsl"]);

        assert.deepStrictEqual(items, [
            { label: "a.rsl", description: "C:\\ws\\pkg", path: "C:\\ws\\pkg\\a.rsl" },
        ]);
    });

    it("treats a bare filename (no separator) as its own label with no description", () => {
        const items = toScopeFileItems(["a.trlc"]);

        assert.deepStrictEqual(items, [
            { label: "a.trlc", description: "", path: "a.trlc" },
        ]);
    });

    it("sorts by label so same-named files in different directories stay adjacent", () => {
        const items = toScopeFileItems([
            "/ws/b/a.trlc",
            "/ws/a/z.trlc",
            "/ws/a/a.trlc",
        ]);

        assert.deepStrictEqual(
            items.map((i) => i.label),
            ["a.trlc", "a.trlc", "z.trlc"]
        );
    });

    it("returns an empty list for an empty input", () => {
        assert.deepStrictEqual(toScopeFileItems([]), []);
    });
});
