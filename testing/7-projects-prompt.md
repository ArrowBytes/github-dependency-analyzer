# Brief: build 7 small test repositories

Paste this whole file into a new Claude Code session opened in the folder `~/Desktop/7-projects`.

---

## Why we are doing this

I built a tool called the **GitHub Dependency Intelligence Analyzer**. You give it the URL of a
public GitHub repository. It reads the repo remotely and reports every direct dependency of the
Python and Node.js projects in it, by comparing:
- what is **declared** (requirements.txt, pyproject.toml, package.json, ...);
- what is **resolved** (lockfiles);
- what is **imported** in the source code;
- what Docker and Compose files use.

It flags problems such as missing declarations, version conflicts, stale lockfiles, `latest`
image tags and git dependencies that point to a branch.

To check the tool gives the **right** answers, I need test repositories whose correct answers
I know in advance. That is your job: build the 7 small repositories below and push each one to
GitHub. I have the expected answers in a separate file. You do **not** need to know them, and
you must not try to make the repos "look good" for the analyzer.

**That is why the rules below matter more than the code quality.** Several projects contain
deliberate mistakes on purpose: an undeclared import, a version conflict, a stale lockfile, a
private repo. Do not fix them. Never add, remove or change a dependency, a version, an import
or a file beyond what each spec says. If the dependency lists or imports differ even slightly
from the spec, my expected answers become wrong and the test is useless.

## Ground rules (apply to every project)

1. Create 7 subfolders inside `~/Desktop/7-projects`, one per project, named exactly as the
   headings below: `1-weather-cli`, `2-inventory-api`, `3-url-shortener`, `4-task-board`,
   `5-acme-platform`, `6-rust-wordcount`, `7-private-hello`. Each subfolder is a project
   with its **own** git repo (`git init` inside the subfolder). There is no git repo at the top level.
2. Follow the file contents **exactly** where the spec says "exactly". Where it only describes
   the code, write short, real, working code that uses **only** the imports listed.
3. No extra dependency files: no lockfiles unless the spec asks for one, and no CI workflow
   files (`.github/`), no `setup.py`, `Pipfile`, `.nvmrc`, etc. unless listed.
4. Do not run `pip install`, `pip freeze`, `poetry lock`, `uv lock` or `yarn`. Run `npm install`
   **only** where the spec says so (projects 3 and 5).
5. Every project gets a short `README.md` and a `.gitignore` (node_modules, .venv, __pycache__).
6. Publishing: use the GitHub CLI (`gh`), e.g. `gh repo create <name> --public --source . --push`.
   Repo names are given per project. All repos are **public** except project 7, which must be
   **private**. **I approve creating and pushing these 7 repos with these names and this
   visibility now. You do not need to ask again.** Do not create any other repo. If a repo with
   that name already exists, do not overwrite it: add `-test` to the name and note it in `STATUS.md`.
7. Work through the projects in order. After each one, check the dependency files against the
   spec once more before you push.
8. When all are done, give me a table: project number, repo URL, public/private, and anything
   you could not do exactly as specified (with the reason). Do not quietly work around a problem.

## I am asleep: work without me

I am starting this before going to sleep, and nobody will be at the keyboard. So:

- **Do not stop to ask questions.** If something is unclear, make the choice that stays
  closest to the spec, write it down in `STATUS.md`, and keep going.
- **Keep a progress file.** Create `~/Desktop/7-projects/STATUS.md` first. It has one line per
  project: `not started` / `built` / `pushed <URL>` / `problem: <what>`. Update it after
  every project.
- **If you are interrupted** (usage limit, crash, restart), when you are started again, read
  `STATUS.md` first and continue from the first project that is not `pushed`. Do not rebuild
  or re-push projects that are already done.
- **If one project fails** (for example `npm install` errors), record it in `STATUS.md` as
  `problem: ...` and move on to the next project. Do not loop retrying.
- **If `gh` is not signed in**, still build all 7 folders locally with git commits, mark them
  `built (not pushed: gh not signed in)` and stop there.
- The final table from rule 8 goes at the bottom of `STATUS.md` as well, so I can read it in the morning.

---

## Project 1: `1-weather-cli`: Python, requirements files + Dockerfile (repo: `weather-cli`, public)

