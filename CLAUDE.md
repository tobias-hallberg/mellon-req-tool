# Mellon — orientation for Claude

A DOORS-like requirements management tool. Requirements live as XML files in a git repo, so versioning, branching, diffs, and review come for free. The library, MCP server and PySide6 GUI are all feature-complete, and a frozen Windows installer is built from `mellon/packaging/`. v0.5.2 is the current release; see `mellon/CHANGELOG.md`.

**The Python package is one directory deep**, in `mellon/`. Run all `uv` commands from there, not from this outer directory.

> Note: the outer working directory and the Python package share the name `mellon`, so the package source sits one level down at `mellon/mellon/`. (The project was formerly named `req-tool` / `reqtool`; you may still see that name in older memories or git history.)

## Repo layout

```
./                              <-- you are here (outer working dir, repo root)
├── CLAUDE.md                   <-- this file
├── README.md                   overview, install, quickstart
├── LICENSE                     copy of mellon/LICENSE, so GitHub detects the license
├── .gitattributes              LF line endings, as TEAM.md recommends
├── .github/workflows/
│   ├── ci.yml                  CI: ubuntu + windows tests, wheel smoke job
│   └── installer.yml           Windows installer build (manual, or v* tag → draft release)
├── docs/                       how Mellon specifies itself: specification.md, definitions.md, open-questions.md,
│                               architecture.md, failure-analysis.md (not a Mellon document)
├── MELLON-<AREA>-SRS/          Mellon's own requirements, one document per area (STORE, EDIT, CHECK, TRACE,
│                               VER, PDF, MCP, GUI); checked by mellon-check in CI
├── MELLON-<AREA>-STS/          Mellon's own test cases; each verifies its area's SRS
├── tools/                      cloud-setup.sh (cloud environment setup); spec/ (released.py runs MCP calls on a
│                               released build; render_srs.py renders each SRS to Markdown)
├── mellon/                     the actual Python package
│   ├── README.md               short entry point
│   ├── INSTALL.md              installer, MCP client config, dev env setup (uv, Python 3.12)
│   ├── USAGE.md                on-disk format, schema rules, suspect workflow
│   ├── STATUS.md               authoritative current state + file map
│   ├── SCALING.md              measurements at scale, and the work that remains
│   ├── CHANGELOG.md            per-release changes (Keep a Changelog)
│   ├── TEAM.md                 team routine: setup, pull/F5/edit/commit/push, conflicts
│   ├── LICENSE                 GPL-3.0-or-later (packaged into the wheel and installer)
│   ├── pyproject.toml / uv.lock
│   ├── src/mellon/             source
│   ├── tests/                  pytest suite
│   ├── benchmarks/             scale benchmarks (not packaged, not run in CI)
│   ├── packaging/              Windows installer: build.ps1, mellon.spec, mellon.iss, notices
│   └── tools/                  (gitignored) a place to keep a tectonic binary; set MELLON_TECTONIC to it
├── req-test.bundle             test fixture (committed)
└── req-test/                   unpacked fixture (.gitignored, auto-cloned)
```

## Read these before exploring code

- `mellon/STATUS.md` — what's built, what's deferred, full file map. Read this first.
- `mellon/CHANGELOG.md` — what changed per release, including the 0.2.0 upgrade notes.
- `mellon/USAGE.md` — on-disk format, schema/folder rules, validation rules, suspect-link workflow.
- `mellon/TEAM.md` — how a team uses Mellon with an external git client.
- `mellon/INSTALL.md` — env setup if anything's broken.

## Common commands

All run from inside `mellon/`:

| Command | Purpose |
|---|---|
| `uv sync` | Install/update env from `uv.lock` |
| `uv run pytest` | Run the full suite (~1500 tests; clones fixture on first run; set `QT_QPA_PLATFORM=offscreen` for headless GUI tests) |
| `uv run mellon-check --repo-root ..` | Pass/fail gate over load errors, validation and link states: exit 0 clean, 1 problems, 2 unusable root. CI runs it |
| `uv run mellon-mcp [--repo-root <path>] [--read-only]` | MCP stdio server (47 tools). The root defaults to `$CLAUDE_PROJECT_DIR`, then the cwd, and must be the root of a full git clone (otherwise exit 2) |
| `uv run mellon-gui [path]` | PySide6 GUI (Project Explorer + per-doc Document Editor windows) |
| `powershell -ExecutionPolicy Bypass -File packaging\build.ps1` | Build `build\Mellon-Setup-<version>.exe` (needs uv, git, Inno Setup 6.3+, internet) |

