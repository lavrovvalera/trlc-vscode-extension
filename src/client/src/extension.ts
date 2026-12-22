/* -------------------------------------------------------------------------
 * TRLC VSCode Extension
 * Copyright (C) 2023 Bayerische Motoren Werke Aktiengesellschaft (BMW AG)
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

/* -------------------------------------------------------------------------
 * This file is derived from the VS Code language-server extension sample:
 *   Original work Copyright (c) Microsoft Corporation. All rights reserved.
 *     Licensed under the MIT License.
 *   Modifications  Copyright (c) Open Law Library. All rights reserved.
 *     Licensed under the Apache License, Version 2.0.
 *
 * See ThirdPartyNotices.txt in the project root for the full original
 * license texts. Modifications by BMW AG are licensed under the GNU GPL
 * v3 as stated in the header above.
 * ----------------------------------------------------------------------- */
"use strict";

import * as path from "path";
import {
    commands, ExtensionContext, ExtensionMode, LogOutputChannel, QuickPickItem, QuickPickItemKind, TextEditor, Uri, languages,
    window, workspace,
} from "vscode";
import {
    LanguageClient,
    LanguageClientOptions,
    ServerOptions,
} from "vscode-languageclient/node";

import { createLogger, Logger } from "./log";
import { ensureDependencies, registerResetCommand } from "./installer";
import { buildServerEnv, resolveInterpreter } from "./serverEnv";
import { ScopeStatus, TrlcStatusBarItem } from "./statusBar";
import { scopeSourceName, scopeSourceOriginName, toScopeFileItems } from "./statusBarFormat";
import {
    applyScopeSource,
    bazelTargetEntries,
    detectScopeSources,
    explicitScopeMode,
    localScopeSource,
    scopeConfiguration,
    scopeSourceEntries,
    ScopeSourcePrompt,
    type ScopeMode,
    type ScopeSourceAction,
    type ScopeSourceEntry,
} from "./scopeSource";
import {
    BazelScopeInfo,
    describeBazelOutcome,
    formatBazelScope,
    removeMissingBazelOwner,
    storeBazelOwner,
    storedBazelOwners,
} from "./bazelScope";

let client: LanguageClient;
let statusBar: TrlcStatusBarItem;
let statusRequest = 0;

/** Matches trlc-language-configuration.json's `languages[0].id`. */
const TRLC_LANGUAGE_ID = "TRLC";
const scopeSourcePrompt = new ScopeSourcePrompt();
/** Custom requests handled by server/handlers/status.py. */
const SCOPE_STATUS_METHOD = "trlc/scopeStatus";
const SCOPE_FILES_METHOD = "trlc/scopeFiles";
const BAZEL_SCOPE_METHOD = "trlc/bazelScope";
const SET_BAZEL_OWNER_METHOD = "trlc/setBazelOwner";
const BAZEL_OWNER_REMOVED_METHOD = "trlc/bazelOwnerRemoved";

/** Shared by both the LSP client (protocol trace + server log-message
 * notifications) and this extension's own logger, so everything reads as
 * one stream in the panel the extension already tells users to check. */
const OUTPUT_CHANNEL_NAME = "[pygls] TrlcLanguageServer";

/** Reads the single `trlcServer.logLevel` setting shared with the server. */
function getConfiguredLogLevel(): string {
    return workspace.getConfiguration("trlcServer").get<string>("logLevel", "warning");
}

/** When `trlcServer.logLevel` is "debug", auto-promote
 * `trlcServer.trace.server` to "messages" so wire-level LSP tracing turns
 * on too — the two settings serve different purposes (application logs vs.
 * raw JSON-RPC traffic) so both stay, but debugging usually wants both at
 * once. Never overrides a value the user set themselves (checked via
 * `inspect()`), so a deliberate `trace.server: "off"` while `logLevel:
 * "debug"` stays respected. */
function syncTraceWithLogLevel(): void {
    const config = workspace.getConfiguration("trlcServer");
    if (config.get<string>("logLevel") !== "debug") {
        return;
    }
    const inspected = config.inspect<string>("trace.server");
    const hasExplicitValue =
        inspected?.globalValue !== undefined ||
        inspected?.workspaceValue !== undefined ||
        inspected?.workspaceFolderValue !== undefined;
    if (hasExplicitValue) {
        return;
    }
    void config.update("trace.server", "messages");
}

