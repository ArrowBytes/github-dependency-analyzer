# One-shot test projects: prompts + expected answers

How to use this file:
1. Open a **new, empty folder** and a **new Claude Code session** (not this project).
2. Paste one prompt. Let it build, then push to a **new GitHub repo** (public, except prompt 7).
3. Run the analyzer on the repo URL and compare with the "Expected answer" for that prompt.
4. Note any mismatch. It is either a bug in the analyzer or a wrong expectation here, and we check which.

The prompts fix the exact dependency lists on purpose: if the builder invents extra packages,
the expected answers stop being true. Rows marked **(~)** are ones where two answers are
reasonable. Write down what you get and we'll check it.

Short names used below: **D&O** = Declared and observed, **DnO** = Declared but not observed,
**OnD** = Observed but not declared, **UtD** = Unable to determine, **Conf** = confidence.
Default options everywhere (dev deps on, test files on, imports on, auto-detect).

---

## Prompt 1: Python, "weather-cli" (requirements files + Dockerfile)

```text
Build a small Python command-line app called weather-cli and push it to a new PUBLIC GitHub repo.
Follow these file contents EXACTLY. Do not add any other dependency, lockfile, setup.py,
pyproject.toml, Pipfile or package.json. Do not run pip freeze. No CI workflow files.

requirements.txt (exactly these 5 lines):
requests==2.32.3
click>=8.1,<9
pyyaml
rich==13.7.1
python-dateutil>=2.8

requirements-dev.txt (exactly these 4 lines):
-r requirements.txt
pytest==8.3.3
black
requests>=2.31

Code (real, working code, keep it short):
- weather/__init__.py (empty)
- weather/cli.py: a click command group with "today" and "forecast" commands.
  Imports allowed: click, requests, yaml, os, json, pathlib, and "from weather.utils import format_temp".
- weather/utils.py: helper functions. Imports allowed: datetime, "from dateutil import parser",
  and "from tabulate import tabulate" (tabulate is used to print a table; do NOT add it to any
  requirements file - this is deliberate).
- weather/config.py: loads ~/.weather.yaml. Imports allowed: yaml, pathlib, typing.
- tests/test_utils.py: 3 pytest tests. Imports allowed: pytest, "from weather.utils import ...".
- Do NOT import rich or black anywhere.

Dockerfile (exactly):
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
RUN pip install gunicorn
COPY . .
CMD ["python", "-m", "weather.cli", "today"]

Also add a short README.md and a .gitignore (.venv, __pycache__). Commit and push.
```

### Expected answer
- **Projects:** 1 Python project at the root (`python:.`). Docker image attached to it.
- **Files examined:** requirements.txt, requirements-dev.txt, Dockerfile, 5 `.py` files.

| Dependency | Scope | Status | Version certainty | Conf | Observations |
|---|---|---|---|---|---|
| requests | runtime + dev | D&O | Exact (2.32.3, pin) | Medium (no lockfile) | **OBS-09** duplicate (two files; 2.32.3 satisfies >=2.31, so **no conflict**) |
| click | runtime | D&O | Constrained | Medium | |
| pyyaml | runtime | D&O (import `yaml` mapped to pyyaml) | Unbounded | Low (no version) | **OBS-01** |
| python-dateutil | runtime | D&O (`dateutil` mapped) | Constrained | Medium | |
| rich | runtime | DnO | Exact | Medium | **OBS-05** + "not proof it's unused" note |
| pytest | dev | D&O (seen in tests/) | Exact | Medium | |
| black | dev | DnO (tool note) | Unbounded | Low | OBS-01, OBS-05 |
| tabulate | runtime (inferred) | OnD | Unknown | Low | **OBS-04** |
| python (image) | container image | Declared (infrastructure) | Constrained (tag 3.12-slim) | Medium | |

- **Project-level:** **OBS-02** (manifest but no lockfile), a warning because not everything is pinned.
  **OBS-13** for `gunicorn` (installed only by a Dockerfile RUN line).
- **Must NOT appear as rows:** os, json, pathlib, datetime, typing (standard library); `weather` (own module).
- `-r requirements.txt` is an include, not a duplicate of every package.

---

## Prompt 2: Python, "inventory-api" (pyproject.toml, conflict, git branch, dynamic import, Compose)

