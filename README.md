# GitHub Dependency Intelligence Analyzer

Paste the link to a public GitHub repository and get an evidence-based list of the direct dependencies of its
Python and Node.js projects, as JSON, an HTML report and graphs. The repository is never cloned and its code is
never run.

> Work in progress. The full README is written in milestone M13. See `docs/PROJECT_SPEC.md` for the design and
> `docs/PROGRESS.md` for the current state.

## Setup (so far)

```bash
python3.13 -m venv .venv          # any Python 3.11 or newer
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # then add your GitHub token to .env
```

## Tests

```bash
pytest            # offline tests
pytest -m live    # tests that call the real GitHub API
```