function getClientOptions(channel: LogOutputChannel, context: ExtensionContext): LanguageClientOptions {
    return {
        initializationOptions: () => ({ bazelOwners: storedBazelOwners(context.workspaceState) }),
        // Register the server for plain text documents
        documentSelector: [
            { scheme: 'file', pattern: '**/*.rsl' },
            { scheme: 'file', pattern: '**/*.trlc' }
        ],
        outputChannel: channel,
        synchronize: {
            // Notify the server about TRLC source file changes, plus Bazel
            // BUILD-graph files (BUILD/BUILD.bazel/*.bzl/WORKSPACE/MODULE.bazel)
            // — a target/dep added or removed there needs to be seen too, or
            // Bazel mode's scope silently goes stale until something else
            // happens to trigger a reparse. See lifecycle.py's
            // on_watched_files_change for how the server reacts differently
            // to each.
            fileEvents: workspace.createFileSystemWatcher(
                "**/{BUILD,BUILD.bazel,WORKSPACE,WORKSPACE.bazel,MODULE.bazel,REPO.bazel,*.bzl,*.rsl,*.trlc}"
            ),
        },
        middleware: {
            workspace: {
                configuration: async (params, token, next) => {
                    const configs = await next(params, token);
                    if (!Array.isArray(configs)) {
                        return configs;
                    }
                    return configs.map((config, index) => {
                        const item = params.items[index];
                        if (item.section !== "trlcServer") {
                            return config;
                        }
                        const resource = item.scopeUri ? Uri.parse(item.scopeUri) : undefined;
                        const folder = resource && workspace.getWorkspaceFolder(resource);
                        const choice = folder && localScopeSource(context.workspaceState, folder.uri.toString());
                        return scopeConfiguration(config, choice, inspectParseMode(resource));
                    });
                },
            },
            // Owns parse progress display via the status bar item instead of
            // the default transient toast — `next` is deliberately not
            // called. `statusBar` is assigned in activate() before the
            // client is started, so it's always set by the time the server
            // sends its first $/progress notification.
            handleWorkDoneProgress: (_token, params) => {
                if (!statusBar) {
                    return;
                }
                if (params.kind === "begin" || params.kind === "report") {
                    statusBar.setParsing({ active: true, percentage: params.percentage });
                } else {
                    statusBar.setParsing({ active: false });
                    void refreshScopeStatus(window.activeTextEditor);
                }
            },
        },
    };
}

function inspectParseMode(uri?: Uri) {
    return workspace.getConfiguration("trlcServer", uri).inspect<ScopeMode | "auto">("parseMode");
}

async function offerDetectedScope(editor: TextEditor | undefined, context: ExtensionContext): Promise<void> {
    if (!workspace.isTrusted || editor?.document.languageId !== TRLC_LANGUAGE_ID) {
        return;
    }
    const folder = workspace.getWorkspaceFolder(editor.document.uri);
    if (!folder || folder.uri.scheme !== "file") {
        return;
    }
    const changed = await scopeSourcePrompt.offer(
        context.workspaceState,
        folder.uri.toString(),
        detectScopeSources(folder.uri.fsPath),
        explicitScopeMode(inspectParseMode(folder.uri)),
        async () => {
            const answer = await window.showInformationMessage(
                "Bazel workspace detected. Use Bazel targets for TRLC?",
                "Use Bazel", "Use folder files", "Later",
            );
            return answer === "Use Bazel" ? "bazel" : answer === "Use folder files" ? "repo" : "later";
        },
    );
    if (changed) {
        await client.sendNotification("workspace/didChangeConfiguration", { settings: null });
    }
}

function updateStatusBarVisibility(editor: TextEditor | undefined): void {
    if (!editor) {
        // No active editor doesn't mean "switched to a different file" — it
        // also fires when focus moves to a non-editor panel (e.g. Output,
        // triggered by clicking the status bar item itself). Leave the
        // item's current visibility alone rather than hiding it out from
        // under a click.
        return;
    }
    if (editor.document.languageId === TRLC_LANGUAGE_ID) {
        statusBar.show();
    } else {
        statusBar.hide();
    }
}