```text
Build a small FastAPI inventory API and push it to a new PUBLIC GitHub repo.
Follow these file contents EXACTLY. Do not create any lockfile (no uv.lock, poetry.lock,
Pipfile.lock) and do not add any other dependency. No CI workflow files, no package.json.

pyproject.toml (exactly):
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "inventory-api"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
  "fastapi>=0.110",
  "sqlalchemy>=2.0,<3",
  "pydantic==2.7.1",
  "httpx",
  "uvicorn @ git+https://github.com/encode/uvicorn@master",
]

[project.optional-dependencies]
cache = ["redis>=5"]

[dependency-groups]
dev = ["pytest>=8", "ruff"]

requirements.txt (exactly ONE line, deliberately inconsistent with pyproject):
pydantic==2.6.0

Code (real, working code, keep it short):
- app/__init__.py (empty)
- app/main.py: FastAPI app with CRUD routes for items. Imports allowed: fastapi, uvicorn,
  "from app.models import Item", "from app.db import get_session", importlib, typing.
  Include this function exactly:
      def fast_json():
          return importlib.import_module("orjson")
- app/models.py: SQLAlchemy models + Pydantic schemas. Imports allowed: sqlalchemy, pydantic, datetime.
- app/db.py: engine + session. Imports allowed: sqlalchemy, os.
- app/auth.py: token check. Imports allowed: "import jwt" (do NOT declare pyjwt anywhere -
  deliberate), os, time.
- app/cache.py: Imports allowed: redis, json.
- tests/test_api.py: 3 tests. Imports allowed: pytest, httpx, "from app.main import app".
- Do NOT import ruff, hatchling or orjson with a normal import statement anywhere.

docker-compose.yml (exactly):
services:
  api:
    build: .
    ports: ["8000:8000"]
  db:
    image: postgres:latest
  cache:
    image: redis:7-alpine

Dockerfile: FROM python:3.12-slim, copy project, pip install ., run uvicorn.
Add a short README.md and .gitignore. Commit and push.
```

### Expected answer
- **Projects:** 1 Python project at the root. Compose + Dockerfile attached to it.

| Dependency | Scope | Status | Version certainty | Conf | Observations |
|---|---|---|---|---|---|
| fastapi | runtime, framework | D&O | Constrained | Medium | |
| sqlalchemy | runtime | D&O | Constrained | Medium | |
| **pydantic** | runtime | **Conflicting declaration** | **Conflicting** (2.7.1 vs 2.6.0) | Low | **OBS-10** (OBS-09 may also show (~)) |
| httpx | runtime | D&O (seen in tests) | Unbounded | Low | OBS-01 |
| uvicorn | runtime | D&O | Unbounded (git branch) | Low | **OBS-07** (git on a branch); OBS-01 may also show (~) |
| redis (Python) | optional | D&O | Constrained | Medium | |
| pytest | dev | D&O | Constrained | Medium | |
| ruff | dev, tool | DnO (tool note) | Unbounded | Low | OBS-05 |
| hatchling | build, tool | DnO (tool note) | Unbounded | Low | OBS-05 |
| pyjwt | runtime (inferred) | OnD (`jwt` mapped to pyjwt) | Unknown | Low | **OBS-04** |
| orjson | (inferred) | **UtD** (only a dynamic import) | Unknown | Low | **OBS-12** |
| postgres (image) | container image | Declared (infrastructure) | Unbounded (`latest`) | Low | **OBS-06** |
| redis (image) | container image | Declared (infrastructure) | Constrained (`7-alpine`) | Medium | |
| python (image) | container image | Declared (infrastructure) | Constrained | Medium | |

- **Project-level:** **OBS-02** warning (no lockfile).
- **Check:** `redis` appears **twice**, once as a Python package and once as a Docker image.
  They are different ecosystems, so they must not be merged.
- **Not rows:** importlib, typing, datetime, os, time, json; `app` (own module).

---

## Prompt 3: Node.js, "url-shortener" (Express + real package-lock.json, deliberate stale lockfile)