requirements.txt (exactly these 5 lines):
```
requests==2.32.3
click>=8.1,<9
pyyaml
rich==13.7.1
python-dateutil>=2.8
```

requirements-dev.txt (exactly these 4 lines):
```
-r requirements.txt
pytest==8.3.3
black
requests>=2.31
```

Code:
- `weather/__init__.py`: empty.
- `weather/cli.py`: a click command group with `today` and `forecast` commands. Allowed imports:
  click, requests, yaml, os, json, pathlib, and `from weather.utils import format_temp`.
- `weather/utils.py`: helper functions. Allowed imports: datetime, `from dateutil import parser`,
  and `from tabulate import tabulate` (used to print a table). **Do NOT add tabulate to any
  requirements file. This is deliberate.**
- `weather/config.py`: loads `~/.weather.yaml`. Allowed imports: yaml, pathlib, typing.
- `tests/test_utils.py`: 3 pytest tests. Allowed imports: pytest, `from weather.utils import ...`.
- Do NOT import rich or black anywhere.

Dockerfile (exactly):
```
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
RUN pip install gunicorn
COPY . .
CMD ["python", "-m", "weather.cli", "today"]
```

---

## Project 2: `2-inventory-api`: Python, pyproject.toml + Compose (repo: `inventory-api`, public)

pyproject.toml (exactly):
```toml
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
```

requirements.txt (exactly ONE line; **deliberately inconsistent with pyproject.toml, do not fix**):
```
pydantic==2.6.0
```

Code:
- `app/__init__.py`: empty.
- `app/main.py`: a FastAPI app with CRUD routes for items. Allowed imports: fastapi, uvicorn,
  `from app.models import Item`, `from app.db import get_session`, importlib, typing.
  Include this function exactly:
  ```python
  def fast_json():
      return importlib.import_module("orjson")
  ```
- `app/models.py`: SQLAlchemy models + Pydantic schemas. Allowed imports: sqlalchemy, pydantic, datetime.
- `app/db.py`: engine + session. Allowed imports: sqlalchemy, os.
- `app/auth.py`: a token check. Allowed imports: `import jwt` (**do NOT declare pyjwt anywhere.
  This is deliberate.**), os, time.
- `app/cache.py`: Allowed imports: redis, json.
- `tests/test_api.py`: 3 tests. Allowed imports: pytest, httpx, `from app.main import app`.
- Do NOT import ruff, hatchling or orjson with a normal import statement anywhere.

docker-compose.yml (exactly):
```yaml
services:
  api:
    build: .
    ports: ["8000:8000"]
  db:
    image: postgres:latest
  cache:
    image: redis:7-alpine
```

Dockerfile: `FROM python:3.12-slim`, copy the project, `RUN pip install .`, start uvicorn.

---

## Project 3: `3-url-shortener`: Node.js, Express + package-lock.json (repo: `url-shortener`, public)

Plain JavaScript, CommonJS (`require()`). No TypeScript, no Python.

package.json must contain exactly these sections (add name/version as usual):
```json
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
```

Run `npm install` **once** so that `package-lock.json` is created, and commit `package-lock.json`.

Code:
- `src/index.js`: requires express, dotenv (`require('dotenv').config()`), path, `'node:crypto'`, `'./routes'`.
- `src/routes.js`: requires express, nanoid (`const { nanoid } = require('nanoid')`), `'./db'`.
- `src/db.js`: requires mongoose.
- `src/notify.js`: requires axios and posts a webhook (**do NOT add axios to package.json. This is deliberate.**).
- `tests/app.test.js`: a jest test that requires supertest (**do NOT add supertest to package.json.
  This is deliberate.**) and `'../src/index'`.
- Do NOT require lodash anywhere.

Dockerfile: `FROM node:20-alpine`, `WORKDIR /app`, `COPY package*.json ./`, `RUN npm ci`, `COPY . .`, `CMD ["npm", "start"]`.

**Final step (deliberate stale lockfile, part of the test):** after `npm install`, edit
package.json by hand and change `"dotenv": "^16.4.5"` to `"dotenv": "^15.0.0"`. Do **NOT** run
npm install again. Commit and push with the lockfile still saying dotenv 16.x.

---

## Project 4: `4-task-board`: Node.js, TypeScript, no lockfile (repo: `task-board`, public)

