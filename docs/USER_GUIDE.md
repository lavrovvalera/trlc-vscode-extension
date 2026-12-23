# User Guide

**Audience: User.** No programming or TRLC-internals knowledge is assumed.
This guide covers day-to-day use of the TRLC VSCode extension. For
installing the extension itself, see the [README](../README.md).

## Features

Once a `.rsl`/`.trlc` file is open, the extension provides:

- **Syntax highlighting** — instant, as you type (independent of the
  language server). VS Code highlights numeric literals and field names
  followed by `=` on the same line. Keywords keep the same color when
  semantic highlighting arrives in Dark+ and Light+. While you type, field
  names, record names, and references keep their semantic colors; dotted
  values such as `Color.Red` regain theirs when the next parse completes.
  By default, prose such as descriptions uses normal text color; see
  [Coloring styles](#coloring-styles).
- **Diagnostics** — errors and warnings from parsing and, optionally,
  formal verification (see `Trlc Server: Verify` below), shown as
  underlines and in the Problems panel with source `trlc`. Expand a
  duplicate-definition diagnostic to follow the link to the earlier
  definition's line. Other TRLC cross references also get related-location
  links when the parser supplies an absolute file path and a line number.
  Links go to the start of the referenced line; diagnostic messages are
  unchanged.
- **Auto-completion** — suggests known symbols (types, records, etc.) as
  you type. In a `.trlc` record body, run **Trigger Suggest** (`Ctrl+Space`
  by default) where a field assignment can start. Suggestions include missing
  local and inherited fields, identify required and optional fields, and insert
  `name = value` with `value` selected for editing. Already assigned and frozen
  fields are omitted. Field suggestions do not appear inside values and may
  pause while edits to the record's schema are being parsed.
- **Hover** — hover over a field name (for example, `count` in `count = 2`)
  to see its declared type, whether it is optional, and any documentation
  from the schema. This also works for inherited fields. If the server
  cannot resolve the field from the current parse, it does not guess.
  Hover over a record name or a reference to see the target's ID (qualified
  name), summary, declared type, and description. The summary and description
  come from the configured string fields and are omitted when missing; other
  fields are not shown. The summary is limited to 200 characters and the
  description to 2,000. Other symbols can show their user-written description.
- **Go to Type Definition** — jump from a usage to where a type is
  declared.
- **Find All References** — list every place a symbol is used (requires
  `repo` parse mode, see below).
- **Symbol occurrence highlights** — place the cursor on a record, type,
  field, or enum value to highlight its uses in the current file, including
  its declaration when present. Keep VS Code's **Editor: Occurrences
  Highlight** enabled. Highlights pause while the file's parse is stale;
  keywords, literals, and whitespace do not produce symbol highlights.
- **Rename Symbol** — rename a symbol and update every usage (also
  requires `repo` parse mode for a workspace-wide rename).
- **Scope status bar** — a check means a parse scope was published for
  the active file; a slash-circle means no scope was published, and a
  warning marks a fallback. These states do not indicate whether TRLC found
  errors; use the Problems panel for diagnostics. Click the item to see the
  source and origin, workspace or Bazel root, selected Bazel target, query
  outcome, and files in scope. `.rsl` files are marked as schemas and can be
  opened from the list. When multiple Bazel targets can parse the file, the
  details view offers **Choose Bazel target…** directly. It also links to
  source selection, the full file list, and the Bazel explanation.

### Outline and breadcrumbs

Open **Outline** in the Explorer, use the editor breadcrumbs, or run
**Go to Symbol in Editor** (`Ctrl+Shift+O` on Windows/Linux, `Cmd+Shift+O`
on macOS). In `.trlc` files the outline shows nested sections and records,
with each record's type as detail. In `.rsl` files it shows record types,
tuples, enums, and check blocks. Use VS Code's Outline symbol filters or
`breadcrumbs.enabled` to customize these views.

The outline uses the current file, including unsaved edits, regardless of
parse mode. Complete blocks can still appear when a syntax error prevents
parsing. A lexing error, such as an unterminated string, may hide entries
after the error.

### Workspace record search

Open a TRLC file to start the language server, then run **Go to Symbol in
Workspace** (`Ctrl+T` on Windows/Linux, `Cmd+T` on macOS, or `#` in Quick Open).
Type part of a record name or a package-qualified name such as `Library.Example`.
Matching is case-insensitive. Results show the package and file; selecting one
jumps to the record declaration.

