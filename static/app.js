// Front end for the analyzer page: checks the URL, reads the Advanced options, calls
// /api/analyze and shows the result. Text from the analyzed repository is always inserted
// with textContent (never innerHTML), so a malicious repository cannot inject HTML or
// scripts into this page. PAGE (colours, limits) comes from the server, in index.html.

const GITHUB_URL_PATTERN = /^https?:\/\/(www\.)?github\.com\/[^/\s]+\/[^/\s]+/i;

const form = document.getElementById("analyze-form");
const urlInput = document.getElementById("repo-url");
const analyzeButton = document.getElementById("analyze-button");
const urlError = document.getElementById("url-error");
const optionFields = document.getElementById("options");
const optionsError = document.getElementById("options-error");
const loading = document.getElementById("loading");
const messageBox = document.getElementById("message-box");
const results = document.getElementById("results");

// The run in progress (null when idle): its AbortController, so Cancel can stop waiting.
let running = null;
// The last request sent, so "Try again" can send it again.
let lastRequest = null;

form.addEventListener("submit", (event) => {
  event.preventDefault();
  const url = urlInput.value.trim();
  urlError.hidden = true;
  optionsError.hidden = true;
  messageBox.hidden = true; // an old run's error must not sit next to a new problem
  if (!GITHUB_URL_PATTERN.test(url)) {
    showInlineError(urlError, "Please enter a link like https://github.com/owner/repo");
    urlInput.focus();
    return;
  }
  const { options, problem } = readOptions();
  if (problem) {
    document.getElementById("advanced").open = true;
    showInlineError(optionsError, problem);
    return;
  }
  runAnalysis({ url: url, options: options });
});

// Send one analysis request and show its result or its error. While it runs, the previous
// results (if any) stay on the page, dimmed, so nothing jumps around.
async function runAnalysis(request) {
  lastRequest = request;
  const controller = new AbortController();
  running = controller;
  setBusy(true, request.url);
  try {
    const response = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(request),
      signal: controller.signal,
    });
    let data = null;
    try {
      data = await response.json();
    } catch {
      data = null; // not JSON: e.g. an HTML error page from something in between
    }
    if (response.ok && data && !data.error) {
      showResults(data);
    } else if (data && data.error) {
      results.hidden = true;
      showError(data.error, response.status);
    } else {
      results.hidden = true;
      showError({
        code: "BadResponse",
        message: `The server sent an answer the page could not read (HTTP ${response.status}).`,
        hint: "Try again. If it keeps happening, check the terminal running flask for errors.",
      }, response.status);
    }
  } catch (error) {
    if (controller.signal.aborted) {
      showError({
        code: "Cancelled",
        severity: "warning",
        message: "You stopped waiting for this analysis.",
        hint: "The server may still finish this run in the background and save its files in output/.",
      });
    } else {
      results.hidden = true;
      showError({
        code: "NetworkError",
        message: "Could not reach the analyzer server.",
        hint: "Check that 'flask run' is still running in your terminal, then try again.",
      });
    }
  } finally {
    running = null;
    setBusy(false);
  }
}

document.getElementById("cancel-button").addEventListener("click", () => {
  if (running) running.abort();
});

// Read every named field of the Advanced options: checkboxes give true/false, number boxes
// numbers, the rest text. A number box that is empty or out of range is a problem (shown in
// red under the options; nothing is sent). The server checks every value again.
function readOptions() {
  const options = {};
  for (const field of optionFields.elements) {
    if (!field.name) continue;
    if (field.type === "checkbox") {
      options[field.name] = field.checked;
    } else if (field.type === "number") {
      if (field.value === "" || !field.checkValidity()) {
        const label = field.labels[0].textContent.trim();
        return { problem: `${label}: enter a number from ${field.min} to ${field.max}.` };
      }
      options[field.name] = Number(field.value);
    } else {
      options[field.name] = field.value;
    }
  }
  return { options: options };
}