```text
Build a small Express URL-shortener in plain JavaScript (CommonJS, require()) and push it to a new
PUBLIC GitHub repo. No TypeScript, no Python files, no CI workflow files.

package.json must contain EXACTLY these dependencies:
"dependencies": {
  "express": "^4.19.2",
  "mongoose": "^8.4.0",
  "nanoid": "3.3.7",
  "dotenv": "^16.4.5",
  "lodash": "*"
},
"devDependencies": {
  "jest": "^29.7.0",
  "nodemon": "^3.1.0",
  "eslint": "^9.5.0"
},
"scripts": {
  "start": "node src/index.js",
  "dev": "nodemon src/index.js",
  "test": "jest",
  "lint": "eslint ."
}

Then run "npm install" ONCE so package-lock.json is created, and commit package-lock.json.

Code:
- src/index.js: requires express, dotenv (require('dotenv').config()), path, 'node:crypto',
  and './routes'.
- src/routes.js: requires express, nanoid ({ nanoid } = require('nanoid')), './db'.
- src/db.js: requires mongoose.
- src/notify.js: requires axios and posts a webhook (do NOT add axios to package.json - deliberate).
- tests/app.test.js: jest test that requires supertest (do NOT add supertest to package.json -
  deliberate) and '../src/index'.
- Do NOT require lodash anywhere.

Dockerfile: FROM node:20-alpine, WORKDIR /app, COPY package*.json, RUN npm ci, COPY ., CMD npm start.

FINAL STEP (deliberate, for testing): AFTER npm install, edit package.json by hand and change
"dotenv": "^16.4.5" to "dotenv": "^15.0.0". Do NOT run npm install again. Commit and push.
Add .gitignore with node_modules.
```

### Expected answer
- **Projects:** 1 Node project at the root. Lockfile: package-lock.json. Dockerfile attached.
- **transitive_ignored_count** is large (hundreds): the lockfile's indirect packages are not rows.

| Dependency | Scope | Status | Version certainty | Conf | Observations |
|---|---|---|---|---|---|
| express | runtime, framework | D&O | Exact (from lockfile) | **High** | |
| mongoose | runtime | D&O | Exact | High | |
| nanoid | runtime | D&O | Exact (3.3.7) | High | |
| **dotenv** | runtime | **Conflicting declaration** | **Conflicting** (lock 16.x does not satisfy ^15) | Low | **OBS-03** (manifest vs lockfile) and/or OBS-10 (~) |
| lodash | runtime | DnO | Exact (lockfile pins it) | Medium | OBS-01 as **info** (lockfile pins it), OBS-05 |
| jest | dev, tool | D&O (via the `test` script) | Exact | High or Medium (~) | |
| nodemon | dev, tool | D&O (via the `dev` script) | Exact | High or Medium (~) | |
| eslint | dev, tool | D&O (via the `lint` script) | Exact | High or Medium (~) | |
| axios | runtime (inferred) | OnD | Unknown | Low | **OBS-04** |
| supertest | **test** (seen only in tests/) | OnD | Unknown | Low | OBS-04 |
| node (image) | container image | Declared (infrastructure) | Constrained (20-alpine) | Medium | |

- **Must NOT appear:** OBS-02 (a lockfile exists). Rows for path, crypto/`node:crypto`, `./routes`, `./db`.

---

## Prompt 4: Node.js, "task-board" (TypeScript, no lockfile, peer/optional, git + local deps)

```text
Build a small TypeScript task-board library + CLI and push it to a new PUBLIC GitHub repo.
Do NOT run npm install / yarn / pnpm, and do NOT commit any lockfile (no package-lock.json,
yarn.lock, pnpm-lock.yaml). No Python files, no CI workflow files, no Dockerfile.

package.json must contain EXACTLY:
"type": "module",
"scripts": { "build": "tsc", "dev": "tsx src/index.ts" },
"dependencies": {
  "zod": "^3.23.8",
  "date-fns": "^3.6.0",
  "chalk": "^5.3.0",
  "left-pad": "github:stevemao/left-pad#master",
  "shared-config": "file:./vendor/shared-config"
},
"devDependencies": {
  "typescript": "^5.5.0",
  "tsx": "^4.16.0",
  "@types/node": "^20.14.0",
  "zod": "^3.22.0"
},
"peerDependencies": { "react": "^18.0.0" },
"optionalDependencies": { "fsevents": "^2.3.3" }

tsconfig.json with "baseUrl": "." and "paths": { "@/*": ["src/*"] }.

vendor/shared-config/index.js: export a small config object. Do NOT give that folder a package.json.

Code (ES module imports only):
- src/index.ts: import { z } from "zod"; import { format } from "date-fns";
  import { readFile } from "fs/promises"; import { formatTask } from "@/utils/format";
  and inside an async function: const chalk = (await import("chalk")).default;
  (chalk must ONLY be loaded this dynamic way)
- src/utils/format.ts: import { v4 as uuid } from "uuid";  (do NOT declare uuid - deliberate)
- src/components/TaskCard.tsx: import React from "react";  small component.
- Do NOT import left-pad, shared-config, fsevents, typescript or tsx anywhere.
Add README.md and .gitignore. Commit and push.
```

