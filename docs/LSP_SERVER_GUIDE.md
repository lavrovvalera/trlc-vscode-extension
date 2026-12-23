# LSP Server User Guide

**Audience: Integrator.** For configuring `trlc-lsp` in an editor other than
VSCode. No TRLC-server-internals knowledge is assumed; familiarity with your
editor's LSP client configuration is.

`trlc-lsp` is a standalone [Language Server Protocol](https://microsoft.github.io/language-server-protocol/)
implementation for the [TRLC](https://github.com/bmw-software-engineering/trlc)
requirements language. Works with **any** LSP-capable editor (Neovim, Emacs,
Helix, JetBrains IDEs via `lsp4ij`, …).

If you're using **VSCode**, you don't need this guide — install the
extension instead and see [USER_GUIDE.md](USER_GUIDE.md). This guide is for
every other editor.

## Installation

```bash
pip install .        # from the repo root
```

This installs all required dependencies: `pygls`, `lsprotocol`, `trlc`, and
`cvc5` (via `trlc` → `PyVCG`). No extra steps needed for CVC5.

## Usage

The server communicates over **stdio** by default:

```bash
trlc-lsp            # stdio (default)
trlc-lsp --stdio    # explicit
trlc-lsp --tcp      # TCP on 127.0.0.1:5678
trlc-lsp --tcp --host 0.0.0.0 --port 9999
```

Or run as a Python module:

```bash
python -m server
```

## Editor Configuration

### Neovim (nvim-lspconfig)

```lua
local lspconfig = require('lspconfig')
local configs = require('lspconfig.configs')

if not configs.trlc then
  configs.trlc = {
    default_config = {
      cmd = { 'trlc-lsp' },
      filetypes = { 'trlc' },
      root_dir = lspconfig.util.root_pattern('.git'),
      settings = {
        trlcServer = {
          parseMode = 'auto',
          verify = true,
        },
      },
    },
  }
end

lspconfig.trlc.setup({})
```

You also need to register the filetype:

```lua
vim.filetype.add({
  extension = {
    rsl = 'trlc',
    trlc = 'trlc',
  },
})
```

## Settings

The server supports these configuration keys under `trlcServer` (sent via
`workspace/configuration`, or set in your editor's LSP client config).
Descriptions match the VSCode extension's `package.json` verbatim — the
canonical source for all of these:

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `parseMode` | `string` | `"auto"` | Controls file discovery unless a local scope source is chosen. `auto`: the VS Code extension offers Bazel when detected, otherwise uses open files and schemas; `workspace`: open files and schemas; `directory`: current directory only; `repo`: all TRLC files in the workspace folder; `bazel`: Bazel target inputs. The server itself resolves `auto` to `workspace`; the VS Code extension resolves consent and sends the effective mode. |
| `verify` | `boolean` | `true` | Enable CVC5 formal verification of checks. Significantly increases parse time. |
| `excludePatterns` | `string[]` | `[]` | Regex patterns matched against directory names to exclude from TRLC include scanning. The pattern `^bazel-.*$` is always applied by default. |
| `bazel.executable` | `string` | `"bazel"` | Path to the bazel executable for `parseMode: bazel`. |
| `bazel.ruleClasses` | `string[]` | `["_trlc_specification", "_trlc_requirement", "_trlc_rst", "_score_requirements_rule", "feature_requirements", "component_requirements", "assumed_system_requirements", "fmea"]` | Bazel rule class names (internal/private rule names from `trlc.bzl`) to include in `parseMode: bazel` discovery. Customize for third-party TRLC macros. |
| `bazel.useSharedServer` | `boolean` | `false` | If true, reuse the default Bazel server (faster but may interfere with your build). If false, use a dedicated output_base per workspace. |
| `bazel.queryTimeoutSeconds` | `number` | `180` | Timeout (seconds) for a single `bazel query` call. The first query against a fresh/cold Bazel server can take much longer than a warm-server query. |
| `hover.descriptionComponent` | `string` | `"description"` | String field to use as the description in record hover previews. Empty string disables record previews. |
| `hover.summaryComponent` | `string` | `"summary"` | String field shown as a short summary below the record ID in record hover previews. Empty string hides the summary. |
| `logLevel` | `string` | `"warning"` | Verbosity of TRLC's diagnostic logging (`debug`/`info`/`warning`/`error`). |

The legacy key `parsing` (`"partial"`/`"full"`) is still accepted for
backwards compatibility and maps to `parseMode` (`partial` → `workspace`,
`full` → `repo`), but new configs should use `parseMode` directly.

## LSP Features

- Diagnostics (errors, warnings) with source `trlc`. TRLC secondary
  locations with a known absolute file path and line number are reported as
  standard `relatedInformation`, anchored at the start of that line.
  Clients without related-location UI still receive unchanged messages.
- Completion
- Hover (user-defined descriptions)
- Go to Type Definition
- Find All References
- Document Highlights (`textDocument/documentHighlight`). Highlights the
  current file's occurrences of a record, type, field, or enum value,
  including its declaration if present. Returns an empty array for
  keywords, literals, or an unavailable or stale document parse. Uses
  standard `Text` highlights and the negotiated position encoding; works
  with VS Code and JetBrains via lsp4ij.
- Rename Symbol (`parseMode: repo` for a workspace-wide rename; otherwise scope-local)
- Semantic Tokens. Identifiers are classified from the parse; while an edit
  is waiting for the next parse, fields, record names, references, types,
  enumeration literals, and packages keep their type where the syntax alone
  is unambiguous. Dotted values such as `Color.Red` are not classified until
  the parse completes. After each new parse the server sends
  `workspace/semanticTokens/refresh` if the client advertises
  `refreshSupport`. The legend's token types are unchanged; its modifiers
  are `declaration`, `abstract`, `optional`, `frozen`, and `prose`.
  `declaration` marks where a type, field, enumeration, or record is
  defined; `abstract` marks abstract types; `optional` and `frozen` mark
  fields declared optional or frozen in the schema. `prose` marks
  triple-quoted strings and, in `.trlc` files, values of `Markup_String`
  fields and of the configured `hover.descriptionComponent` and
  `hover.summaryComponent` fields. While an edit waits for the next parse,
  only `prose` is sent, and only from triple quotes or the configured field
  names. Multi-line strings are sent as one token per line, so clients
  without multi-line token support can color them. Clients choose how to
  color the modifiers. The Modern and Classic coloring styles are a VS Code
  setting; JetBrains IDEs using lsp4ij receive the same tokens and keep
  their own semantic coloring.
- Code Actions (quick fixes for TRLC diagnostics; edits use the current open
  document version, or an unversioned edit when the document is closed)

## License

GPL-3.0-or-later