Do NOT run npm/yarn/pnpm install and do NOT commit any lockfile. No Python, no Dockerfile.

package.json must contain exactly these sections (add name/version as usual):
```json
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
```
(Yes, zod appears in both dependencies and devDependencies. This is deliberate.)

- `tsconfig.json` with `"baseUrl": "."` and `"paths": { "@/*": ["src/*"] }`.
- `vendor/shared-config/index.js`: exports a small config object. That folder must **NOT** have a package.json.

Code (ES module `import` only):
- `src/index.ts`: `import { z } from "zod";`, `import { format } from "date-fns";`,
  `import { readFile } from "fs/promises";`, `import { formatTask } from "@/utils/format";`,
  and inside an async function: `const chalk = (await import("chalk")).default;`.
  chalk must be loaded **only** this dynamic way.
- `src/utils/format.ts`: `import { v4 as uuid } from "uuid";` (**do NOT declare uuid. This is deliberate.**)
- `src/components/TaskCard.tsx`: `import React from "react";` and a small component.
- Do NOT import left-pad, shared-config, fsevents, typescript or tsx anywhere.

---

## Project 5: `5-acme-platform`: mixed monorepo (repo: `acme-platform`, public)

Root `package.json`:
```json
{ "name": "acme-platform", "private": true, "workspaces": ["packages/*"],
  "scripts": { "build": "turbo run build", "format": "prettier --write ." },
  "devDependencies": { "turbo": "^2.0.0", "prettier": "^3.3.0" } }
```

`packages/shared/package.json`: name `@acme/shared`, `"dependencies": { "zod": "^3.23.8" }`.
`packages/shared/index.js`: ESM, `import { z } from "zod";`, exports a schema.

`packages/web/package.json`: name `@acme/web`,
```json
"scripts": { "dev": "vite", "build": "vite build" },
"dependencies": { "react": "^18.3.1", "react-dom": "^18.3.1", "axios": "^1.7.2", "@acme/shared": "*" },
"devDependencies": { "vite": "^5.3.0", "@vitejs/plugin-react": "^4.3.0" }
```
- `packages/web/vite.config.js`: `import react from "@vitejs/plugin-react";` and `import { defineConfig } from "vite";`.
- `packages/web/src/main.jsx`: `import React from "react";`, `import ReactDOM from "react-dom/client";`,
  `import axios from "axios";`, `import { schema } from "@acme/shared";`.

Run `npm install` **once at the root**, so that there is exactly ONE `package-lock.json`, at the
root. Commit it.

`services/ml-api/requirements.txt` (exactly):
```
flask==3.0.3
scikit-learn>=1.4
numpy
joblib==1.4.2
```
- `services/ml-api/app.py`: imports flask, `sklearn.linear_model`, `numpy as np`, joblib, os, and
  `import pandas as pd` (**do NOT declare pandas. This is deliberate.**).
- `services/ml-api/Dockerfile`: `FROM python:3.12-slim`, `pip install -r requirements.txt`, run app.py.

`services/worker/pyproject.toml` (Poetry format, exactly):
```toml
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
```
Do NOT run poetry lock (no poetry.lock).
- `services/worker/worker/tasks.py`: imports celery, redis, os.
- `services/worker/tests/test_tasks.py`: imports pytest.

Root `docker-compose.yml` (exactly):
```yaml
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
```

---

## Project 6: `6-rust-wordcount`: unsupported language (repo: `rust-wordcount`, public)

A small Rust command-line word counter: `Cargo.toml` (with the `clap` dependency) + `src/main.rs`,
plus a `README.md`, a `Makefile` and a shell script `scripts/release.sh`.
There must be **NO** Python files, **NO** JavaScript/TypeScript files, **NO** package.json,
**NO** requirements files, **NO** Dockerfile and **NO** docker-compose file anywhere.
(The analyzer should refuse this repo as "no Python or Node.js project found". That is the test.)

---

## Project 7: `7-private-hello`: private repository (repo: `private-hello`, **PRIVATE**)

`main.py` printing "hello" + `requirements.txt` containing exactly `requests==2.32.3`.
Create the GitHub repo as **private** and do not make it public.
(The analyzer only supports public repos, so this tests its "not found or private" error.)

---

## When you finish

Reply with the table from ground rule 8. Do not run the analyzer yourself: I will run it and
compare its output with my expected answers.