### Expected answer
- **Projects:** 1 Node project at the root. No lockfile.

| Dependency | Scope | Status | Version certainty | Conf | Observations |
|---|---|---|---|---|---|
| zod | runtime + dev | D&O | Constrained | Medium | **OBS-09** duplicate (deps + devDeps) |
| date-fns | runtime | D&O | Constrained | Medium | |
| chalk | runtime | D&O through a dynamic import (~), maybe UtD | Constrained | Medium (~) | **OBS-12** |
| left-pad | runtime | DnO | Unbounded (git branch) | Low | **OBS-07** |
| shared-config | runtime | DnO | **Unknown** (local path) | Low | **OBS-08** |
| typescript | dev, tool | D&O (via the `tsc` script) | Constrained | Medium | |
| tsx | dev, tool | D&O (via the `dev` script) | Constrained | Medium | |
| @types/node | dev, type definitions | D&O indirectly (Node built-ins are used) (~) | Constrained | Medium | |
| react | **peer** | D&O | Constrained | Medium | |
| fsevents | **optional** | DnO | Constrained | Medium | OBS-05 |
| uuid | runtime (inferred) | OnD | Unknown | Low | **OBS-04** |

- **Project-level:** **OBS-02** warning (no lockfile).
- **Not rows:** `fs/promises` (built-in), `@/utils/format` (tsconfig alias, so local).

---

## Prompt 5: Mixed monorepo, "acme-platform" (npm workspaces + 2 Python services + Compose)

```text
Build a small monorepo called acme-platform and push it to a new PUBLIC GitHub repo.
Follow the structure EXACTLY. No CI workflow files. No other dependencies than listed.

ROOT package.json:
{ "name": "acme-platform", "private": true, "workspaces": ["packages/*"],
  "scripts": { "build": "turbo run build", "format": "prettier --write ." },
  "devDependencies": { "turbo": "^2.0.0", "prettier": "^3.3.0" } }

packages/shared/package.json: name "@acme/shared", "dependencies": { "zod": "^3.23.8" }
packages/shared/index.js: ESM, import { z } from "zod"; export a schema.

packages/web/package.json: name "@acme/web",
  "scripts": { "dev": "vite", "build": "vite build" },
  "dependencies": { "react": "^18.3.1", "react-dom": "^18.3.1", "axios": "^1.7.2", "@acme/shared": "*" },
  "devDependencies": { "vite": "^5.3.0", "@vitejs/plugin-react": "^4.3.0" }
packages/web/vite.config.js: import react from "@vitejs/plugin-react"; import { defineConfig } from "vite";
packages/web/src/main.jsx: import React from "react"; import ReactDOM from "react-dom/client";
  import axios from "axios"; import { schema } from "@acme/shared";

Run "npm install" ONCE at the ROOT so there is ONE package-lock.json at the root. Commit it.

services/ml-api/requirements.txt (exactly):
flask==3.0.3
scikit-learn>=1.4
numpy
joblib==1.4.2
services/ml-api/app.py: imports flask, sklearn.linear_model, numpy as np, joblib, os,
  and "import pandas as pd" (do NOT declare pandas - deliberate).
services/ml-api/Dockerfile: FROM python:3.12-slim, pip install -r requirements.txt, run app.py.

services/worker/pyproject.toml (Poetry format, exactly):
[tool.poetry]
name = "worker"
version = "0.1.0"
description = ""
authors = ["Acme"]
[tool.poetry.dependencies]
python = "^3.11"
celery = "^5.4.0"
redis = "^5.0.0"
[tool.poetry.group.dev.dependencies]
pytest = "^8.2.0"
[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
Do NOT run poetry lock (no poetry.lock).
services/worker/worker/tasks.py: imports celery, redis, os.
services/worker/tests/test_tasks.py: imports pytest.

ROOT docker-compose.yml (exactly):
services:
  web:
    build: ./packages/web
  ml-api:
    build: ./services/ml-api
  worker:
    build: ./services/worker
  redis:
    image: redis:7.2
  db:
    image: postgres
Add README.md and .gitignore (node_modules, .venv, __pycache__). Commit and push.
```