Search uses the latest published parse results for active scopes, across
workspace folders. The configured parse mode determines which files each
scope includes; search does not start a parse or discover new files. Recent
edits appear when their parse result is published, and records the parser
cannot recover may be absent. An empty query returns no TRLC records, and
each query returns at most 100 distinct declarations. Narrow the name or
include its package if the result you want is not listed.

### Folding

Use the gutter controls to fold records, sections, RSL declaration and check
bodies, and multiline strings and arrays. Complete folds can still be available
when a syntax error prevents parsing. To use indentation-based folding instead,
set VS Code's `editor.foldingStrategy` to `indentation`.

### Formatting

Run **Format Document** on a `.trlc` file to normalize indentation and spacing
and put each record field on its own line. The formatter uses the editor's
tab size and spaces-or-tabs setting. It preserves field order, comment and
string contents, and existing line breaks within multiline values. It removes
blank lines directly after a section's opening `{` and before a section or
record's closing `}`. It keeps blank lines between records.
Symbol tuple separators (`@`, `:`, `;`) have no surrounding spaces on the
same line. Non-empty documents end with exactly one line ending; whitespace
after the final token and additional final blank lines are removed. Empty
documents stay empty.

Formatting runs only when requested by the editor, for example with
**Format Document** or with `editor.formatOnSave` enabled. The formatter
returns no changes if lexing fails, delimiters are unbalanced, or the edit
would change the token stream. Formatting a selection, `.rsl` files, and
`.trlc.md` files is not supported.

### Coloring styles

TRLC files have two coloring styles, set by `Trlc > Coloring: Style`:

- **Modern** (default): prose uses the theme's color for normal text, so
  field names and structured values stand out. Prose means triple-quoted
  strings, `Markup_String` values, and the values of the fields named in
  `Trlc Server > Hover: Description Component` and `Summary Component`.
  Field names, enumeration values, references, numbers, and other strings
  keep their colors. Multi-line prose is colored on every line.
- **Classic**: every string keeps the theme's string color, as before.

Run **TRLC: Toggle Coloring Style** to switch between them, or choose a
style in Settings. The command changes your user setting only, so the choice
applies to every workspace and persists after restarting VS Code. If a
workspace sets `trlc.coloring.style`, that value still applies in the
workspace and the command tells you so. The style changes only colors, not
diagnostics, completion, or other features. Modern takes effect once the
language server has started; until then, strings use the string color.

Modern uses each theme's color for embedded text (`meta.embedded`), so it
needs no per-theme configuration. How closely that matches normal text
depends on the theme:

| Theme | Prose in Modern |
|---|---|
| Dark+, Light+, Dark (Visual Studio), Light (Visual Studio), Dark High Contrast, Abyss, Kimbie Dark, Monokai, Monokai Dimmed, Quiet Light, Red, Solarized Dark, Solarized Light, Tomorrow Night Blue | Same as normal text. |
| Dark Modern, Light Modern | Close to normal text (`#D4D4D4` instead of `#CCCCCC`; `#000000` instead of `#3B3B3B`). |
| Light High Contrast | Semantic highlighting is off by default, so prose keeps the string color. With it enabled, prose is close to normal text. |
| Themes without an embedded-text color | Prose keeps the string color, as in Classic. |

To choose your own prose color, add a rule for the `string.prose` semantic
token in your user settings:

```json
"editor.semanticTokenColorCustomizations": {
    "rules": {
        "string.prose:TRLC": "#d4d4d4"
    }
}
```

The server also marks fields and types as `declaration`, `abstract`,
`optional`, or `frozen`. Themes and customization rules can use these
modifiers, for example `property.optional:TRLC`. Editors other than
VS Code receive the same modifiers but have no coloring style setting or
command; they color TRLC files as their own theme defines.

## Why Parse Modes Exist

TRLC only checks for duplicate/clashing definitions and resolves
references *within the set of files it currently has loaded* — it has no
concept of "everything else in the repo that I haven't loaded." That
loaded set is exactly what a **parse mode** controls, and the mode you
pick is a trade-off:

- Load **too little** and cross-file references you'd expect to work
  (jump to definition, rename) come back empty, because the target file
  was never loaded into the same session.
