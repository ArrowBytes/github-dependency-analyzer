# Sample outputs

Made by `scripts/run_samples.py` on 2026-12-09 20:34 UTC (default settings). Results for each
scenario are also in `test_results.xlsx`. Successful runs hold `analysis.json`,
`report.html` (open it in a browser; works offline) and `graphs/` (PNG + SVG);
invalid ones hold `error.json`, the error the page shows.

| Scenario | Repository | Commit | Result | Folder |
|---|---|---|---|---|
| Python 1 | https://github.com/pallets/flask | 49943b5 | PASS | [python1_flask/](python1_flask/) |
| Python 2 | https://github.com/psf/requests | 76dfda3 | PASS | [python2_requests/](python2_requests/) |
| Node 1 | https://github.com/expressjs/express | 43fca52 | PASS | [node1_express/](node1_express/) |
| Node 2 | https://github.com/heroku/node-js-getting-started | 8225dc9 | PASS | [node2_nodejs_getting_started/](node2_nodejs_getting_started/) |
| Mixed / monorepo | https://github.com/fastapi/full-stack-fastapi-template | a79cf1c | PASS | [mixed_fastapi_template/](mixed_fastapi_template/) |
| Invalid 1 | https://github.com/octo-nobody-xyz/this-repo-does-not-exist-123 | - | PASS | [invalid1_missing_repo/](invalid1_missing_repo/) |
| Invalid 2 | https://gitlab.com/gitlab-org/gitlab | - | PASS | [invalid2_not_github/](invalid2_not_github/) |
| Unsupported | https://github.com/spf13/cobra | - | PASS | [unsupported_go_cobra/](unsupported_go_cobra/) |