// While a request is running: disable the inputs, show the loading panel with a timer,
// mark the Analyze button busy and dim the previous results (they cannot be used meanwhile).
let loadingTimer = null;
function setBusy(busy, url) {
  urlInput.disabled = busy;
  analyzeButton.disabled = busy;
  analyzeButton.setAttribute("aria-busy", String(busy));
  analyzeButton.textContent = busy ? "Analyzing…" : "Analyze";
  optionFields.disabled = busy;
  loading.hidden = !busy;
  results.classList.toggle("stale", busy);
  results.inert = busy;
  clearInterval(loadingTimer);
  const time = document.getElementById("loading-time");
  time.textContent = "";
  if (!busy) return;
  document.getElementById("loading-title").textContent = `Analyzing ${repoName(url)}…`;
  const started = Date.now();
  loadingTimer = setInterval(() => {
    const seconds = Math.round((Date.now() - started) / 1000);
    time.textContent = seconds < 45
      ? `${seconds} s so far.`
      : `${seconds} s so far. Big repositories can take a minute or more.`;
  }, 1000);
}

// "owner/repo" from a GitHub link (the URL was already checked), for the loading title.
function repoName(url) {
  const match = url.match(/github\.com\/([^/\s]+)\/([^/\s#?]+)/i);
  return match ? `${match[1]}/${match[2].replace(/\.git$/, "")}` : "the repository";
}

// Show a small red message under the URL box or the options (nothing is sent to the server).
function showInlineError(element, message) {
  element.textContent = message;
  element.hidden = false;
}

// Each error code gets a plain title and, where it helps, one action button.
// retry: send the same request again; url: fix the link; options: fix the Advanced options.
const ERROR_INFO = {
  InvalidURL: { title: "That link can't be analyzed", action: "url" },
  InvalidConfig: { title: "An option has a value that isn't allowed", action: "options" },
  RepoNotFoundOrPrivate: { title: "Repository not found (or private)", action: "url" },
  EmptyRepo: { title: "This repository is empty", action: "url" },
  AccessBlocked: { title: "GitHub blocks access to this repository", action: "url" },
  RateLimit: { title: "GitHub's rate limit is almost used up", action: "retry" },
  GitHubAPIError: { title: "GitHub did not answer properly", action: "retry" },
  UnsupportedRepo: { title: "No Python or Node.js project found", action: "url" },
  InternalError: { title: "Something went wrong in the analyzer", action: "retry" },
  BadResponse: { title: "Unexpected answer from the server", action: "retry" },
  NetworkError: { title: "The analyzer server can't be reached", action: "retry" },
  Cancelled: { title: "Cancelled", action: "retry" },
};
const ACTION_TEXT = { retry: "Try again", url: "Change the link", options: "Open Advanced options" };

// Show an error (red) or warning (yellow) with its title, message, hint, one action button
// and the code (+ HTTP status) in small print for bug reports. Focus moves to the box.
function showError(error, httpStatus) {
  const isWarning = error.severity === "warning";
  const info = ERROR_INFO[error.code] || { title: isWarning ? "Warning" : "Error", action: "retry" };
  messageBox.className = isWarning ? "warning-box" : "error-box";
  document.getElementById("message-title").textContent = info.title;
  document.getElementById("message-text").textContent = error.message;
  document.getElementById("message-hint").textContent = error.hint || "";
  const action = document.getElementById("message-action");
  action.textContent = ACTION_TEXT[info.action];
  action.dataset.action = info.action;
  action.className = isWarning ? "outline" : "outline secondary";
  action.hidden = info.action === "retry" && !lastRequest;
  const code = error.code ? `Code: ${error.code}` : "";
  document.getElementById("message-code").textContent = httpStatus ? `${code} · HTTP ${httpStatus}` : code;
  messageBox.hidden = false;
  messageBox.focus();
}

document.getElementById("message-action").addEventListener("click", (event) => {
  const action = event.currentTarget.dataset.action;
  if (action === "retry" && lastRequest) {
    messageBox.hidden = true;
    runAnalysis(lastRequest);
  } else if (action === "options") {
    const advanced = document.getElementById("advanced");
    advanced.open = true;
    advanced.querySelector("summary").focus();
  } else {
    urlInput.focus();
    urlInput.select();
  }
});

// Fill in every results section from the analysis JSON. The graphs are drawn later, when
// their tab is first opened (see openGraphs).
function showResults(data) {
  showStamp(data.snapshot);
  showDownloads(data.run);
  showSummary(data.summary);
  showCards(data.summary);
  fillRows("settings-rows", Object.entries(data.config).map(([key, value]) => [key, settingText(value)]));
  const notProof = PAGE.notProof;
  document.getElementById("not-proof").textContent = notProof[0].toLowerCase() + notProof.slice(1);
  fillList("limitations", data.limitations);
  document.getElementById("issue-count").textContent = data.issues.length;
  fillList(
    "issues",
    data.issues.map((issue) => `[${issue.severity}] ${issue.code} ${issue.file}: ${issue.message} ${issue.hint}`),
  );
  fillList("projects", data.projects.map(projectText));
  fillList(
    "not-analyzed",
    data.discovery.not_analyzed.map((item) => `${item.path} (${item.reason})`),
  );
  setTable(data.dependencies);
  const observations = data.observations.map(observationItem);
  if (observations.length === 0) {
    observations.push(textItem("(none)"));
  }
  document.getElementById("observations").replaceChildren(...observations);
  setTabCount("dependency-count", data.dependencies.length);
  setTabCount("observation-count", data.observations.length);
  setTabCount("project-count", data.projects.length);
  setTabCount("limitations-count", data.limitations.length + data.issues.length);
  pendingGraphs = data.graphs;
  results.hidden = false;
  drawCharts( // after the results are shown: the charts take their boxes' width
    data.dependencies,
    data.summary,
    { status: PAGE.statusOrder, confidence: CONFIDENCE_ORDER, certainty: CERTAINTY_ORDER },
    showOnly,
  );
  selectTab(document.getElementById("tab-dependencies"), false); // a new run starts here
}

// The stamp bar: "owner/repo @ branch · commit abc1234 · committed … · analyzed …".
// The commit links to GitHub; hovering it shows the commit message.
function showStamp(snapshot) {
  const repo = document.createElement("strong");
  repo.textContent = `${snapshot.owner}/${snapshot.repo}`;
  const branch = document.createElement("code");
  branch.textContent = snapshot.branch;
  const commit = githubLink(
    `https://github.com/${snapshot.owner}/${snapshot.repo}/commit/${snapshot.sha}`,
    snapshot.sha.slice(0, 7),
  );
  commit.className = "mono";
  commit.title = snapshot.commit_message;
  document.getElementById("snapshot-stamp").replaceChildren(
    repo, " @ ", branch, " · commit ", commit,
    ` · committed ${utcTime(snapshot.commit_date)} · analyzed ${utcTime(snapshot.analyzed_at)}`,
  );
}

// "2026-10-30T15:05:20Z" → "2026-10-30 15:05 UTC" (GitHub and the analyzer use UTC).
function utcTime(isoTime) {
  return `${isoTime.slice(0, 16).replace("T", " ")} UTC`;
}

// The five summary cards. The overall-confidence card also lists its reasons.
function showCards(summary) {
  const confidence = summary.by_confidence;
  setCard("card-dependencies", summary.dependency_count,
    ["High", "Medium", "Low"].map((level) => `${level} ${confidence[level] || 0}`).join(" · "));
  const severities = summary.observations;
  const observations = Object.values(severities).reduce((total, count) => total + count, 0);
  setCard("card-observations", observations,
    `${severities.warning || 0} warning(s) · ${severities.info || 0} info`);
  setCard("card-projects", summary.project_count, `Monorepo: ${summary.monorepo_reason}`);
  setCard("card-files", `${summary.source_files_scanned} / ${summary.source_files_total}`,
    `${summary.files_examined} of ${summary.files_total} repository files used`);
}

// Set one card's big value and its small note.
function setCard(id, value, note) {
  document.getElementById(id).textContent = String(value);
  document.getElementById(`${id}-note`).textContent = note;
}

// A tab's count, shown as "(7)".
function setTabCount(id, count) {
  document.getElementById(id).textContent = `(${count})`;
}

// ---- Tabs ----
// Plain buttons with role="tab" (index.html). Click or arrow keys select a tab; only the
// selected tab is in the Tab-key order (tabindex 0), the others are reached with the arrows.
const tabs = [...document.querySelectorAll('[role="tab"]')];
tabs.forEach((tab) => tab.addEventListener("click", () => selectTab(tab, false)));
document.querySelector('[role="tablist"]').addEventListener("keydown", (event) => {
  const index = tabs.indexOf(document.activeElement);
  if (index === -1) return;
  const moves = {
    ArrowRight: (index + 1) % tabs.length,
    ArrowLeft: (index - 1 + tabs.length) % tabs.length,
    Home: 0,
    End: tabs.length - 1,
  };
  if (!(event.key in moves)) return;
  event.preventDefault();
  selectTab(tabs[moves[event.key]], true);
});

// Show one tab's panel and hide the others; focus the tab when chosen with the keyboard.
function selectTab(selected, focus) {
  tabs.forEach((tab) => {
    const isSelected = tab === selected;
    tab.setAttribute("aria-selected", String(isSelected));
    tab.tabIndex = isSelected ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !isSelected;
  });
  if (focus) selected.focus();
  if (selected.id === "tab-graphs") openGraphs();
}

// The graphs of the latest run, until they are drawn. A graph cannot be drawn into a hidden
// tab (its box has no size yet), so they are drawn the first time the Graphs tab is opened.
let pendingGraphs = null;
function openGraphs() {
  if (pendingGraphs !== null) {
    showGraphs(pendingGraphs, PAGE.colors, PAGE.bigGraphNodes);
    pendingGraphs = null;
  } else {
    // Already drawn: the window may have changed size while the tab was hidden.
    Object.values(graphNetworks).forEach((network) => network.redraw());
  }
}

// The summary: INCOMPLETE warning, overall confidence with its reasons (in its card), and the
// numbers under "More details".
function showSummary(summary) {
  const incomplete = document.getElementById("incomplete");
  incomplete.hidden = !summary.incomplete;
  incomplete.textContent = summary.incomplete
    ? `INCOMPLETE: ${summary.missed_files.length} file(s) could not be downloaded: ` +
      summary.missed_files.join(", ")
    : "";
  const level = document.getElementById("overall-level");
  level.textContent = summary.overall_confidence.level;
  level.className = `card-value level level-${summary.overall_confidence.level}`;
  fillList("overall-reasons", summary.overall_confidence.reasons);
  const api = summary.api_usage;
  let apiText = `${api.calls_used} call(s) used`;
  if (api.remaining !== null) apiText += `, ${api.remaining} of ${api.limit} left`;
  if (!api.has_token) apiText += " (no token: 60 calls per hour)";
  fillRows("summary-rows", [
    ["Project types", summary.project_types.join(", ") || "none"],
    ["Projects", String(summary.project_count)],
    ["Monorepo", summary.monorepo_reason],
    [
      "Files",
      `${summary.files_total} in the repository: ${summary.files_examined} examined, ` +
        `${summary.files_skipped} in skipped folders, ${summary.files_other} of no interest`,
    ],
    ["Source files", `${summary.source_files_scanned} of ${summary.source_files_total} scanned for imports`],
    ["Direct dependencies", String(summary.dependency_count)],
    ["By status", countsText(summary.by_status)],
    ["By confidence", countsText(summary.by_confidence)],
    ["Observations", countsText(summary.observations)],
    ["GitHub API", apiText],
  ]);
}

// "a: 1; b: 2", or "none" for no counts.
function countsText(counts) {
  const parts = Object.entries(counts).map(([name, count]) => `${name}: ${count}`);
  return parts.join("; ") || "none";
}

// A setting's value as text (lists joined with commas).
function settingText(value) {
  if (Array.isArray(value)) return value.join(", ") || "(none)";
  if (value === "") return "(none)";
  return String(value);
}

// Replace the rows of a two-column table body with [heading, text] pairs.
function fillRows(bodyId, pairs) {
  const rows = pairs.map(([heading, text]) => {
    const row = document.createElement("tr");
    const head = document.createElement("th");
    head.textContent = heading;
    row.append(head);
    addCell(row, text);
    return row;
  });
  document.getElementById(bodyId).replaceChildren(...rows);
}

// "Download JSON" / "Download HTML report" links for the files this run saved
// (the "output" setting decides which exist).
const DOWNLOADS = [
  ["analysis.json", "Download JSON"],
  ["report.html", "Download HTML report"],
];
function showDownloads(run) {
  const links = DOWNLOADS.filter(([file]) => run.files.includes(file)).map(([file, text]) => {
    const link = document.createElement("a");
    link.href = `/download/${encodeURIComponent(run.id)}/${file}`;
    link.textContent = text;
    link.className = "download outline"; // Pico draws a link with role="button" as a button
    link.setAttribute("role", "button");
    return link;
  });
  document.getElementById("downloads").replaceChildren(...links);
}

// One observation: severity, code, project, dependency, message, then up to 5 evidence links.
const MAX_OBSERVATION_LINKS = 5;
function observationItem(observation) {
  const item = document.createElement("li");
  item.className = observation.severity === "warning" ? "observation-warning" : "observation-info";
  const about = observation.dependency ? ` ${observation.dependency}` : "";
  item.append(
    `[${observation.severity}] ${observation.code} ${observation.project_id}${about}: `,
    observation.message,
    " ",
  );
  observation.evidence.slice(0, MAX_OBSERVATION_LINKS).forEach((place) => {
    const text = place.line === null ? place.file : `${place.file}:${place.line}`;
    item.append(githubLink(place.url, text), " ");
  });
  const more = observation.evidence.length - MAX_OBSERVATION_LINKS;
  if (more > 0) {
    item.append(`(+${more} more)`);
  }
  return item;
}

// One line describing a project: where it is, its files, and how many sources get scanned.
function projectText(project) {
  const name = project.has_manifest ? project.id : `${project.id} (no manifest)`;
  const parts = [
    `manifests: ${project.manifests.join(", ") || "none"}`,
    `lockfiles: ${project.lockfiles.join(", ") || "none"}`,
  ];
  if (project.docker_files.length > 0) {
    parts.push(`Docker: ${project.docker_files.join(", ")}`);
  }
  if (project.file_links.length > 0) {
    const links = project.file_links.map((link) => `${link.file}:${link.line} → ${link.target}`);
    parts.push(`links: ${links.join(", ")}`);
  }
  if (project.workspace_root !== null) {
    parts.push(`workspace member of '${project.workspace_root}'`);
  }
  const info = Object.entries(project.info).map(([key, value]) => `${key} ${value}`);
  if (info.length > 0) {
    parts.push(`info: ${info.join(", ")}`);
  }
  parts.push(`source files: scanned ${project.source_files.length} of ${project.source_files_total}`);
  return `${name}: ${parts.join("; ")}`;
}

// A list item holding plain text.
function textItem(text) {
  const item = document.createElement("li");
  item.textContent = text;
  return item;
}

// Replace the items of a <ul> with one <li> per text.
function fillList(listId, texts) {
  const items = texts.map(textItem);
  if (items.length === 0) {
    items.push(textItem("(none)"));
  }
  document.getElementById(listId).replaceChildren(...items);
}

// A link to a place on GitHub, opened in a new tab.
function githubLink(url, text) {
  const link = document.createElement("a");
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener";
  link.textContent = text;
  return link;
}

// Two table rows for a dependency: the row itself and a hidden row under it with its
// evidence. Clicking the row (or its button) opens and closes the evidence row; the
// evidence is built the first time it is opened, so big repositories stay fast.
const DEPENDENCY_COLUMNS = 8;
function dependencyRows(dependency) {
  const row = document.createElement("tr");
  row.className = "dependency";
  addCell(row, dependency.project_id);
  const name = addCell(row, dependency.name);
  const ecosystem = document.createElement("small");
  ecosystem.textContent = ` (${dependency.ecosystem})`;
  name.append(ecosystem);
  addCell(row, dependency.resolved_version || dependency.declared_specs.join(", ") || "none");
  addCell(row, "").append(badge(dependency.version_certainty, "badge-certainty"));
  const statusBadge = badge(dependency.status, "badge-status");
  statusBadge.style.setProperty("--badge-color", PAGE.colors.status[dependency.status] || PAGE.colors.unknown);
  statusBadge.prepend(statusSymbol(dependency.status));
  addCell(row, "").append(statusBadge);
  const confidence = addCell(row, ` ${dependency.confidence_score}`);
  confidence.prepend(badge(dependency.confidence, `badge-level level-${dependency.confidence}`));
  confidence.title = dependency.confidence_breakdown;
  addCell(row, dependency.purpose);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "evidence-button outline secondary";
  button.textContent = `Show ${dependency.evidence.length}`;
  button.setAttribute("aria-expanded", "false");
  const buttonCell = document.createElement("td");
  buttonCell.append(button);
  row.append(buttonCell);

  const detailRow = document.createElement("tr");
  detailRow.className = "evidence-row";
  detailRow.hidden = true;
  row.addEventListener("click", (event) => {
    if (event.target.closest("a")) return; // a link inside the row: just follow it
    if (detailRow.childElementCount === 0) {
      const cell = document.createElement("td");
      cell.colSpan = DEPENDENCY_COLUMNS;
      cell.append(...evidenceDetails(dependency));
      detailRow.append(cell);
    }
    detailRow.hidden = !detailRow.hidden;
    button.textContent = `${detailRow.hidden ? "Show" : "Hide"} ${dependency.evidence.length}`;
    button.setAttribute("aria-expanded", String(!detailRow.hidden));
  });
  return [row, detailRow];
}

// What an opened dependency row shows: the confidence breakdown, any conflicts and notes,
// and a table of every clue with a link to the exact line on GitHub.
function evidenceDetails(dependency) {
  const parts = [];
  const breakdown = document.createElement("p");
  breakdown.textContent = `Confidence: ${dependency.confidence_breakdown}`;
  parts.push(breakdown);
  const notes = [
    ...dependency.conflicts.map((conflict) => `Conflict: ${conflict}`),
    ...dependency.notes,
  ];
  if (notes.length > 0) {
    const list = document.createElement("ul");
    list.append(...notes.map(textItem));
    parts.push(list);
  }
  const table = document.createElement("table");
  const head = document.createElement("tr");
  ["Kind", "Where", "Line", "Scope", "Tags"].forEach((title) => {
    const cell = document.createElement("th");
    cell.textContent = title;
    head.append(cell);
  });
  table.append(head);
  dependency.evidence.forEach((item) => {
    const row = document.createElement("tr");
    addCell(row, item.kind);
    const cellPart = item.cell === null ? "" : `cell ${item.cell}:`;
    const where = document.createElement("td");
    where.append(githubLink(item.file_url, `${item.file_path}:${cellPart}${item.line}`));
    row.append(where);
    const line = document.createElement("td");
    const code = document.createElement("code");
    code.textContent = item.line_text;
    line.append(code);
    row.append(line);
    addCell(row, item.scope);
    addCell(row, item.tags.join(", "));
    table.append(row);
  });
  parts.push(table);
  return parts;
}

// A small rounded label ("pill") holding one value, e.g. a status or a confidence level.
function badge(text, className) {
  const pill = document.createElement("span");
  pill.className = `badge ${className}`;
  pill.textContent = text;
  return pill;
}

// A status's shape symbol (● ◆ ▲ ★ ■ ⬢) in its colour: the same clues as the graph nodes,
// so a status never depends on colour alone. Hidden from screen readers (the text says it).
function statusSymbol(status) {
  const symbol = document.createElement("span");
  symbol.className = "shape";
  symbol.setAttribute("aria-hidden", "true");
  symbol.style.color = PAGE.colors.status[status] || PAGE.colors.unknown;
  symbol.textContent = (PAGE.colors.symbols || {})[status] || "\u25cf";
  return symbol;
}

// Add a plain-text cell to a table row and return it.
function addCell(row, text) {
  const cell = document.createElement("td");
  cell.textContent = text;
  row.append(cell);
  return cell;
}

// Info buttons (ⓘ): each one shows or hides the help text named by its aria-controls.
// Esc closes every open help text. A button inside a table header must not sort or open rows.
document.querySelectorAll("button.info").forEach((button) => {
  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    const open = button.getAttribute("aria-expanded") !== "true";
    setHelp(button, open);
  });
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  document.querySelectorAll('button.info[aria-expanded="true"]').forEach((button) => setHelp(button, false));
});

function setHelp(button, open) {
  button.setAttribute("aria-expanded", String(open));
  document.getElementById(button.getAttribute("aria-controls")).hidden = !open;
}

// ---- Dependency table: search, filters and sorting (M14 step 3) ----
// Every run's rows are kept in tableEntries; filtering hides rows (and their evidence rows)
// with the "filtered" class, sorting moves both rows of each pair together. Nothing is
// fetched again: it all works on the rows already on the page.
const CERTAINTY_ORDER = ["exact", "constrained", "unbounded", "unknown", "conflicting"];
const CONFIDENCE_ORDER = ["High", "Medium", "Low"];
const depSearch = document.getElementById("dep-search");
const filterSelects = [...document.querySelectorAll("#table-tools select[data-filter]")];
const sortButtons = [...document.querySelectorAll("button.sort")];
let tableEntries = [];
let sortState = { key: "", ascending: true };

// The value a filter compares for one dependency.
const FILTER_VALUES = {
  project: (dependency) => dependency.project_id,
  ecosystem: (dependency) => dependency.ecosystem,
  status: (dependency) => dependency.status,
  confidence: (dependency) => dependency.confidence,
  certainty: (dependency) => dependency.version_certainty,
};

// The value a column sorts by: words sort A–Z, ordered values by their place in a list.
const SORT_KEYS = {
  project: (dependency) => dependency.project_id,
  name: (dependency) => dependency.name,
  version: (dependency) => versionText(dependency),
  certainty: (dependency) => rank(CERTAINTY_ORDER, dependency.version_certainty),
  status: (dependency) => rank(PAGE.statusOrder, dependency.status),
  confidence: (dependency) => -dependency.confidence_score, // highest score first
  purpose: (dependency) => dependency.purpose,
};

function versionText(dependency) {
  return dependency.resolved_version || dependency.declared_specs.join(", ") || "none";
}

function rank(order, value) {
  const index = order.indexOf(value);
  return index === -1 ? order.length : index;
}

// Put a new run's dependencies in the table, fill the filter lists and reset the tools.
function setTable(dependencies) {
  tableEntries = dependencies.map((dependency, index) => {
    const [row, detailRow] = dependencyRows(dependency);
    return { dependency, row, detailRow, index };
  });
  depSearch.value = "";
  filterSelects.forEach((select) => fillFilter(select, dependencies));
  sortState = { key: "", ascending: true };
  showTable();
}

// One option per value found in this run (with its count), in a sensible order.
function fillFilter(select, dependencies) {
  const key = select.dataset.filter;
  const counts = new Map();
  dependencies.forEach((dependency) => {
    const value = FILTER_VALUES[key](dependency);
    counts.set(value, (counts.get(value) || 0) + 1);
  });
  const order = { certainty: CERTAINTY_ORDER, confidence: CONFIDENCE_ORDER,
                  status: PAGE.statusOrder }[key];
  const values = [...counts.keys()].sort((a, b) =>
    order ? rank(order, a) - rank(order, b) : String(a).localeCompare(String(b)));
  const first = select.options[0];
  select.replaceChildren(first, ...values.map((value) => {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = `${value} (${counts.get(value)})`;
    return option;
  }));
  select.value = "";
}

// Does a dependency match the search words and every chosen filter?
function matches(dependency) {
  for (const select of filterSelects) {
    if (select.value && FILTER_VALUES[select.dataset.filter](dependency) !== select.value) return false;
  }
  const words = depSearch.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const text = [dependency.name, dependency.project_id, versionText(dependency), dependency.purpose,
                dependency.ecosystem].join(" ").toLowerCase();
  return words.every((word) => text.includes(word));
}

// Sort, then show the rows that match and hide the rest; update the "Showing" line.
function showTable() {
  const entries = [...tableEntries];
  if (sortState.key) {
    const key = SORT_KEYS[sortState.key];
    const direction = sortState.ascending ? 1 : -1;
    entries.sort((a, b) => {
      const x = key(a.dependency);
      const y = key(b.dependency);
      const order = typeof x === "number" ? x - y : String(x).localeCompare(String(y));
      return order * direction || a.index - b.index; // ties keep the analyzer's order
    });
  }
  let shown = 0;
  entries.forEach((entry) => {
    const visible = matches(entry.dependency);
    entry.row.classList.toggle("filtered", !visible);
    entry.detailRow.classList.toggle("filtered", !visible);
    if (visible) shown += 1;
  });
  const tableRows = entries.flatMap((entry) => [entry.row, entry.detailRow]);
  if (shown === 0) tableRows.push(emptyRow(entries.length === 0));
  document.getElementById("dependency-rows").replaceChildren(...tableRows);
  const filtering = shown !== entries.length;
  document.getElementById("dep-shown").textContent = entries.length === 0
    ? "No dependencies found."
    : filtering ? `Showing ${shown} of ${entries.length} dependencies.` : `Showing all ${entries.length} dependencies.`;
  sortButtons.forEach((button) => {
    const active = button.dataset.sort === sortState.key;
    button.closest("th").setAttribute("aria-sort",
      active ? (sortState.ascending ? "ascending" : "descending") : "none");
  });
}

// The one row shown when the table has nothing to show: no dependencies at all, or none
// that match the search and filters (with a button to clear them).
function emptyRow(noDependencies) {
  const row = document.createElement("tr");
  row.className = "empty-row";
  const cell = document.createElement("td");
  cell.colSpan = DEPENDENCY_COLUMNS;
  if (noDependencies) {
    cell.textContent = "No direct dependencies were found. The Projects and Limitations & issues "
      + "tabs show what was read.";
  } else {
    cell.textContent = "No dependencies match the search and filters. ";
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "outline secondary";
    clear.textContent = "Clear filters";
    clear.addEventListener("click", clearFilters);
    cell.append(clear);
  }
  row.append(cell);
  return row;
}

depSearch.addEventListener("input", showTable);
filterSelects.forEach((select) => select.addEventListener("change", showTable));
function clearFilters() {
  depSearch.value = "";
  filterSelects.forEach((select) => { select.value = ""; });
  showTable();
  depSearch.focus();
}
document.getElementById("clear-filters").addEventListener("click", clearFilters);
// Click a column name: sort by it; click again: reverse the order.
sortButtons.forEach((button) => button.addEventListener("click", () => {
  const key = button.dataset.sort;
  sortState = { key, ascending: sortState.key === key ? !sortState.ascending : true };
  showTable();
}));

// A chart bar was chosen: show only that value in the Dependencies table (other filters and
// the search are cleared, so the count matches the bar) and bring the table into view.
function showOnly(filterKey, value) {
  depSearch.value = "";
  filterSelects.forEach((select) => {
    select.value = select.dataset.filter === filterKey ? value : "";
  });
  showTable();
  selectTab(document.getElementById("tab-dependencies"), false);
  document.getElementById("table-tools").scrollIntoView({ behavior: "smooth", block: "start" });
}