/** Asks the server for the active editor's scope status and re-renders the status bar. */
async function refreshScopeStatus(editor: TextEditor | undefined): Promise<void> {
    if (!client || !editor || editor.document.languageId !== TRLC_LANGUAGE_ID) {
        return;
    }
    const request = ++statusRequest;
    const uri = editor.document.uri.toString();
    try {
        const status = await client.sendRequest<ScopeStatus | null>(SCOPE_STATUS_METHOD, {
            uri,
        });
        if (request === statusRequest && window.activeTextEditor?.document.uri.toString() === uri) {
            statusBar.setStatus(status);
        }
    } catch {
        // Server not ready yet, or the request isn't understood (older
        // server build) - keep showing the last known status.
    }
}

async function currentBazelScope(): Promise<{ uri: string; info: BazelScopeInfo } | undefined> {
    const editor = window.activeTextEditor;
    if (!client || !editor || editor.document.languageId !== TRLC_LANGUAGE_ID) {
        void window.showInformationMessage("TRLC: Open a .trlc/.rsl file to inspect its Bazel scope.");
        return;
    }
    const uri = editor.document.uri.toString();
    try {
        const info = await client.sendRequest<BazelScopeInfo | null>(BAZEL_SCOPE_METHOD, { uri });
        if (info) {
            return { uri, info };
        }
        void window.showInformationMessage("TRLC: This file is not configured for Bazel parse mode.");
    } catch (error) {
        void window.showWarningMessage(`TRLC: Could not fetch the Bazel scope: ${error}`);
    }
    return undefined;
}

async function showBazelScope(channel: LogOutputChannel): Promise<void> {
    const scope = await currentBazelScope();
    if (scope) {
        channel.appendLine(formatBazelScope(scope.uri, scope.info));
        channel.show(true);
    }
}

async function pickScopeSource(
    folderName: string,
    entries: ScopeSourceEntry[],
    placeHolder = `TRLC: Scope source for ${folderName}`,
): Promise<ScopeSourceAction | undefined> {
    const items = entries.map(entry => "separator" in entry
        ? { label: entry.separator, kind: QuickPickItemKind.Separator }
        : { ...entry, label: entry.picked ? `$(check) ${entry.label}` : entry.label });
    const picked = await window.showQuickPick(items, {
        placeHolder,
    });
    return picked && "action" in picked ? picked.action : undefined;
}

/** Scripted form of the picker: `{ uri, action }` skips the QuickPick. */
interface ScopeSourceArgs {
    uri?: string;
    action?: ScopeSourceAction;
    bazelTargetsOnly?: boolean;
}

async function selectScopeSource(context: ExtensionContext, args?: ScopeSourceArgs): Promise<void> {
    const editor = window.activeTextEditor;
    const document = args?.uri
        ? workspace.textDocuments.find(open => open.uri.toString() === args.uri)
        : editor?.document;
    const folder = document && workspace.getWorkspaceFolder(document.uri);
    if (!client || !document || document.languageId !== TRLC_LANGUAGE_ID || !folder) {
        void window.showInformationMessage("TRLC: Open a .trlc/.rsl file in a workspace folder to choose its scope source.");
        return;
    }
    const uri = document.uri.toString();
    const folderKey = folder.uri.toString();
    const state = context.workspaceState;
    let bazel: BazelScopeInfo | undefined;
    try {
        // Answers null without querying unless Bazel is already the source.
        bazel = await client.sendRequest<BazelScopeInfo | null>(BAZEL_SCOPE_METHOD, { uri }) ?? undefined;
    } catch {
        bazel = undefined;
    }
    const sourceContext = {
        candidates: folder.uri.scheme === "file" ? detectScopeSources(folder.uri.fsPath) : [],
        setting: explicitScopeMode(inspectParseMode(folder.uri)),
        choice: localScopeSource(state, folderKey),
        bazel,
        ownerOverride: storedBazelOwners(state)[uri],
    };
    const entries = scopeSourceEntries(sourceContext);
    const pickerEntries = args?.bazelTargetsOnly
        ? bazelTargetEntries(entries)
        : entries;
    const action = args?.action ?? await pickScopeSource(
        folder.name,
        pickerEntries,
        args?.bazelTargetsOnly ? "Choose a Bazel target" : undefined,
    );
    if (!action) {
        return;
    }
    const previousOwner = storedBazelOwners(state)[uri] ?? null;
    const applied = await applyScopeSource(state, folderKey, uri, action, sourceContext);
    if (applied.owner !== undefined) {
        try {
            const accepted = await client.sendRequest<boolean>(SET_BAZEL_OWNER_METHOD, { uri, label: applied.owner });
            if (!accepted) {
                throw new Error("The choice is no longer eligible.");
            }
        } catch (error) {
            if ((storedBazelOwners(state)[uri] ?? null) === applied.owner) {
                try {
                    await storeBazelOwner(state, uri, previousOwner);
                } catch (persistenceError) {
                    void window.showWarningMessage(`TRLC: Could not restore the previous Bazel target: ${persistenceError}`);
                }
            }
            void window.showWarningMessage(`TRLC: Could not change the Bazel target: ${error}`);
        }
    }
    if (applied.configChanged) {
        await client.sendNotification("workspace/didChangeConfiguration", { settings: null });
    }
    void refreshScopeStatus(window.activeTextEditor);
}