### Expected answer
- **Project types:** Python + Node.js. **5 projects:**
  `node:.` (root), `node:packages/shared`, `node:packages/web`, `python:services/ml-api`, `python:services/worker`.
- **Project graph:** repo → each of the 5 projects → its own dependencies (no mixing between projects).

| Project | Dependency | Status | Certainty | Conf | Notes |
|---|---|---|---|---|---|
| root | turbo, prettier (dev, tool) | D&O via scripts | Exact (root lockfile) | High/Medium (~) | |
| root | redis:7.2 image | Declared (infra) | Constrained | Medium | |
| root | postgres image | Declared (infra) | Unbounded (no tag) | Low | **OBS-06** |
| shared | zod | D&O | Exact (shared workspace lockfile) | High | |
| web | react, react-dom, axios | D&O (`react-dom/client` → react-dom) | Exact | High | |
| web | vite | D&O via script | Exact | High/Medium (~) | |
| web | @vitejs/plugin-react | D&O (vite.config.js) | Exact | High | |
| web | @acme/shared | D&O, flagged as a **workspace** package | Unknown or Unbounded (~) | Low + workspace note | |
| ml-api | flask | D&O | Exact (pin) | Medium | |
| ml-api | scikit-learn | D&O (`sklearn` mapped) | Constrained | Medium | |
| ml-api | numpy | D&O | Unbounded | Low | OBS-01 |
| ml-api | joblib | D&O | Exact | Medium | |
| ml-api | pandas | OnD | Unknown | Low | **OBS-04** |
| ml-api | python:3.12-slim image | Declared (infra) | Constrained | Medium | |
| worker | celery, redis | D&O | Constrained | Medium | |
| worker | pytest (dev) | D&O (tests/) | Constrained | Medium | |

- **Project-level:** **OBS-02** for ml-api and worker (no Python lockfile). **No** OBS-02 for the Node projects.
- `python = "^3.11"` must **not** be a dependency row.
- Compose `build:` services (web, ml-api, worker) show as services/infrastructure, not packages (~ exact wording).

---

## Prompt 6: Invalid/unsupported, "rust-wordcount" (no Python or Node at all)

```text
Build a small Rust command-line word counter and push it to a new PUBLIC GitHub repo.
Use Cargo (Cargo.toml + src/main.rs) with the clap dependency. Add a README.md, a Makefile and a
shell script scripts/release.sh. There must be NO Python files, NO JavaScript/TypeScript files,
NO package.json, NO requirements files, NO Dockerfile and NO docker-compose file anywhere.
No CI workflow files. Commit and push.
```

### Expected answer
- Fatal error **`UnsupportedRepo`**, HTTP **422**: "no Python or Node.js project found", with a hint.
- No report and no graphs are produced. The page shows the error box, not a crash or a 500.

---

## Prompt 7: Invalid, private repo

```text
Create a tiny Python project (main.py printing "hello" + requirements.txt with "requests==2.32.3")
and push it to a new PRIVATE GitHub repo. Do not make it public.
```

### Expected answer
- **Without a token, or with a token that cannot see your private repos:** fatal **`RepoNotFoundOrPrivate`**, HTTP **404**.
- **Careful:** if the token in `.env` belongs to *your* account and has access to private repos,
  GitHub will let the analyzer read it and the run will **succeed**. To test the error properly,
  either use a token without private-repo access, or ask a friend for their private repo URL.

### Extra invalid checks (no repo needed: just paste into the analyzer)

| Input | Expected |
|---|---|
| `https://gitlab.com/gitlab-org/gitlab` | `InvalidURL` 400 (not GitHub) |
| `https://github.com/torvalds` | `InvalidURL` 400 (no repo name) |
| `https://github.com/this-user-does-not-exist-xyz/nope` | `RepoNotFoundOrPrivate` 404 |
| a new GitHub repo created **without** a README (no commits) | `EmptyRepo` 404 |
| `https://github.com/pallets/flask/tree/no-such-branch` | `InvalidURL` 400 (unknown branch) |

---

## Results log (fill in while testing)

| # | Repo URL | Matches? | Mismatches seen |
|---|---|---|---|
| 1 | | | |
| 2 | | | |
| 3 | | | |
| 4 | | | |
| 5 | | | |
| 6 | | | |
| 7 | | | |
