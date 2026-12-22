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

import type { ScopeSourceOrigin } from "./scopeSource";
import { describeBazelOutcome, eligibleBazelTargets, type BazelScopeInfo } from "./bazelScope";

/**
 * Pure formatting for the TRLC status bar item — deliberately has no
 * `vscode` import (not even type-only) so it can be unit-tested with plain
 * mocha/node, following the same pure-module convention as log.ts /
 * installerCore.ts. `statusBar.ts` is the thin `vscode.StatusBarItem`
 * wiring around this.
 */

/** Mirrors the JSON shape returned by the server's `trlc/scopeStatus` request. */
export interface ScopeStatus {
    scopeId: string;
    parseMode: string;
    scopeSourceOrigin?: ScopeSourceOrigin;
    verifyMode: boolean;
    fileCount: number;
    openFileCount: number;
    errorCount: number;
    warningCount: number;
    /** Set when this cycle's discovery fell back to directory-mode parsing
     * instead of the configured mode (BAZEL only, and only for its sole
     * remaining quiet fallback: no Bazel workspace found at all — a plain,
     * non-Bazel folder in a mixed workspace). Every other "Bazel found
     * nothing usable" condition (no targets, file owned by no target, a
     * resolved target with no files) instead shows a popup and leaves this
     * scope with no published status at all until fixed and reparsed, so
     * it never surfaces here as a fallback. `null` when the configured
     * strategy ran normally. */
    fallbackReason: string | null;
    bazelOwner?: { label: string; index: number; count: number } | null;
}

export interface ParsingState {
    active: boolean;
    /** LSP work-done progress percentage (0-100), when the server reports one. */
    percentage?: number;
}

export interface StatusBarDisplay {
    text: string;
    /** Markdown, rendered with theme icons and the trusted command links below. */
    tooltip: string;
}

/** Commands the tooltip may link to; the status bar trusts only these. */
export const TOOLTIP_COMMANDS = ["extension.showTrlcScopeDetails", "extension.selectTrlcScopeSource"];

const TOOLTIP_ACTIONS = "[$(list-unordered) Scope details](command:extension.showTrlcScopeDetails)"
    + " · [$(settings-gear) Change scope source…](command:extension.selectTrlcScopeSource)";

function escapeMarkdown(text: string): string {
    return text.replace(/[\\`*_{}[\]()#+\-.!|<>$]/g, "\\$&").replace(/\r?\n/g, "  \n");
}

function plural(count: number, noun: string): string {
    return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

function scopeSourceName(mode: string): string {
    const sourceNames: Record<string, string> = {
        auto: "Automatic",
        bazel: "Bazel",
        repo: "Folder",
        directory: "Directory",
        workspace: "Open files and their schemas",
    };
    return sourceNames[mode] ?? mode;
}

function scopeSourceOriginName(origin: ScopeSourceOrigin | undefined): string {
    if (origin === "chosen") {
        return "local workspace choice";
    }
    if (origin === "setting") {
        return "trlcServer.parseMode setting";
    }
    return "automatic detection";
}

function scopeTooltip(status: ScopeStatus | null, parsing: boolean): string {
    const headline = parsing
        ? "$(sync~spin) **Parsing…**"
        : !status?.scopeId
            ? "$(circle-slash) **Not parsed** — no TRLC parse scope has been published for this file yet."
            : status.fallbackReason
                ? "$(warning) **Parsed with a fallback**"
                : "$(check) **Parse scope published**";
    const lines = [`**TRLC** · ${headline}`, ""];
    if (status) {
        const source = status.fallbackReason ? "directory" : status.parseMode;
        const facts: [string, string][] = [
            ["Source", `${scopeSourceName(source)} · ${scopeSourceOriginName(status.scopeSourceOrigin)}`],
        ];
        if (status.bazelOwner) {
            facts.push(["Bazel target", `\`${status.bazelOwner.label}\``]);
        }
        if (status.scopeId) {
            facts.push(
                ["Files", `${status.fileCount} (${status.openFileCount} open)`],
                ["Diagnostics", `${plural(status.errorCount, "error")} · ${plural(status.warningCount, "warning")}`
                    + " — listed in Problems"],
                ["Verify (CVC5)", status.verifyMode ? "on" : "off"],
            );
        }
        lines.push(facts.map(([key, value]) => `**${key}:** ${value}`).join("  \n"));
        if (status.fallbackReason) {
            lines.push("", `$(warning) **Fell back to directory-mode parsing:** ${escapeMarkdown(status.fallbackReason)}`);
        }
    }
    lines.push("", "---", "", TOOLTIP_ACTIONS);
    return lines.join("\n");
}

export interface ScopeDetailsResponse {
    status: ScopeStatus | null;
    files: string[];
}

export interface ScopeDetailsItem {
    label: string;
    description?: string;
    detail?: string;
    path?: string;
    action?: "source" | "targets" | "files" | "bazel";
}

type ScopeDetailsEntry = ScopeDetailsItem | { separator: string };