/** Fetches the active editor's scope file list and lets the user pick one to open. */
async function showFilesInScope(): Promise<void> {
    const editor = window.activeTextEditor;
    if (!client || !editor || editor.document.languageId !== TRLC_LANGUAGE_ID) {
        window.showInformationMessage(
            "TRLC: Open a .trlc/.rsl file to see its parse scope."
        );
        return;
    }
    let response: { files: string[] } | null;
    try {
        response = await client.sendRequest<{ files: string[] } | null>(
            SCOPE_FILES_METHOD,
            { uri: editor.document.uri.toString() }
        );
    } catch {
        window.showWarningMessage("TRLC: Could not fetch files in scope.");
        return;
    }
    if (!response || response.files.length === 0) {
        window.showInformationMessage(
            "TRLC: No files in scope for this file yet."
        );
        return;
    }

    const picked = await window.showQuickPick(toScopeFileItems(response.files), {
        placeHolder: `TRLC: ${response.files.length} file(s) in scope`,
        matchOnDescription: true,
    });
    if (picked) {
        const document = await workspace.openTextDocument(picked.path);
        await window.showTextDocument(document);
    }
}

interface ScopeDetailsItem extends QuickPickItem {
    action?: "source" | "targets" | "files" | "bazel";
    path?: string;
}

