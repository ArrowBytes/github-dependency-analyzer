// Front end for the analyzer page: checks the URL, calls /api/analyze and shows the result.
// Text from the analyzed repository is always inserted with textContent (never innerHTML),
// so a malicious repository cannot inject HTML or scripts into this page.

const GITHUB_URL_PATTERN = /^https?:\/\/(www\.)?github\.com\/[^/\s]+\/[^/\s]+/i;

const form = document.getElementById("analyze-form");
const urlInput = document.getElementById("repo-url");
const analyzeButton = document.getElementById("analyze-button");
const urlError = document.getElementById("url-error");
const spinner = document.getElementById("spinner");
const messageBox = document.getElementById("message-box");
const results = document.getElementById("results");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = urlInput.value.trim();
  if (!GITHUB_URL_PATTERN.test(url)) {
    showUrlError("Please enter a link like https://github.com/owner/repo");
    return;
  }
  urlError.hidden = true;
  messageBox.hidden = true;
  results.hidden = true;
  setBusy(true);
  try {
    const response = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: url }),
    });
    const data = await response.json();
    if (response.ok) {
      showResults(data);
    } else {
      showError(data.error);
    }
  } catch (error) {
    showError({
      message: "Could not reach the analyzer server.",
      hint: "Check that 'flask run' is still running in your terminal.",
    });
  } finally {
    setBusy(false);
  }
});

// Disable the inputs and show the spinner while a request is running.
function setBusy(busy) {
  urlInput.disabled = busy;
  analyzeButton.disabled = busy;
  spinner.hidden = !busy;
}

// Show the small red message under the URL box (nothing is sent to the server).
function showUrlError(message) {
  urlError.textContent = message;
  urlError.hidden = false;
}

// Show the server's message and hint: a yellow warning box (e.g. the rate-limit
// pre-flight stop, which is temporary) or a red error box for everything else.
function showError(error) {
  const isWarning = error.severity === "warning";
  messageBox.className = isWarning ? "warning-box" : "error-box";
  document.getElementById("message-title").textContent = isWarning ? "Warning" : "Error";
  document.getElementById("message-text").textContent = error.message;
  document.getElementById("message-hint").textContent = error.hint || "";
  messageBox.hidden = false;
}

// Fill in every results section from the analysis JSON.
function showResults(data) {
  document.getElementById("snapshot-stamp").textContent = data.snapshot.stamp;
  showDownloads(data.run);
  fillList("limitations", data.limitations);
  document.getElementById("monorepo").textContent = data.summary.monorepo_reason;
  fillList("projects", data.projects.map(projectText));
  fillList(
    "not-analyzed",
    data.discovery.not_analyzed.map((item) => `${item.path} (${item.reason})`),
  );
  fillList("issues", data.issues.map((issue) => `${issue.code}: ${issue.message} ${issue.hint}`));
  document.getElementById("dependency-count").textContent = data.dependencies.length;
  const rows = document.getElementById("dependency-rows");
  rows.replaceChildren(...data.dependencies.map(dependencyRow));
  document.getElementById("observation-count").textContent = data.observations.length;
  const observations = data.observations.map(observationItem);
  if (observations.length === 0) {
    const none = document.createElement("li");
    none.textContent = "(none)";
    observations.push(none);
  }
  document.getElementById("observations").replaceChildren(...observations);
  results.hidden = false;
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
    link.className = "download";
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
    const link = document.createElement("a");
    link.href = place.url;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = place.line === null ? place.file : `${place.file}:${place.line}`;
    item.append(link, " ");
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

// Replace the items of a <ul> with one <li> per text.
function fillList(listId, texts) {
  const items = texts.map((text) => {
    const item = document.createElement("li");
    item.textContent = text;
    return item;
  });
  if (items.length === 0) {
    const none = document.createElement("li");
    none.textContent = "(none)";
    items.push(none);
  }
  document.getElementById(listId).replaceChildren(...items);
}

// Build one table row for a dependency.
function dependencyRow(dependency) {
  const row = document.createElement("tr");
  addCell(row, dependency.project_id);
  addCell(row, dependency.ecosystem);
  addCell(row, dependency.name);
  addCell(row, dependency.declared_specs.join(", ") || "(none)");
  addCell(row, dependency.version_certainty);
  addCell(row, dependency.status);
  const confidence = addCell(row, `${dependency.confidence} ${dependency.confidence_score}`);
  confidence.title = dependency.confidence_breakdown;
  addCell(row, dependency.purpose);
  const evidenceCell = document.createElement("td");
  dependency.evidence.forEach((item) => {
    const link = document.createElement("a");
    link.href = item.file_url;
    link.target = "_blank";
    link.rel = "noopener";
    const place = item.cell === null ? item.line : `cell ${item.cell}:${item.line}`;
    link.textContent = `${item.file_path}:${place}`;
    link.title = item.line_text;
    evidenceCell.append(link, " ");
  });
  row.append(evidenceCell);
  return row;
}

// Add a plain-text cell to a table row and return it.
function addCell(row, text) {
  const cell = document.createElement("td");
  cell.textContent = text;
  row.append(cell);
  return cell;
}