- Load **too much** and two unrelated files that happen to reuse the same
  name (a common pattern across independent teams/directories) collide as
  a false "duplicate definition" error, even though neither file ever
  intended to interact with the other.

Parse mode picks where that boundary sits — see below for what each mode
actually loads, and the settings table for the exact setting.

## How TRLC Discovers Files

Each parse mode is a different **file-discovery strategy** — a different
answer to "starting from the file(s) I have open, what else should be loaded
into the same session?" Picking the right one is a practical trade-off
between three things: how fast typing feels, whether same-named files in
different folders can collide, and whether "Find All References"/rename see
every usage or only nearby ones.

| Mode | What gets loaded | Best for | What you'd notice if it's the wrong choice |
|---|---|---|---|
| **auto** (default) | The extension asks once per workspace folder before using a detected Bazel workspace. After consent it loads the open file's selected Bazel target; otherwise it loads open files and their imported schemas, like `workspace`. | Everyday editing, with optional target-based discovery in Bazel workspaces. | In open-files mode, references and rename can miss unopened files. Bazel mode reports query failures or missing targets rather than scanning directories. |
| **workspace** | The open file(s), plus any schema (`.rsl`) file they transitively `import` in the same workspace folder. | Everyday interactive editing — fastest mode. | "Find All References" and rename come back incomplete (files outside the open set are invisible to them). |
| **directory** | Only the other files in the *same folder* as the open file — nothing from sibling or parent folders. | Large monorepos where two unrelated teams' folders happen to reuse the same definition name. | Cross-folder references (jump to definition into another folder) come back empty. |
| **repo** | Every `.rsl`/`.trlc` file in the open file's entire workspace folder, walked recursively. | "Find All References" and workspace-wide rename — the only mode that sees every usage. | Slower to parse; two unrelated files anywhere in the folder that happen to share a name produce a false "duplicate definition" error. |
| **bazel** | The selected Bazel target for the open file and its transitive `.rsl` and `.trlc` inputs. If no Bazel workspace is found, it uses **directory** mode. | Monorepos organized into fine-grained Bazel targets, where "everything in this folder" is too broad or too narrow. | If Bazel is present but the query fails or no target references the file, TRLC reports the problem rather than scanning the directory. |

The default `auto` source is resolved by the VS Code extension. It detects
Bazel marker files without running Bazel, then asks once per workspace folder:
**Use Bazel**, **Use folder files**, or **Later**. Choosing **Use Bazel** is
consent to start Bazel; a dedicated output base starts another Bazel server
and can use several GB of memory. **Use folder files** selects `repo`.
**Later** keeps the current open-files behavior and asks again in the next
VS Code session. An explicitly configured `Trlc Server: Parse Mode` suppresses
the prompt, and a setting configured later takes precedence over an earlier
**Use Bazel** answer.

## Configuring Parse Mode

Use **TRLC: Select Scope Source…** from the Command Palette, or click the
TRLC status bar item to inspect the active scope. The picker offers
**Automatic (recommended)**, available Bazel targets, and the `repo`,
`directory`, and `workspace` sources. Choosing a Bazel target affects only
the active file; choosing a source affects its workspace folder. **Reset to
automatic** forgets that folder's source choice and the active file's target
choice. Changes rebind already-open files; they do not require reopening.

Hovering the TRLC status bar item shows the scope source, Bazel target,
file and diagnostic counts, with links to the scope details and the source
picker. Clicking it opens the scope details: a short summary, the available
actions, and the files in scope (schemas marked with a structure icon).