/** Shows the published scope details and lets the user open a listed file. */
async function showScopeDetails(context: ExtensionContext, channel: LogOutputChannel): Promise<void> {
    const editor = window.activeTextEditor;
    if (!client || !editor || editor.document.languageId !== TRLC_LANGUAGE_ID) {
        void window.showInformationMessage("TRLC: Open a .trlc/.rsl file to inspect its parse scope.");
        return;
    }

    const uri = editor.document.uri.toString();
    let status: ScopeStatus | null = null;
    let files: string[] = [];
    try {
        [status, files] = await Promise.all([
            client.sendRequest<ScopeStatus | null>(SCOPE_STATUS_METHOD, { uri }),
            client.sendRequest<{ files: string[] } | null>(SCOPE_FILES_METHOD, { uri })
                .then(response => response?.files ?? []),
        ]);
    } catch (error) {
        void window.showWarningMessage(`TRLC: Could not fetch scope details: ${error}`);
        return;
    }

    let bazel: BazelScopeInfo | undefined;
    if (status?.parseMode === "bazel") {
        try {
            bazel = await client.sendRequest<BazelScopeInfo | null>(BAZEL_SCOPE_METHOD, { uri }) ?? undefined;
        } catch (error) {
            void window.showWarningMessage(`TRLC: Could not fetch Bazel scope details: ${error}`);
        }
    }

    const folder = workspace.getWorkspaceFolder(editor.document.uri);
    const source = status
        ? `${scopeSourceName(status.parseMode)} · ${scopeSourceOriginName(status.scopeSourceOrigin)}`
        : "No published parse scope";
    const items: ScopeDetailsItem[] = [
        {
            label: status?.scopeId ? "Scope: parsed" : "Scope: not parsed",
            kind: QuickPickItemKind.Separator,
        },
        {
            label: `Source: ${source}`,
            kind: QuickPickItemKind.Separator,
        },
        {
            label: `${status?.parseMode === "bazel" ? "Bazel root" : "Workspace folder"}: `
                + `${bazel?.root ?? folder?.uri.fsPath ?? "(not in a workspace folder)"}`,
            kind: QuickPickItemKind.Separator,
        },
    ];
    if (status?.bazelOwner || bazel?.selectedOwner || bazel?.publishedOwner) {
        items.push({
            label: `Bazel target: ${status?.bazelOwner?.label ?? bazel?.publishedOwner ?? bazel?.selectedOwner ?? ""}`,
            kind: QuickPickItemKind.Separator,
        });
    }
    if (status) {
        items.push({
            label: `Parse summary: ${status.fileCount} files · ${status.errorCount} errors · ${status.warningCount} warnings`,
            kind: QuickPickItemKind.Separator,
        });
    }
    if (bazel) {
        items.push({
            label: `Last Bazel query: ${describeBazelOutcome(bazel.outcome)}`
                + (bazel.detail ? ` — ${bazel.detail}` : ""),
            kind: QuickPickItemKind.Separator,
        });
    }

    items.push({ label: `Files in scope (${files.length})`, kind: QuickPickItemKind.Separator });
    if (files.length === 0) {
        items.push({ label: "No files are currently published in this scope" });
    } else {
        items.push(...toScopeFileItems(files).map(file => ({
            ...file,
            detail: file.path.toLowerCase().endsWith(".rsl") ? "Schema" : "TRLC input",
        })));
    }
    items.push({ label: "Actions", kind: QuickPickItemKind.Separator });
    const eligibleTargetCount = bazel?.owners.filter(owner => owner.exclusion === null).length ?? 0;
    if (status?.parseMode === "bazel" && eligibleTargetCount > 1) {
        items.push({
            label: `Choose Bazel target… (${eligibleTargetCount} available)`,
            action: "targets",
        });
    }
    items.push({ label: "Change scope source…", action: "source" }, { label: "Show Files In Scope…", action: "files" });
    if (status?.parseMode === "bazel") {
        items.push({ label: "Explain Bazel scope…", action: "bazel" });
    }

    const picked = await window.showQuickPick(items, {
        title: "TRLC Scope",
        placeHolder: "Select a file to open, or choose a scope action",
        matchOnDescription: true,
    });
    if (picked?.path) {
        const document = await workspace.openTextDocument(picked.path);
        await window.showTextDocument(document);
    } else if (picked?.action === "source") {
        await selectScopeSource(context, { uri });
    } else if (picked?.action === "targets") {
        await selectScopeSource(context, { uri, bazelTargetsOnly: true });
    } else if (picked?.action === "files") {
        await showFilesInScope();
    } else if (picked?.action === "bazel") {
        await showBazelScope(channel);
    }
}

function registerStatusBar(context: ExtensionContext, clickCommandId: string): void {
    statusBar = new TrlcStatusBarItem(clickCommandId);
    context.subscriptions.push(statusBar);

    updateStatusBarVisibility(window.activeTextEditor);
    void refreshScopeStatus(window.activeTextEditor);

    context.subscriptions.push(
        window.onDidChangeActiveTextEditor((editor) => {
            updateStatusBarVisibility(editor);
            void refreshScopeStatus(editor);
        })
    );

    context.subscriptions.push(
        languages.onDidChangeDiagnostics((event) => {
            const editor = window.activeTextEditor;
            if (!editor) {
                return;
            }
            const activeUri = editor.document.uri.toString();
            if (event.uris.some((uri) => uri.toString() === activeUri)) {
                void refreshScopeStatus(editor);
            }
        })
    );

    context.subscriptions.push(
        workspace.onDidChangeConfiguration((event) => {
            if (event.affectsConfiguration("trlcServer.logLevel")) {
                syncTraceWithLogLevel();
            }
            if (event.affectsConfiguration("trlcServer")) {
                void refreshScopeStatus(window.activeTextEditor);
            }
        })
    );
}

