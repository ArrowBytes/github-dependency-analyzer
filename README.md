# GitHub Dependency Intelligence Analyzer

**Try it:** [example reports online](https://arrowbytes.github.io/github-dependency-analyzer/)
(flask, requests, express, a full-stack monorepo, …) ·
**Run it on any repository:** [two-minute setup](#2-setup)

Paste the link to a public GitHub repository and get an **evidence-based list of the direct
dependencies** of its Python and Node.js projects. Each dependency shows where it was declared,
locked, imported or used in Docker, how sure the tool is and why, plus a JSON file, an HTML
report and two graphs.

The repository is **never cloned** and its code is **never run**. The tool only asks GitHub for
the repository's details, its file list and the specific files it needs.

---

## Contents

1. [What it does](#1-what-it-does)
2. [Setup](#2-setup)
3. [Running it](#3-running-it)
4. [Options and YAML config](#4-options-and-yaml-config)
5. [Architecture](#5-architecture)
6. [Data model](#6-data-model)
7. [Supported files](#7-supported-files)
8. [Reconciliation rules](#8-reconciliation-rules)
9. [Confidence scoring](#9-confidence-scoring)
10. [Observation codes](#10-observation-codes)
11. [Error and issue codes](#11-error-and-issue-codes)
12. [Limitations and assumptions](#12-limitations-and-assumptions)
13. [Testing](#13-testing)
14. [Sample outputs](#14-sample-outputs)
15. [Design decisions](#15-design-decisions)
16. [Future work](#16-future-work)
17. [AI usage](#17-ai-usage)

---

## 1. What it does

**In plain words:** a *dependency* is someone else's code a project uses, such as `flask` or
`react`. The tool collects four kinds of clue (*evidence*) about each one, checks whether they
agree, and reports what it found.

| Clue | Comes from | Example |
|---|---|---|
| **Declared** | a manifest (the project's "shopping list") | `flask>=3.0` in `pyproject.toml` |
| **Resolved** | a lockfile (the "receipt" of what was installed) | `flask 3.1.2` in `uv.lock` |
| **Observed** | an import in the source code | `from flask import Flask` in `app.py` |
| **Infrastructure** | a Dockerfile or Compose file | `FROM python:3.12-slim` |

For each **direct (Level-1) dependency** of each project it reports:

- a **status**: Declared and observed, Declared but not observed, Observed but not declared,
  Conflicting declaration, Unable to determine, or Declared (infrastructure);
- a **version certainty** (Exact / Constrained / Unbounded / Conflicting / Unknown) and where
  the version came from;
- a **confidence** level (High / Medium / Low), with a score and its breakdown;
- a **scope** (runtime, dev, test, optional, peer, build) and a **category** (framework,
  library, tool, type definitions, container image, service, unknown);
- every piece of **evidence**: the file, line number, the line itself and a link to that exact
  line on GitHub, at the analyzed commit.

It also produces **observations** (housekeeping notes such as "no lockfile" or "mutable
`latest` tag"), an **overall analysis confidence** with its reasons, a list of **limitations**,
and two **graphs**: project → dependency, and file → dependency.

Every run is pinned to one **commit SHA** (a permanent ID of one version of the repository),
so the results describe exactly that version, even if the branch moves on.

## 2. Setup

You need **Python 3.11 or newer**, because the TOML reader `tomllib` became part of Python in 3.11.

```bash
git clone <this repository> && cd dependency-analyzer
python3.13 -m venv .venv          # any Python 3.11 or newer
source .venv/bin/activate
pip install -r requirements.txt   # pinned versions
cp .env.example .env
```

### GitHub token (recommended)

Without a token GitHub allows only 60 API calls per hour. A run uses about 3 to 5 REST calls,
because file contents come from `raw.githubusercontent.com`, which is not counted. A token
raises the limit to 5,000 calls per hour.

1. On GitHub, go to **Settings → Developer settings → Personal access tokens → Fine-grained
   tokens → Generate new token**.
2. Under **Repository access**, choose **Public repositories (read-only)**. The token needs no
   other permissions.
3. Put it in `.env` as `GITHUB_TOKEN=github_pat_...`.

`.env` is listed in `.gitignore`, so the token is never committed. The token is never shown on
the page, printed or written to any output. Without a token the app still works and shows a
limitation about the 60-calls-per-hour limit.

## 3. Running it

```bash
flask --app app run               # then open http://localhost:5000
```

On macOS, AirPlay Receiver may already use port 5000. Use another port in that case:
`flask --app app run --port 5001`.

On the page:

1. Paste a link such as `https://github.com/pallets/flask`. Links like `…/tree/<branch>`,
   `…/blob/<ref>/<path>`, `.git` endings and `www.` are understood. An obviously wrong link
   gets a red message right away, without contacting the server.
2. Optionally open **Advanced options** (see [section 4](#4-options-and-yaml-config)).
3. Click **Analyze**. A spinner shows while it runs: a few seconds for a small repository,
   about 45 s for a very large one such as `vitejs/vite`.
4. The results appear as stacked sections:
   - the snapshot stamp (repository, branch, commit, dates);
   - **Download JSON** / **Download HTML report**;
   - the summary with the overall confidence and its reasons;
   - limitations, including the "not proof" disclaimer and any problems met while reading files;
   - the projects;
   - the dependency table (click a row to see its evidence, each item linked to its GitHub line);
   - the observations;
   - both interactive graphs.

Each run is saved in `output/<owner>_<repo>_<shortsha>_<YYYY-MM-DD_HHMM>/`:

```
analysis.json              the complete findings (schema_version "1.0")
report.html                self-contained report: opens offline, e.g. as an e-mail attachment
graphs/overview.png|svg    repository → projects → dependencies
graphs/project_<id>.png|svg  one picture per project that has dependencies
```

There is no command-line interface for the analyzer itself; the web page is the interface.
`scripts/run_samples.py` reruns the test scenarios (see [section 14](#14-sample-outputs)).

### API

| Route | What it does |
|---|---|
| `GET /` | the page |
| `POST /api/analyze` with `{"url": "...", "options": {...}}` | runs one analysis and returns the result JSON plus `run: {id, files}`. On failure: `{error: {code, severity, message, hint}}` with an HTTP status ([section 11](#11-error-and-issue-codes)) |
| `GET /download/<run_id>/<file>` | one saved file of a run, as a download. Only `analysis.json`, `report.html` and `graphs/*.png|svg` are served; any other path returns 404 |

## 4. Options and YAML config

Every setting has a default. The settings are combined in this order, where a later source
overrides an earlier one:

**built-in defaults < YAML config file < options from the page (or the API request)**

| Option | Default | Meaning |
|---|---|---|
| `include_dev` | `true` | `false` hides dependencies whose scopes are all dev / test |
| `include_tests` | `true` | `false` skips test files (`tests/`, `test_*.py`, `*.spec.ts`, …) and test-only rows |
| `analyze_imports` | `true` | `false` reads no source code: nothing can be "observed" |
| `ecosystem` | `auto` | `auto`, `python` or `node` |
| `output` | `both` | `both`, `json` (analysis.json only) or `report` (report.html + images) |
| `max_source_files` | `500` | source files scanned per run (1–5000) |
| `max_file_size_mb` | `1` | larger source files are skipped (0.001–20) |
| `max_manifest_size_mb` | `20` | larger manifests / lockfiles are skipped (0.001–100) |
| `subfolder` | `""` | only analyze this folder, e.g. `backend` |
| `ignored_dirs` | `node_modules`, `.git`, `venv`, `.venv`, `env`, `dist`, `build`, `__pycache__`, `site-packages`, `vendor`, `.tox`, `.next`, `coverage` | folders never analyzed |

The page's **Advanced options** cover the first eight of these. Wrong names, types or values
stop the run with `InvalidConfig` and a hint.

**YAML files.** `config/default.yaml` is loaded on every run and documents every option. To use
another file, add `ANALYZER_CONFIG=config/<file>.yaml` to `.env` and restart the app. The page's
Advanced options then start from that file's values. YAML is read with `yaml.safe_load`, so a
config file can never run code. The examples list only what they change:

| File | What it sets |
|---|---|
| [`config/default.yaml`](config/default.yaml) | every option at its default, with comments |
| [`config/python-only.yaml`](config/python-only.yaml) | `ecosystem: python` |
| [`config/node-only.yaml`](config/node-only.yaml) | `ecosystem: node` |
| [`config/no-dev.yaml`](config/no-dev.yaml) | `include_dev: false`, `include_tests: false` (what the app needs to run) |
| [`config/no-imports.yaml`](config/no-imports.yaml) | `analyze_imports: false` (dependency files only; fast, overall confidence Low) |
| [`config/strict-limits.yaml`](config/strict-limits.yaml) | 100 source files, 0.25 MB per file, 5 MB manifests, also ignores `docs/` and `examples/` |

## 5. Architecture

**The pipeline.** Each step is one module. The engine is one function,
`analyze(url, config, client) -> AnalysisResult`, which knows nothing about Flask.

```mermaid
flowchart LR
    A[URL] --> B[url_parser<br/>validate]
    B --> C[github_client<br/>repo check, commit SHA,<br/>file tree]
    C --> D[discovery<br/>projects + their files]
    D --> E[manifests<br/>download + parsers]
    D --> F[sources<br/>download + scanners]
    E --> G[Evidence]
    F --> H[mapping<br/>import → package]
    H --> G
    G --> I[reconcile<br/>status, version,<br/>confidence, category]
    I --> J[observations]
    J --> K[summary + graphs]
    K --> L[output<br/>JSON, report, images]
```

**Two rules keep it simple and testable:**

- **Parsers and scanners only produce `Evidence`.** They make no decisions, and they never crash:
  bad input becomes an `Issue`, and the run continues.
- **One reconciler makes every decision.** It groups evidence into one `Dependency` per project,
  ecosystem and normalized name, then decides its status, version, confidence, scope and category.

All GitHub access goes through one `GitHubClient`. Tests replace it with `FakeGitHubClient`,
which serves a mini-repository from a local folder, so the tests run offline.

### Module map

| Path | Role |
|---|---|
| `app.py` | Flask: the page, `POST /api/analyze`, downloads. A thin wrapper around the engine |
| `analyzer/pipeline.py` | `analyze()`: runs every step and collects limitations |
| `analyzer/config.py` | `AnalysisConfig`, YAML loading, validation |
| `analyzer/errors.py` | fatal errors (`AnalyzerError` subclasses) with HTTP status and hint |
| `analyzer/url_parser.py` | checks the link; extracts owner, repo and optional ref |
| `analyzer/github_client.py` | the only network code: pre-flight rate check, repo, commit, tree, raw files (retries, 8 parallel downloads, size checks) |
| `analyzer/discovery.py` | finds projects, workspaces, lockfiles, sources, test files, Docker files; applies limits |
| `analyzer/manifests.py` | downloads dependency files (following `-r` / `-c` includes) and calls the right parser |
| `analyzer/parsers/` | one parser per file type (`python_*`, `node_*`, `docker.py`); `common.py`, `npm_spec.py` helpers |
| `analyzer/sources.py` | downloads the chosen source files and runs the scanners |
| `analyzer/scanners/` | `python_imports.py` (incl. notebooks, uses `ast`), `js_imports.py`, `tsconfig.py` (path aliases) |
| `analyzer/normalize.py` | one spelling per name (PEP 503, npm, Docker images) |
| `analyzer/mapping.py` | import name → package; standard library, built-ins and local modules |
| `analyzer/reconcile.py` | groups evidence, decides status and version certainty |
| `analyzer/conflicts.py` | do the version clues agree? (`packaging` / `semantic_version`) |
| `analyzer/confidence.py` | confidence level, score and breakdown |
| `analyzer/categories.py` | scope + category = purpose |
| `analyzer/observations.py` | OBS-01 … OBS-13 |
| `analyzer/summary.py` | summary numbers and overall analysis confidence |
| `analyzer/graphs.py` | project graph and evidence graph as nodes + edges |
| `analyzer/output/` | `json_writer.py`, `html_report.py`, `images.py`, `run_folder.py`, `palette.py` |
| `data/*.yaml` | lookup lists: `import_map`, `frameworks`, `tools`, `services`, `node_builtins`, `npm_bins` |
| `templates/`, `static/` | the page, the report template, styles, `graphs.js` (shared by page and report), vendored vis-network |
| `scripts/` | `run_samples.py` (samples + test sheet) |

## 6. Data model

All shapes are Python dataclasses in `analyzer/models.py`. They are turned into JSON with
`dataclasses.asdict`.

| Shape | Main fields |
|---|---|
| **Evidence** (one clue) | `kind` (declared / resolved / observed / referenced / infrastructure), `raw_name`, `version_spec`, `file_path`, `line`, `line_text`, `file_url`, `project_id`, `scope`, `source_type`, `tags` (optional, type-only, dynamic, test, lock-entry, git, local, …), `cell` (notebooks), `mapping` |
| **Dependency** (one row) | `name` (normalized), `ecosystem`, `project_id`, `scopes`, `status`, `observed`, `version_certainty`, `version_source`, `resolved_version`, `declared_specs`, `confidence`, `confidence_score`, `confidence_breakdown`, `category`, `purpose`, `conflicts`, `notes`, `evidence[]` |
| **Project** | `id` (`"<ecosystem>:<folder>"`, e.g. `python:backend`), `path`, `ecosystem`, `manifests`, `lockfiles`, `docker_files`, `source_files` (scanned) / `source_files_total`, `workspace_root`, `info` (engines, packageManager), `transitive_ignored_count` |
| **Observation** | `code`, `severity`, `project_id`, `dependency`, `message`, `evidence` (links) |
| **Issue** (non-fatal problem) | `code`, `severity`, `file`, `message`, `hint` |

**`analysis.json`** (`schema_version` `"1.0"`) has these sections, in this order:

| Section | Holds |
|---|---|
| `snapshot` | owner, repo, branch, sha, commit date, analyzed_at, stamp |
| `config` | the settings used |
| `summary` | project types and count, monorepo + reason, files examined / skipped, counts by status, confidence and observation severity, overall confidence + reasons, API calls used / left, `incomplete` + missed files |
| `projects` | one entry per project |
| `discovery` | Docker files at repository level, files found but not analyzed, the discovery log |
| `dependencies` | one entry per row, with all its evidence |
| `observations` | the observations |
| `graphs` | `project` and `evidence`, each as nodes + edges |
| `limitations` | sentences describing what limits this run |
| `issues` | non-fatal problems met while reading files |

## 7. Supported files

| Ecosystem | Manifests | Lockfiles | Source code |
|---|---|---|---|
| **Python** | `requirements*.txt` (also `requirements/*.txt`, `-r` / `-c` includes), `pyproject.toml` (PEP 621, optional-dependencies, PEP 735 `[dependency-groups]`, `[build-system]`, Poetry, uv), `Pipfile`, `setup.py` (read with `ast`, never run), `setup.cfg` | `Pipfile.lock`, `poetry.lock`, `uv.lock` | `.py`, `.ipynb` (code cells) |
| **Node.js** | `package.json` (dependencies, dev, peer, optional, bundle; `scripts` references; workspaces) | `package-lock.json` / `npm-shrinkwrap.json` (v1–v3), `yarn.lock` (v1 and Berry), `pnpm-lock.yaml` (v5, v6, v9) | `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.cjs`; `tsconfig.json` / `jsconfig.json` path aliases |
| **Docker** | `Dockerfile`, `Dockerfile.*`, `*.dockerfile` (`FROM`, `ARG`, `RUN pip/npm install`), `docker-compose*.yml`, `compose*.yml` (`image`, `build`, `${VAR:-default}`) | image digests (`@sha256:`) | — |

**Projects.** A project is a folder plus an ecosystem. A folder with both Python and Node markers
gives two projects. npm / yarn / pnpm / lerna **workspaces** are expanded, and their members
share the root lockfile. Docker files attach to the nearest project, or to a repository-level
`infrastructure:.` group.

**Found but not analyzed.** These files are listed in the results, never silently ignored:
`environment.yml`, `bun.lock` / `bun.lockb`, `.vue` / `.svelte`, PDM-only sections and similar.

**Line numbers.** Line-based files (`requirements.txt`, Dockerfiles, `yarn.lock` v1, source code)
have exact line numbers. For TOML, JSON and YAML files the line is found by searching the text
for the entry, so it is best-effort.

## 8. Reconciliation rules

Evidence is grouped by **(project, ecosystem, normalized name)**. Normalized means one spelling
per package:

- Python: PEP 503 (lowercase, runs of `-_.` become `-`).
- npm: lowercase, keeping the `@scope/` part.
- Docker: `docker.io/` and `library/` removed.

Every original spelling is kept in the evidence.

**Import → package mapping** (`analyzer/mapping.py`):

1. Imports of the standard library, Node built-ins and the project's own modules are local:
   they never become rows.
2. A matching name, after normalization, maps to that package.
3. Otherwise a swap of `_` and `-` is tried.
4. Otherwise `data/import_map.yaml` is used: 109 Python names plus 13 namespace rules
   (`google.*`, `azure.*`, …), e.g. `yaml → pyyaml`,
   `cv2 → opencv-python`, `PIL → pillow`, `sklearn → scikit-learn`.
5. Otherwise the import is "mapping uncertain": the row gets Low confidence and a note.

**Conflict check.** Two exact versions differ, or an exact version (from a lockfile or a pin)
does not satisfy a declared range. For Node, a **stale lockfile** counts too: `package.json`
asks for a range the lockfile never recorded (it was edited without reinstalling), and the
version the lockfile installed is outside that range (e.g. `"dotenv": "^15.0.0"` with 16.4.7
locked). A stale entry that still fits the new range is only reported as out of date (OBS-03).
Python ranges are checked with `packaging.specifiers`, and npm ranges with
`semantic_version.NpmSpec`.

**Status** (the first rule that matches wins):

| # | Condition | Status |
|---|---|---|
| 1 | a version conflict | Conflicting declaration |
| 2 | declared and observed (an import or a `package.json` script reference) | Declared and observed |
| 3 | declared, not observed, imports enabled and the project's source was scanned | Declared but not observed |
| 4 | observed, not declared | Observed but not declared |
| 5 | anything else (imports off, only dynamic or malformed evidence, …) | Unable to determine |
| — | container images and Compose services | Declared (infrastructure) |

"Declared but not observed" is **not proof the dependency is unused**. Dynamic loading,
generated code, unsupported files or incomplete inspection may explain it. The page and the
report say so. Tools, plugins, `@types` packages and peer dependencies that are not observed get
an extra note: such packages are commonly used without being imported.

**Version certainty** (first match wins):

| Certainty | When |
|---|---|
| Conflicting | the conflict check failed |
| Exact | a lockfile version, an `==` pin (in the manifest or a constraints file), a git commit SHA or an image digest (`version_source` says which) |
| Constrained | a range (`>=2`, `^1.2`, also in a constraints file), or an image tag |
| Unbounded | declared with no version, `*`, `latest`, a git branch or tag |
| Unknown | nothing usable (e.g. `${VAR}`, a local path, `workspace:`), or not declared at all (only imported; `version_source` "not declared") |

**Scope** comes from the declaring section(s), and all of them are kept. A package that is only
observed gets `test` if it is seen only in test files, otherwise `runtime (inferred)`. **Category**
comes from the lists in `data/`: `frameworks.yaml` gives framework, `tools.yaml` gives tool,
`services.yaml` gives service, `@types/*` gives type definitions, a Docker `FROM` gives container
image, an unmapped import gives unknown, and anything else is a library. `purpose` combines
the two, e.g. "runtime framework".

**Lockfile-only names** (indirect, transitive packages) are not rows. Each project counts them
in `transitive_ignored_count`.

## 9. Confidence scoring

Each dependency gets a **level** from fixed written rules, and a **score** for detail.

| Level | When | Score band |
|---|---|---|
| **High** | declared, an exact lockfile version (or image digest), observed and no conflict | 80–100 |
| **Medium** | everything between High and Low | 50–79 |
| **Low** | observed only (not declared), import mapping uncertain, no version evidence, or a version conflict | 0–49 |

The score adds up the points of the clues found:

| Clue | Points |
|---|---|
| Declared in a manifest (or a Dockerfile / Compose file) | 30 |
| Version from a lockfile, or an image digest | 30 |
| Exact pin in the manifest (also a git commit or a constraints-file pin) | 15 |
| Version range in the manifest, or an image tag | 10 |
| Observed: a static import, or a container image in use | 30 |
| Observed indirectly: a dynamic import, a `package.json` script, or used `@types` | 15 |
| Consistent: no version conflict | 10 |

The total is **kept inside the level's band**, and the breakdown is always shown. For example:
`Medium 79 = declared 30 + range 10 + imported 30 + consistent 10 = 80 (no lockfile version → capped at Medium)`.
The points live in `analyzer/confidence.py`, and the report's "How we score" table is built
from the same constants.

### Overall analysis confidence

The whole run gets a level too, and its reasons are always listed:

- **Low** if imports were disabled, the file tree was truncated, the run is INCOMPLETE (a file
  could not be downloaded), or more than 25% of the rows are Low / Unable to determine.
- Otherwise **Medium** if: the source-file cap was reached; files were skipped as too large or
  not text; files were found but not analyzed; or a project has no lockfile (OBS-02 warning).
- Otherwise **High**.

## 10. Observation codes

These are **dependency-management observations, not vulnerability findings**. They are
deterministic: sorted by project, then severity, code and name.

| Code | Fires when | Severity |
|---|---|---|
| OBS-01 | declared with no version constraint | warning (info if a lockfile or constraints file pins it) |
| OBS-02 | manifest but no lockfile | warning (info if every entry is pinned exactly) |
| OBS-03 | manifest and lockfile inconsistent (clashing, stale or missing entry; a stale entry outside the new range is also a conflict) | warning |
| OBS-04 | imported third-party package not declared | warning |
| OBS-05 | declared but not observed in the inspected files (+ disclaimer) | info |
| OBS-06 | mutable container tag (`latest` or no tag) | warning |
| OBS-07 | git dependency on a branch or tag (or no ref) instead of a commit | warning |
| OBS-08 | local-path dependency that cannot be resolved independently | info |
| OBS-09 | the same package declared more than once | info |
| OBS-10 | conflicting versions across files | warning |
| OBS-11 | more than one lockfile in one project | warning |
| OBS-12 | package only loaded by a dynamic import | info |
| OBS-13 | installed only by a Dockerfile `RUN` line, not in the manifest | info |

## 11. Error and issue codes

**Fatal errors** stop the run. The page shows the message and a hint, and the API returns
`{error: {code, severity, message, hint}}`:

| Code | HTTP | When |
|---|---|---|
| `InvalidURL` | 400 | not a link to a GitHub repository (other host, gist, missing repo name, bad characters, unknown branch) |
| `InvalidConfig` | 400 | an option has a wrong name, type or value, or the YAML file is broken |
| `RepoNotFoundOrPrivate` | 404 | the repository does not exist or is private |
| `EmptyRepo` | 404 | the repository has no commits |
| `AccessBlocked` | 403 | GitHub refuses access (not a rate limit) |
| `UnsupportedRepo` | 422 | no Python or Node.js project found |
| `RateLimit` | 429 | the hourly API limit is (nearly) used up; shown as a yellow warning with the reset time |
| `GitHubAPIError` | 502 | GitHub could not be reached or answered oddly, after 2 retries |
| `InternalError` | 500 | a bug: "Something went wrong, see the server log" (the details go only to the log) |

**Issues** are non-fatal: they are recorded and the run carries on. Each has a severity, the
file, a message and a hint:

| Code | Meaning |
|---|---|
| `MALFORMED_FILE` / `MALFORMED_LINE` / `MALFORMED_ENTRY` | a dependency file, line or entry could not be read |
| `MALFORMED_SOURCE` | a source file did not parse (Python falls back to line-by-line reading) |
| `UNNAMED_REQUIREMENT` | a requirement with no package name (e.g. a bare URL) |
| `UNRESOLVED_VARIABLE` | `${VAR}` that cannot be filled in |
| `INCLUDE_NOT_FOUND` / `INCLUDE_NOT_FETCHED` | a `-r` / `-c` target is missing or was not downloaded |
| `COMPUTED_VALUE` / `DYNAMIC_DEPENDENCIES` | `setup.py` / `pyproject.toml` builds the list in code: unable to determine |
| `DYNAMIC_IMPORT_UNKNOWN` | a dynamic import whose name is not a literal |
| `LOCKFILE_VERSION_UNKNOWN` | a lockfile entry without a usable version |
| `NOTEBOOK_NOT_PYTHON` | a notebook in another language |
| `TSCONFIG_UNREADABLE` / `WORKSPACE_CONFIG_UNREADABLE` | alias or workspace settings could not be read |
| `COMPOSE_REFERENCE_NOT_FOLLOWED` | Compose `include` / `extends` (not followed) |
| `FILE_TOO_LARGE` / `NOT_TEXT` | skipped: over the size limit, or binary / not UTF-8 |
| `SOURCE_CAP_REACHED` | more source files than `max_source_files` |
| `TREE_TRUNCATED` | GitHub returned only part of a very large file list |
| `DOWNLOAD_FAILED` | one file could not be downloaded after retrying (run marked INCOMPLETE) |

## 12. Limitations and assumptions

- **Remote, read-only.** Only the GitHub REST API (repository, commit, tree) and raw file
  downloads are used. Nothing is cloned, built, installed or run.
- **Level-1 only.** Transitive packages from lockfiles are counted, not listed.
- **Imports are found by reading, not running.** Python uses `ast`, and JS/TS uses patterns after
  removing comments. So code-generated imports, plugin systems, string-built `require()` calls,
  and frameworks that load packages by configuration are not seen. This is why "Declared but
  not observed" is never proof that a package is unused.
- **Import → package mapping is imperfect.** It relies on names plus a list of about 120 known
  differences. Unknown cases are marked "mapping uncertain" (Low).
- **Version overrides.** yarn `resolutions` and npm / pnpm `overrides` are read, but the row
  still shows the manifest's range for an overridden package.
- **uv workspaces.** A uv workspace member does not get the root `uv.lock` attached, so its rows
  reach Medium at most and OBS-02 fires for it.
- **Big workspaces.** A lockfile shared by a workspace counts its packages for every member, so
  `transitive_ignored_count` gets large.
- **Docker.** Only `FROM`, `ARG`, and `RUN pip/npm install` lines are read. OS packages
  (`apt-get`, `apk`) are out of scope. `.env` files are never read, so Compose variables
  without a default stay unknown.
- **Many projects.** Python and Node projects are found from their markers, so test fixtures
  inside a repository (e.g. `tests/fixtures/*/package.json`) are analyzed as projects too.
  This is deliberate: broken fixture files show up as issues.
- **Overall confidence is often Low** for real repositories. Packages declared without a version
  and never imported (typical for dev tools) are Low rows, and they easily pass 25%. The
  reasons are always listed.
- **Unsupported** (listed as found but not analyzed): conda `environment.yml`, Bun lockfiles,
  `.vue` / `.svelte` script blocks, PDM-specific sections. **Private repositories** and private
  registries are out of scope.
- **Python version.** The project runs on Python 3.13. Source code using newer syntax (3.14's
  `except A, B:`) falls back to line-by-line reading, with a `MALFORMED_SOURCE` warning.

## 13. Testing

```bash
pytest                       # 1280 offline tests, about 5 seconds
pytest -m live               # also call the real GitHub API (needs internet)
pytest --cov=analyzer --cov=app --cov-report=term-missing   # coverage: 99%
ruff check . && ruff format --check .                       # lint: clean
```

- **Offline by default.** `FakeGitHubClient` serves mini-repositories from `tests/fixtures/repos/`
  (`python_basic`, `python_full`, `node_full`, `mixed_monorepo`, `docker_stack`).
  `tests/fixtures/{python,node,docker,sources}/` hold single files, including deliberately broken ones.
- **Unit tests** cover every parser rule, normalization and mapping, reconciliation as tables
  (each status, certainty and confidence band edge, and conflict cases), each OBS code firing
  and not firing, the URL parser, discovery on fake trees, every error case, and the
  configuration with its examples.
- **End-to-end:** the three main fixture repositories are compared to saved **golden JSON**
  files in `tests/golden/`. After an intended change, refresh them with
  `UPDATE_GOLDEN=1 pytest tests/test_golden.py`.
- **Web:** Flask's test client checks the API, the downloads (including path-escape attempts)
  and the page. The page's JavaScript was checked in the browser for every scenario.
- **Real repositories:** `scripts/run_samples.py` (next section).

## 14. Sample outputs

```bash
.venv/bin/python scripts/run_samples.py      # about 45 seconds; needs internet
```

It runs the test scenarios below with default settings and rebuilds
[`samples/`](samples/) and [`test_results.xlsx`](test_results.xlsx):

| Scenario | Repository | Result |
|---|---|---|
| Python 1 | `pallets/flask` | 4 projects, 67 dependencies, overall Low |
| Python 2 | `psf/requests` | 2 projects, 23 dependencies, Low |
| Node 1 | `expressjs/express` | 1 project, 46 dependencies, Medium (no lockfile) |
| Node 2 | `heroku/node-js-getting-started` | 3 dependencies with `package-lock.json`, High |
| Mixed / monorepo | `fastapi/full-stack-fastapi-template` | 5 projects (Python, Node, Docker), 87 dependencies, Medium |
| Invalid 1 | a repository that does not exist | `RepoNotFoundOrPrivate` (404) |
| Invalid 2 | a GitLab link | `InvalidURL` (400) |
| Unsupported | `spf13/cobra` (Go only) | `UnsupportedRepo` (422) |

Each successful scenario's folder holds `analysis.json`, `report.html` (open it in a browser)
and `graphs/`. Each invalid one holds `error.json`. The sheet "Real repositories" has the
scenario, URL, commit SHA, expected and actual result, PASS/FAIL, notes and output folder.
The sheet "Automated tests" lists the pytest results by requirement area. The commit SHAs pin
exactly what was analyzed.

## 15. Design decisions

- **Flask with one page and plain JavaScript.** The engine is plain Python, and Flask only passes
  messages between it and the page. No front-end framework or build step is needed.
- **No AI / LLM inside the tool.** Every decision follows written rules, so the same input
  always gives the same output (it is *deterministic*), and every result can be explained by
  its evidence.
- **Pin to a commit SHA.** Branches move; a SHA never does. Every file is downloaded at that
  SHA and every evidence link points to it, so results can be checked later.
- **Evidence / reconciler split.** Parsers only report what a file says, and one place decides.
  Adding a file format means writing a parser; the rules stay in one module.
- **Never crash on bad input.** A malformed file becomes an `Issue` and the rest of the run
  continues. Only problems that make a result impossible (bad link, no access, nothing to
  analyze) stop the run.
- **Few API calls.** Contents come from `raw.githubusercontent.com` at the SHA, so a run uses
  about 3 to 5 REST calls. A free pre-flight check stops early if the limit is nearly used up.
- **Confidence level from fixed rules, score for detail.** The level follows the written
  rules exactly. The score shows how close a row was, and its breakdown names every clue.
- **Explicit triggers for overall confidence.** "Medium on any limitation" would make almost
  every run Medium, because a note about import matching appears on every run. So the triggers
  are listed explicitly.
- **Safe output.** All repository text is escaped in the report and set as plain text on the page,
  so a package named `<script>` cannot run. The download route serves only known file names.
  YAML is read with `safe_load`, and `setup.py` with `ast`.
- **Self-contained report.** The CSS, vis-network and the graph data are inside `report.html`,
  so it opens offline. The page and the report share `static/graphs.js`.
- **Reproducible samples.** A script, not manual clicking, makes `samples/` and
  `test_results.xlsx`, so they can be rebuilt after any change.

## 16. Future work

From the spec's list of extras, not done yet:

1. Branch / tag selection with a dropdown (URLs with `/tree/<ref>` already work).
2. Page polish: tabs, search and filters, coloured badges.
3. Optional transitive (Level-2) dependencies from lockfiles, clearly labelled.
4. A disk cache keyed by commit SHA.
5. Comparing two runs or commits.
6. More formats: Vue / Svelte `<script>` blocks, PDM, Bun, conda `environment.yml`.
7. "Newer version available" from PyPI / npm (informational only).
8. CSV export of the inventory.
9. Attaching the root `uv.lock` to uv workspace members, and showing override versions.

## 17. AI usage

This project was built with AI assistance (Claude Code).