Choices are stored locally in VS Code `workspaceState`, separately for each
workspace folder; Bazel target choices are stored per file. They are never
written to `settings.json` or `.vscode/`. The effective precedence is: local
picker choice of a specific source, explicitly set `trlcServer.parseMode`, then
automatic detection, including a **Use Bazel** answer (a default value from the
extension manifest is not an explicit setting). Settings remain available for
users who prefer to configure a source there. See [All Settings](#all-settings)
for the setting descriptions.

### Bazel discovery

- If a VS Code workspace folder is part of a Bazel workspace, its enclosing
  Bazel root is used even when the open file is under a nested `MODULE.bazel`.
  To use the nested workspace instead, open it as its own VS Code folder.
- A rule can own a file if it directly references the file's label in the
  same Bazel package and its transitive dependencies include a source `.rsl`.
  The nearest `BUILD` or `BUILD.bazel` determines the package; a file in
  an ordinary subdirectory need not have a BUILD file of its own.
- Custom rules, including private rules instantiated by a macro, work without
  configuration. TRLC follows dependencies such as `spec` and `deps` into
  other packages and repositories for parse inputs, but does not search those
  packages for owners. `filegroup`, `genrule`, and `alias` are not owners.
- Only source `.rsl` and `.trlc` files are parsed. Generated outputs are
  not added to the scope, even if built separately. The extension never
  builds outputs to discover a scope.
- **Migrating from an older release:** remove any `trlcServer.bazel.ruleClasses`
  override (User, Workspace, or Workspace Folder) to enable automatic
  discovery. A configured list is still a strict filter on rule class names,
  not on public macro names. Use the user setting
  `trlcServer.bazel.ignoredOwnerClasses` if you only want to exclude classes.
- Rules that list the file in `srcs` are considered first. Rules that
  reference it only through another attribute, such as a test's `data`, are
  resolved only when no `srcs` rule qualifies, so opening a file doesn't
  query their dependencies. By default, the eligible target with the fewest
  parse files wins, with ties broken by target label.
  **TRLC: Select Scope Source…** lists eligible
  targets when Bazel is the active source; choosing one affects only the
  current file. The status details also offer **Choose Bazel target…** when
  there are multiple eligible targets. Target choices survive reload in VS
  Code workspace state, not in `settings.json`; choices for files that no
  longer exist are forgotten when the extension starts. Choosing a target,
  including the default one, pins it until **Reset to automatic**. If a
  selected target is deleted or no longer references the file, TRLC forgets
  the choice, uses the next eligible target, and shows one notice.
- Changes to Bazel settings and watched build files (`BUILD`, `BUILD.bazel`,
  `WORKSPACE`, `WORKSPACE.bazel`, `MODULE.bazel`, `REPO.bazel`, and `.bzl`
  files) refresh discovery and can move open files into a different target
  scope.

## All Settings

Every setting lives under `File > Preferences > Settings`, search `trlc`.
Descriptions below are the exact tooltip text VSCode shows for each
setting (from the extension's `package.json` — the single source for this
wording).

| Setting | Default | Description |
|---|---|---|
| `Trlc > Coloring: Style` | `modern` | How TRLC files are colored. Toggle it with **TRLC: Toggle Coloring Style**. Needs `editor.semanticHighlighting.enabled`. modern: prose strings (triple-quoted, Markup_String, and the configured description and summary fields) use normal text color; field names and structured values keep their colors. classic: every string uses the theme's string color. |
| `Trlc Server: Parse Mode` | `auto` | Controls file discovery unless a local scope source is chosen. auto: offer Bazel when detected, otherwise use open files and schemas; workspace: open files and schemas; directory: current directory only; repo: all TRLC files in the workspace folder; bazel: Bazel target inputs. |
| `Trlc Server: Verify` | `true` | Enable CVC5 formal verification of checks. Significantly increases parse time. |
| `Trlc Server: Exclude Patterns` | `[]` | Regex patterns matched against directory names to exclude from TRLC include scanning. The pattern `^bazel-.*$` is always applied by default. |
| `Trlc Server > Bazel: Executable` | `bazel` | Path to the bazel executable for parseMode: bazel. |
| `Trlc Server > Bazel: Rule Classes` (deprecated) | `null` | Optional strict allowlist of Bazel owner rule classes. Null enables automatic discovery; an empty list excludes every owner and shows a warning. |
| `Trlc Server > Bazel: Ignored Owner Classes` (user setting) | `[]` | Additional Bazel rule classes to exclude from automatic owner discovery. |
| `Trlc Server > Bazel: Use Shared Server` | `false` | If true, reuse the default Bazel server (faster but may interfere with your build). If false, use a dedicated output_base per workspace. |
| `Trlc Server > Bazel: Query Timeout Seconds` | `180` | Timeout (seconds) for a single 'bazel query' call. The first query against a fresh/cold Bazel server (the default unless useSharedServer is true) can take much longer than a warm-server query, especially on large repos or slow filesystems. |
| `Trlc Server > Hover: Description Component` | `description` | String field to use as the description in record hover previews. Set to an empty string to disable record previews. Schema hovers are unaffected. |
| `Trlc Server > Hover: Summary Component` | `summary` | String field shown as a short summary below the record ID in record hover previews. Set to an empty string to hide the summary. |
| `Trlc Server > Trace: Server` | `off` | Traces communication between VS Code and the TRLC language server. Set to 'verbose' and check the '[pygls] TrlcLanguageServer' Output channel to diagnose why a file isn't parsing as expected. |
| `Trlc Server: Log Level` | `warning` | Sets the verbosity of TRLC's diagnostic logging (client and server), shown in the '[pygls] TrlcLanguageServer' output channel and written to a rotating log file. This is separate from Trlc Server > Trace: Server, which only traces the LSP wire protocol. |

The Verify setting applies to every parse mode. Disabling it skips CVC5
verification, not ordinary parsing or checks on record values.

## Commands

Available via `F1` / Command Palette:

- **TRLC: Parse All** — refresh discovery and reparse open files. This
  also resets Bazel retry delays and allows current warnings to be shown again.
- **TRLC: Reset Setup** — reinstall the server's Python dependencies from
  scratch. Use this if the extension isn't starting after an update.
- **TRLC: Show Output** — open the "[pygls] TrlcLanguageServer" output
  channel (server/client logs and, if enabled, LSP wire trace).
- **TRLC: Show Files In Scope** — list every file in the active file's
  current parse scope; pick one to open it. The status bar details view also
  lists these files and marks `.rsl` schema files.
- **TRLC: Show Bazel Scope for Current File** — open the Output channel
  with the Bazel root, eligible and excluded targets, rule classes and macros,
  closure sizes, selected and published targets, and the last query outcome.
- **TRLC: Select Scope Source…** — choose Automatic, an eligible Bazel target,
  or a folder/directory/open-files source. In the status bar details, choose
  **Change scope source…** to open the same picker. **Reset to automatic**
  clears the local picker choices.
- **TRLC: Toggle Coloring Style** — switch your user setting between the
  Modern and Classic [coloring styles](#coloring-styles).

## Troubleshooting

- **Extension doesn't start / no diagnostics appear**: run **TRLC: Reset
  Setup**, then reload the window.
- **Wrong Python interpreter**: go to Settings, search for
  `python.defaultInterpreterPath`, and confirm it points at a Python
  3.10–3.13 install.
- **Unexpected "duplicate definition" errors** between same-named files in
  different folders: switch `Trlc Server: Parse Mode` to `directory`.
- **Rename or "Find All References" missing results**: these require
  `Trlc Server: Parse Mode` set to `repo`.
- **No eligible target or only excluded targets in `bazel` mode**: use
  **TRLC: Show Bazel Scope for Current File**. Check that a rule in the file's
  package directly references it, that the rule depends on a source `.rsl`,
  and that no settings filters exclude it. Use **TRLC: Show Files In Scope**
  to inspect the selected target's inputs once a scope is published.
- **Partial Bazel query results**: TRLC reports an excerpt of Bazel's error
  output and parses any usable inputs it found. A missing target is reported
  separately from a target with no TRLC inputs. Fix the Bazel error or target
  and run **TRLC: Parse All** if discovery hasn't refreshed.
- **Bazel query failed**: check the executable setting and Bazel's error.
  Timeouts and Bazel environment failures (exit code 32) retry on later parse
  activity, with delays that increase up to one minute. Other failures wait for a
  discovery refresh. An unchanged warning isn't repeated on every edit.
- **Need more detail on a parsing/scope problem**: raise `Trlc Server: Log
  Level` to `debug` and check the "[pygls] TrlcLanguageServer" output
  channel — this is the general-purpose verbosity knob and the first thing
  to try.
- Turn on `Trlc Server > Trace: Server` = `verbose` and check the same
  output channel if the problem looks like a communication issue between
  VS Code and the server specifically (not a parsing/scope problem) — this
  traces the raw LSP protocol, not TRLC's own logging.

## Using TRLC Outside VSCode

Using CLion, another JetBrains IDE, Neovim, Emacs, or another LSP-capable
editor? See the root [README](../README.md#use-with-other-editors) and the
[LSP Server User Guide](LSP_SERVER_GUIDE.md).

## Corporate / Third-Party Extensions

Building on top of this extension for internal tooling? See
[CORPORATE_INTEGRATION.md](CORPORATE_INTEGRATION.md).