## Module map (`mellon/src/mellon/`)

| File | What lives there |
|---|---|
| `schema.py` | Frozen dataclasses: `Document`, `Metadata`, `Attribute`, `OutlineNode`, `RequirementObject`, `Link`, `Table`/`TableRow`/`TableColumn`/`TableCell`; `table_geometry_errors` (shared tiling check) |
| `loader.py` | XML → `Document`. Keeps parsed files while their modified time and size stay the same, so only changed files are re-parsed |
| `validator.py` | Structural checks |
| `editor.py` | **Every mutation lives here** — single source of truth for create/edit/delete/move/link. Atomic LF writes, text sanitiser, `_child_path` path guard |
| `suspects.py` | `scan_document`, `scan_repo`, `ack_all` |
| `link_index.py` | `current_hashes`: every object's last commit from one history walk, following `last_commit_for_paths`' rule. Answers are kept per commit, so they can't go stale, and in `.git/mellon-link-index.json`. `from_scratch` ignores them, for `mellon-check` |
| `trace.py` | Recursive up/down traversal, cycle-safe |
| `repo.py` | Multi-doc discovery at any folder depth (`discover_documents`, `find_document`: documents can sit in grouping folders, ids stay unique), `load_all` + `DocLoadError` (failed docs, and both halves of a duplicate id, are reported, not dropped), cross-doc incoming links, `folders_fingerprint`/`doc_folder_names` staleness helpers |
| `git_ops.py` | `pygit2` wrappers (`check_repo_root`, `last_commit_for_paths`, `commit`, `discard_paths`, `show_blob_at`, `blob_id_at`, `log_for_path`, `head_summary`, `dirty_paths_under`, `current_issue`, `create_issue_tag`) |
| `check.py` | `mellon-check`: the CI gate (load errors, validation, suspect and broken links) |
| `filter.py` | Saved-filter engine: `evaluate(doc, filt)`, operators per attribute kind |
| `coverage.py` | `coverage_report` (direct + transitive, headings-aware) |
| `docmap.py` | Document map content and layout, no Qt: `build_map` (a box per document with row, counts and suspect count; a line per document and parent with link types, coverage and suspect count), `layout` (rows, crossing-free order, routes that pass between boxes), `DocumentMap.lineage` |
| `search.py` | `search_objects`: case-insensitive substring scan with ranked hits |
| `textlists.py` | Bullet and numbered lists in a description (no Qt): `items` (kind, list level, marker as typed), and the line edits behind the list keys and actions (`press_enter`, `shift`, `toggle`, `renumber`) |
| `diff.py` | `compare_document(repo_root, doc_id, ref_a, ref_b)`: what changed between two versions (git refs or `WORKING_COPY`): added, deleted, modified, moved, link reviewed, with field deltas and both states. `document_versions` / `default_versions` feed the Compare dialog |
| `merge.py` | Resolve a git merge that stopped with conflicts in documents: `pending`, `plan`, `resolve`. Renumbers the later of two objects created under one id (with their links), merges objects per field, link files as sets and outlines by position; only same-field conflicts go to the user (with trace context). GUI: Project Explorer banner + `MergeDialog` |
| `export.py` | LaTeX/PDF export via Jinja2 + tectonic (`templates/syrs/`); tectonic lookup `MELLON_TECTONIC` → `<exe-dir>/tools` → PATH (`programs.which`), never inside the repository or directly in the start folder. Figures are rendered by draw.io (`export.pdf(doc, folder=…)`) |
| `programs.py` | `which` and `allowed`: find the PDF program and draw.io in absolute `PATH` entries only, leaving out the repository and the start folder, so a program committed to a repository never runs |
| `drawio.py` | draw.io desktop integration (stdlib + lxml only — the frozen MCP exe has no Qt): `find_drawio` (`MELLON_DRAWIO` → Windows install dirs → PATH), `is_drawio_svg`, `BLANK_DRAWIO_SVG`, `open_in_drawio`, `qt_svg` (QtSvg-friendly rewrite: `light-dark()` colours, HTML labels), `export_pdfs` (one batch CLI run → cropped vector PDFs) |
| `mcp/server.py` | FastMCP stdio server, 47 tools (14 read / 27 write / 6 git+review) |
| `mcp/serialize.py` | dataclass → JSON-serializable dicts |
| `service/` | Cache (incl. load errors, HEAD-keyed suspect scans), document service, error/result types shared by GUI + MCP |
| `gui/app.py` | `QApplication` entrypoint; installs the excepthook (log at `%LOCALAPPDATA%\mellon\mellon\logs\mellon-gui.log`) and opens a `ProjectExplorerWindow` |
| `gui/background.py` | `Job`: runs a function on a daemon thread and reports progress, result or error as Qt signals on the GUI thread; cancellable. Used to open a repository and for the document map's suspect scans |
| `gui/project_explorer_window.py` | Top-level window: list of docs + open editors. Double-click opens a `DocumentEditorWindow` |
| `gui/main_window.py` | `DocumentEditorWindow` — three-pane editor for a single document |
| `gui/controller.py` | `RepoController` (load, selection, Qt signals) |
| `gui/text_lists.py` | Lists in the Document Editor: `fill_document`/`list_document` lay a description out with hanging indents for the grid; `handle_key`, `toggle_list`, `add_list_actions` are the description editors' Enter/Tab/Shift+Tab, Bullets/Numbering and context menu |
| `gui/plain.py` | Shows repository and git text as plain text: plain labels, `text` for tooltips and the static message-box and input-dialog functions, `esc` for labels that are rich on purpose. Use it for any text read from the repository |
| `gui/theme.py` | `ThemeManager` singleton (dark/light tokens, `QPalette` + QSS) and `build_theme_menu` helper shared by both windows |
| `gui/delegates.py` | Per-column grid delegates: state gutter, id, multi-line description (+ table preview rendered by `InlineTableWidget`), attribute-kind aware editor |
| `gui/models/` | `ProjectTreeModel`, `OutlineModel`, `ObjectsGridModel` |
| `gui/widgets/` | `DocumentMapPane` (document_map.py): the Project Explorer's map on a `QGraphicsView`, built by the explorer from `DocumentService.document_map`. `InlineTableWidget` — in-place editable table grid (cell-text editing), opened as the description-column editor for table objects; structural controls (add/delete row+col, merge/split, header, alignment, insert/remove) live in the toolbar **Table** dropdown, which drives the live editor |
| `gui/panels/` | `OutlinePane` (left), `GridPane` (center), `RightPane` tabs (`Inspector` + `History`) |
| `gui/dialogs/` | `LinkPicker`, `TraceView`, `CommitDialog`, `CompareDialog`, `DocumentPropertiesDialog`, filter + view manager dialogs |

