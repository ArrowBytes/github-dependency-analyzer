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
  fillList("limitations", data.limitations);
  fillList("issues", data.issues.map((issue) => `${issue.code}: ${issue.message} ${issue.hint}`));
  document.getElementById("dependency-count").textContent = data.dependencies.length;
  const rows = document.getElementById("dependency-rows");
  rows.replaceChildren(...data.dependencies.map(dependencyRow));
  results.hidden = false;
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
  addCell(row, dependency.name);
  addCell(row, dependency.declared_specs.join(", ") || "(none)");
  addCell(row, dependency.version_certainty);
  addCell(row, dependency.status);
  const evidenceCell = document.createElement("td");
  dependency.evidence.forEach((item) => {
    const link = document.createElement("a");
    link.href = item.file_url;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = `${item.file_path}:${item.line}`;
    link.title = item.line_text;
    evidenceCell.append(link, " ");
  });
  row.append(evidenceCell);
  return row;
}

// Add a plain-text cell to a table row.
function addCell(row, text) {
  const cell = document.createElement("td");
  cell.textContent = text;
  row.append(cell);
}