function startLangServer(
    command: string,
    args: string[],
    cwd: string,
    pythonPath: string,
    channel: LogOutputChannel,
    context: ExtensionContext
): LanguageClient {
    const env = buildServerEnv(pythonPath, process.env);
    const serverOptions: ServerOptions = {
        args,
        command,
        options: { cwd, env },
    };

    return new LanguageClient(
        "trlcServer",
        "TRLC Language Server",
        serverOptions,
        getClientOptions(channel, context)
    );
}

export async function activate(context: ExtensionContext): Promise<void> {
    const channel = window.createOutputChannel(OUTPUT_CHANNEL_NAME, { log: true });
    context.subscriptions.push(channel);
    const logger: Logger = createLogger(
        channel, getConfiguredLogLevel, (msg) => window.showErrorMessage(msg)
    );

    syncTraceWithLogLevel();

    const depsPath = path.join(context.extensionPath, "python-deps");

    registerResetCommand(context, depsPath, logger);
    context.subscriptions.push(
        commands.registerCommand("extension.showTrlcOutput", () => channel.show())
    );
    context.subscriptions.push(
        commands.registerCommand("extension.showTrlcFilesInScope", showFilesInScope),
        commands.registerCommand("extension.showTrlcBazelScope", () => showBazelScope(channel)),
        commands.registerCommand("extension.showTrlcScopeDetails", () => showScopeDetails(context, channel)),
        commands.registerCommand(
            "extension.selectTrlcScopeSource", (args?: ScopeSourceArgs) => selectScopeSource(context, args),
        )
    );

    let pythonInterpreter: string;
    try {
        pythonInterpreter = resolveInterpreter(
            workspace.getConfiguration("python").get<string>("defaultInterpreterPath")
        );
    } catch (error) {
        logger.error(`TRLC: ${(error as Error).message}`, { notify: true });
        throw error;
    }

    await ensureDependencies(context, pythonInterpreter, logger);

    const cwd = path.join(__dirname, "..", "..");

    if (context.extensionMode === ExtensionMode.Development) {
        logger.info("Activate server");
        client = startLangServer(pythonInterpreter, ["-m", "server"], cwd, depsPath, channel, context);
    } else {
        // Production - Client is going to run the server (for use within `.vsix` package)
        client = startLangServer(pythonInterpreter, ["-O", "-m", "server"], cwd, depsPath, channel, context);
    }

    context.subscriptions.push(client.onNotification(
        BAZEL_OWNER_REMOVED_METHOD,
        ({ uri, label }: { uri: string; label: string }) => {
            void removeMissingBazelOwner(context.workspaceState, uri, label).catch(error => {
                logger.error(`TRLC: Could not forget the deleted Bazel target: ${error}`, { notify: true });
            });
        }
    ));

    // Created before client.start() so the middleware's handleWorkDoneProgress
    // (registered as part of client's options) always finds it set.
    registerStatusBar(context, "extension.showTrlcScopeDetails");

    try {
        await client.start();
    } catch (error) {
        logger.error(
            `TRLC: Language server failed to start. Check the ` +
            `"${OUTPUT_CHANNEL_NAME}" output channel for details. Error: ${error}`,
            { notify: true }
        );
        throw error;
    }

    // Retries the request that registerStatusBar's initial call likely
    // skipped (client wasn't running yet at that point).
    void refreshScopeStatus(window.activeTextEditor);
    const offerScope = (editor: TextEditor | undefined) => {
        void offerDetectedScope(editor, context).catch(error => {
            logger.error(`TRLC: Could not select a detected scope source: ${error}`, { notify: true });
        });
    };
    context.subscriptions.push(
        window.onDidChangeActiveTextEditor(offerScope),
        workspace.onDidGrantWorkspaceTrust(() => offerScope(window.activeTextEditor)),
        workspace.onDidChangeConfiguration(event => {
            if (event.affectsConfiguration("trlcServer.parseMode")) {
                void client.sendNotification("workspace/didChangeConfiguration", { settings: null }).catch(error => {
                    logger.error(`TRLC: Could not refresh the configured scope source: ${error}`, { notify: true });
                });
                offerScope(window.activeTextEditor);
            }
        }),
    );
    offerScope(window.activeTextEditor);
}

export function deactivate(): Thenable<void> {
    return client ? client.stop() : Promise.resolve();
}