Outside `src/`, **`mellon/packaging/`** holds the Windows installer:
- `build.ps1` builds it with PyInstaller onedir and Inno Setup.
- `mellon.spec` defines `mellon.exe` (GUI, windowed) and `mellon-mcp.exe` (console).
- `mellon.iss` is the Inno Setup script (per-user install to `%LOCALAPPDATA%\Programs\Mellon`).
- `launch_gui.py` / `launch_mcp.py` are the entry scripts.
- `THIRD-PARTY-NOTICES.txt` ships with the installer.

The installer bundles tectonic 0.17.0 and a pre-warmed TeX cache.

Tests mirror the layout: one `tests/test_<module>.py` per source module. `tests/conftest.py` auto-clones `req-test.bundle` into `../req-test/` on first run.

## Conventions

- **DOORS terminology.** When naming object types, attributes, statuses, link types, or other domain vocabulary, use IBM DOORS conventions over generic alternatives (e.g. `Information` over `Text`, `Heading` over `Section`). The user's mental model is DOORS-shaped.
- **Editor mutates, caller commits.** Every function in `editor.py` writes files but never commits. The GUI commits via an explicit dialog; the MCP server has a separate explicit `commit_changes` tool.
- **Two-commit suspect-link rule is intentional.** A file cannot record its own commit's hash, so revising a parent and re-acking children always takes two commits. This is the design — don't try to "fix" it.
- **One test file per source module.** Match the existing pattern when adding tests.
- **Mellon specifies Mellon.** `docs/specification.md` is the rulebook; read it before touching a spec document. In short:
  - New behaviour is written as a requirement in its area's `MELLON-<AREA>-SRS` before it is built. Every area's existing behaviour is specified, and every built requirement has a test case.
  - A requirement says exactly one of shall, should or could. It has `level: High` (Mellon is one program, so one level), a build-state `status` (Proposed, Accepted, Implemented, Deferred, Withdrawn) and a `rationale` that starts with its source (`as implemented:`, `stakeholder:`, `analysis:`, `derived:`, `parent:`).
  - Requirements are implementation-free: they must survive a rewrite in another language or a replaced exporter, so they never name modules, libraries or pytest. Terms come from `docs/definitions.md` only.
  - Edit the documents with a **released** Mellon build (GUI or MCP server), not the development build and not by hand. `tools/spec/released.py` runs a list of MCP tool calls on the released server (the installer's on Windows, `/opt/mellon-release/bin/mellon-mcp` elsewhere). Rules files (`<doc>.rules.xml`) have no tool, so they're the one thing edited by hand.
  - A `MELLON-<AREA>-STS` test case is written in product terms, links `verifies` to its requirements, and lists its pytest node ids in `automated-tests`. Add those links only after the requirements are committed, or `mellon-check` reports them as suspect.
  - `tests/test_mellon_spec.py` fails when a listed node id names no test, a requirement doesn't say exactly one keyword, or an Accepted or Implemented requirement has no test case. So rename or delete a test together with its test case. That file is the one test not tied to a source module.
- **Folder name = manifest id.** A document's folder name must match its manifest's `id` attribute, and an object file's stem must match its `<object id>`.
- **Outgoing links only on disk.** `links/<id>.xml` files hold *outgoing* links from object `<id>`. Incoming links are computed by scanning the whole repo.
- **Canonical 2-space XML indentation** is applied on write via `lxml.etree.indent`. First edit of a hand-authored file may collapse decorative blank lines — expected, one-time.

## Cloud sessions (claude.ai/code)

The cloud environment's setup script is `tools/cloud-setup.sh`, pasted into the environment's settings. It installs the Qt libraries for offscreen GUI tests, the PDF program (tectonic 0.17.0, on `PATH`), Python 3.12, and the released Mellon at `/opt/mellon-release/bin`.

- First `uv sync --all-groups` in `mellon/`. Run the tests with `QT_QPA_PLATFORM=offscreen uv run pytest -n auto`.
- The VM is Linux. Windows behaviour (drive and share paths, the installer, the frozen exe) and draw.io figures are checked on Windows: CI's Windows job, or locally.
- Mellon's own documents: through `tools/spec/released.py` only, never `uv run mellon-mcp`. `tools/spec/render_srs.py OUT_DIR` renders each SRS to one Markdown file for a reviewing agent.
- The review checklists that `docs/specification.md` refers to come from a private framework that a cloud session can't reach, so the review views (requirements, failure analysis, code, blind tests) run locally. Fixes, tests, test cases, mutation testing and requirement citations can run in the cloud.
- Work on a branch and push it. Don't push to `main` or `develop`, and open a PR only when asked.
- This repository is public: no personal emails, local paths or machine names in what you commit.

## Fixture

The `req-test/` directory is a separate git repo committed as `req-test.bundle`. Tests find its commits by message through the `fixture_commit` fixture in `tests/conftest.py`, never by hash, so rewriting that history only means keeping the commit messages and re-pointing the `ack="<hash>"` values in its link files. To refresh after editing the fixture:

```
git -C req-test bundle create ../req-test.bundle --all
```

`conftest.py` only clones the bundle when `req-test/` is missing, so delete `req-test/` after pulling a new bundle.