/** A blank row before a group heading: the QuickPick API has no spacing
 * option. It has no label, so it disappears as soon as the user filters. */
const SPACER: ScopeDetailsItem = { label: "" };

/** Builds the click view: a short scope summary, then actions, then files.
 * Summary rows put their value on the same line (`description`) so the
 * view reads like a key/value list rather than a stack of two-line items. */
export function scopeDetailsEntries(
    { status, files }: ScopeDetailsResponse,
    bazel: BazelScopeInfo | undefined,
    workspaceFolder: string | undefined,
    directory: string | undefined,
): ScopeDetailsEntry[] {
    const entries: ScopeDetailsEntry[] = [{ separator: "Scope" }, {
        label: status?.scopeId ? "$(pass-filled) Parsed" : "$(circle-slash) Not parsed",
        description: status
            ? `${scopeSourceName(status.fallbackReason ? "directory" : status.parseMode)} · ${scopeSourceOriginName(status.scopeSourceOrigin)}`
            : undefined,
    }];
    if (status?.fallbackReason) {
        entries.push({ label: "$(warning) Directory fallback", description: status.fallbackReason });
    }
    if (status?.fallbackReason || status?.parseMode === "directory") {
        entries.push({ label: "$(folder) Directory", description: directory });
    } else if (status?.parseMode === "bazel") {
        entries.push({ label: "$(root-folder) Bazel root", description: bazel?.root ?? "Not available" });
    } else {
        entries.push({ label: "$(folder) Workspace folder", description: workspaceFolder ?? directory });
    }
    const published = status?.bazelOwner?.label;
    if (published) {
        entries.push({ label: "$(target) Bazel target", description: published });
    }
    if (bazel?.selectedOwner && bazel.selectedOwner !== published) {
        entries.push({ label: "$(clock) Selected target (not yet published)", description: bazel.selectedOwner });
    }
    if (status?.scopeId) {
        entries.push({
            label: "$(pulse) Parse summary",
            description: `${plural(status.fileCount, "file")} · ${plural(status.errorCount, "error")}`
                + ` · ${plural(status.warningCount, "warning")}`,
        });
    }
    if (bazel) {
        entries.push({
            label: "$(search) Last Bazel query",
            description: describeBazelOutcome(bazel.outcome),
            detail: bazel.detail ?? undefined,
        });
    }

    entries.push(SPACER, { separator: "Actions" });
    const count = eligibleBazelTargets(bazel).length;
    if (count > 1) {
        entries.push({ label: `$(target) Choose Bazel target… (${count} available)`, action: "targets" });
    }
    entries.push(
        { label: "$(settings-gear) Change scope source…", action: "source" },
        { label: "$(list-flat) Show files in scope…", action: "files" },
    );
    if (status?.parseMode === "bazel") {
        entries.push({ label: "$(info) Explain Bazel scope…", action: "bazel" });
    }

    entries.push(SPACER, { separator: `Files in scope (${files.length})` });
    if (files.length === 0) {
        entries.push({ label: "No files are currently published in this scope" });
    } else {
        entries.push(...toScopeFileItems(files).map(file => ({
            ...file,
            label: `${file.path.toLowerCase().endsWith(".rsl") ? "$(symbol-structure)" : "$(file)"} ${file.label}`,
        })));
    }
    return entries;
}

/** Computes the status bar text/tooltip for one (parsing, status) pair. */
export function formatStatusBarDisplay(
    parsing: ParsingState,
    status: ScopeStatus | null
): StatusBarDisplay {
    if (parsing.active) {
        const pct = typeof parsing.percentage === "number" ? ` ${parsing.percentage}%` : "";
        return {
            text: `$(sync~spin) TRLC${pct}`,
            tooltip: scopeTooltip(status, true),
        };
    }
    const tooltip = scopeTooltip(status, false);
    if (!status || !status.scopeId) {
        return { text: "$(circle-slash) TRLC", tooltip };
    }
    if (status.fallbackReason) {
        return { text: "$(warning) TRLC fallback", tooltip };
    }
    return { text: "$(check) TRLC", tooltip };
}

/** One entry in the "files in scope" QuickPick — a superset of
 * `vscode.QuickPickItem`'s required `label`, plus the full path needed to
 * open it (kept off `label`/`description` so those stay purely display). */
export interface ScopeFileItem {
    label: string;
    description: string;
    path: string;
}

/** Splits each absolute path into a filename label + directory description,
 * sorted by label so same-named files in different directories still read
 * clearly in a searchable list. Handles both `/` and `\` separators since
 * paths come from the (possibly Windows) server's filesystem. */
export function toScopeFileItems(files: string[]): ScopeFileItem[] {
    return files
        .map((path) => {
            const idx = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
            return {
                label: idx >= 0 ? path.slice(idx + 1) : path,
                description: idx >= 0 ? path.slice(0, idx) : "",
                path,
            };
        })
        .sort((a, b) => a.label.localeCompare(b.label));
}
