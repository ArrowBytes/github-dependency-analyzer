// Small SVG charts for the analyzer page (M14 step 4): a thin High / Medium / Low bar in the
// "Direct dependencies" card, and four "At a glance" bar charts (by status, confidence,
// version certainty and project). They are drawn by hand as SVG: no chart library, so the
// page still works offline. Every bar carries its name and count as text (colour is never
// the only clue) and can be clicked or chosen with the keyboard to filter the table.
// Names from the analyzed repository are set with textContent, never as HTML.

const SVG_NS = "http://www.w3.org/2000/svg";
// Charts are drawn at their box's real width (1 SVG unit = 1 pixel), so text stays at its
// CSS size; they are redrawn when the box changes size.
const ROW_HEIGHT = 26;
const BAR_THICKNESS = 12;
const CHAR_WIDTH = 7; // rough width of one 12px character, to shorten long names

// Make an SVG element with the given attributes.
function svgElement(tag, attributes) {
  const element = document.createElementNS(SVG_NS, tag);
  Object.entries(attributes || {}).forEach(([name, value]) => element.setAttribute(name, value));
  return element;
}

// A bar from the baseline (x) to the right: square at the baseline, 4px rounded tip.
function barPath(x, y, width, height) {
  const r = Math.min(4, width, height / 2);
  return `M${x},${y} H${x + width - r} Q${x + width},${y} ${x + width},${y + r} `
    + `V${y + height - r} Q${x + width},${y + height} ${x + width - r},${y + height} H${x} Z`;
}

// Shorten a long name to fit the label column; the full name stays in the tooltip.
function shortLabel(text, labelWidth) {
  const maxChars = Math.max(4, Math.floor((labelWidth - 8) / CHAR_WIDTH));
  return text.length > maxChars ? `${text.slice(0, maxChars - 1)}…` : text;
}

function share(count, total) {
  return total === 0 ? "0%" : `${Math.round((count / total) * 100)}%`;
}

// A horizontal bar chart. rows: [{label, count, color, value}]; value is what onPick gets
// (null: the row cannot be picked, e.g. "Other"). Returns the <svg>.
function barChart(title, rows, total, onPick, chartWidth) {
  const height = rows.length * ROW_HEIGHT;
  const labelWidth = Math.round(Math.min(190, Math.max(110, chartWidth * 0.48)));
  const svg = svgElement("svg", {
    viewBox: `0 0 ${chartWidth} ${height}`,
    width: chartWidth,
    height,
    class: "bar-chart",
    role: "group",
    "aria-label": `${title}: ${rows.map((row) => `${row.label} ${row.count}`).join(", ")}`,
  });
  const maxCount = Math.max(1, ...rows.map((row) => row.count));
  const barSpace = chartWidth - labelWidth - 40; // leave room for the count at the tip
  rows.forEach((row, index) => {
    const y = index * ROW_HEIGHT;
    const group = svgElement("g", { class: "bar-row" });
    const description = `${row.label}: ${row.count} of ${total} (${share(row.count, total)})`;
    const tooltip = svgElement("title");
    tooltip.textContent = row.value === null ? description : `${description}. Click to show them in the table.`;
    group.append(tooltip);
    // The whole row is the hit area (bigger than the bar), so it is easy to hover or click.
    group.append(svgElement("rect", { class: "bar-hit", x: 0, y, width: chartWidth, height: ROW_HEIGHT }));
    const label = svgElement("text", { class: "bar-label", x: 0, y: y + ROW_HEIGHT / 2, "dominant-baseline": "central" });
    if (row.symbol) {
      // The status's shape (as in the graphs), in its colour, before the name.
      const symbol = svgElement("tspan", { fill: row.color, "aria-hidden": "true" });
      symbol.textContent = `${row.symbol} `;
      label.append(symbol);
    }
    label.append(shortLabel(row.label, labelWidth - (row.symbol ? 16 : 0)));
    group.append(label);
    const width = row.count === 0 ? 0 : Math.max(3, (row.count / maxCount) * barSpace);
    const barY = y + (ROW_HEIGHT - BAR_THICKNESS) / 2;
    if (width > 0) {
      group.append(svgElement("path", { class: "bar", d: barPath(labelWidth, barY, width, BAR_THICKNESS), fill: row.color }));
    }
    const count = svgElement("text", {
      class: "bar-count", x: labelWidth + width + 6, y: y + ROW_HEIGHT / 2, "dominant-baseline": "central",
    });
    count.textContent = row.count;
    group.append(count);
    if (row.value !== null && row.count > 0 && onPick) {
      group.classList.add("pickable");
      group.setAttribute("tabindex", "0");
      group.setAttribute("role", "button");
      group.setAttribute("aria-label", `${description}. Show them in the table.`);
      group.addEventListener("click", () => onPick(row.value));
      group.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onPick(row.value);
        }
      });
    }
    svg.append(group);
  });
  return svg;
}

// Count dependencies by a value, in a fixed order (values not in the order go last, A–Z).
function countBy(dependencies, valueOf, order) {
  const counts = new Map(order.map((value) => [value, 0]));
  dependencies.forEach((dependency) => {
    const value = valueOf(dependency);
    counts.set(value, (counts.get(value) || 0) + 1);
  });
  const extra = [...counts.keys()].filter((value) => !order.includes(value)).sort();
  return [...order, ...extra].map((value) => [value, counts.get(value)]);
}

// The thin High / Medium / Low bar for the "Direct dependencies" card: one whole split into
// parts, 2px gaps between parts, fully rounded ends, no text (the card note gives the numbers).
function levelStrip(byConfidence, colors) {
  const levels = ["High", "Medium", "Low"];
  const total = levels.reduce((sum, level) => sum + (byConfidence[level] || 0), 0);
  const svg = svgElement("svg", {
    viewBox: "0 0 100 8", preserveAspectRatio: "none", class: "level-strip", role: "img",
    "aria-label": `Confidence: ${levels.map((level) => `${level} ${byConfidence[level] || 0}`).join(", ")}`,
  });
  if (total === 0) return svg;
  const parts = levels.filter((level) => byConfidence[level]);
  const gap = 0.8; // about 2px at card width
  const usable = 100 - gap * (parts.length - 1);
  let x = 0;
  parts.forEach((level) => {
    const width = (byConfidence[level] / total) * usable;
    const part = svgElement("rect", { x, y: 0, width, height: 8, rx: 4, fill: colors[level] });
    const tooltip = svgElement("title");
    tooltip.textContent = `${level}: ${byConfidence[level]} (${share(byConfidence[level], total)})`;
    part.append(tooltip);
    svg.append(part);
    x += width + gap;
  });
  return svg;
}

// Draw everything for one run. onPick(filterKey, value) is called when a bar is chosen.
// Call it once the results are visible (a hidden box has no width).
let lastCharts = null;
function drawCharts(dependencies, summary, order, onPick) {
  lastCharts = [dependencies, summary, order, onPick];
  const style = getComputedStyle(document.documentElement);
  const levelColors = {
    High: style.getPropertyValue("--level-high").trim(),
    Medium: style.getPropertyValue("--level-medium").trim(),
    Low: style.getPropertyValue("--level-low").trim(),
  };
  const accent = style.getPropertyValue("--chart-bar").trim();
  const total = dependencies.length;
  const strip = document.getElementById("card-dependencies-strip");
  strip.replaceChildren(levelStrip(summary.by_confidence, levelColors));

  const statusRows = countBy(dependencies, (d) => d.status, order.status)
    .filter(([, count]) => count > 0)
    .map(([value, count]) => ({
      label: value, count, color: PAGE.colors.status[value] || PAGE.colors.unknown, value,
      symbol: (PAGE.colors.symbols || {})[value],
    }));
  const confidenceRows = countBy(dependencies, (d) => d.confidence, order.confidence)
    .map(([value, count]) => ({ label: value, count, color: levelColors[value] || accent, value }));
  const certaintyRows = countBy(dependencies, (d) => d.version_certainty, order.certainty)
    .filter(([, count]) => count > 0)
    .map(([value, count]) => ({ label: value, count, color: accent, value }));
  // Projects: the biggest six by count, the rest folded into one "Other" row.
  const projectCounts = countBy(dependencies, (d) => d.project_id, [])
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const projectRows = projectCounts.slice(0, 6)
    .map(([value, count]) => ({ label: value, count, color: accent, value }));
  const rest = projectCounts.slice(6);
  if (rest.length > 0) {
    projectRows.push({
      label: `Other (${rest.length} projects)`, count: rest.reduce((sum, [, count]) => sum + count, 0),
      color: accent, value: null,
    });
  }

  const charts = [
    ["chart-status", "By status", statusRows, "status"],
    ["chart-confidence", "By confidence", confidenceRows, "confidence"],
    ["chart-certainty", "By version certainty", certaintyRows, "certainty"],
    ["chart-project", "By project", projectRows, "project"],
  ];
  charts.forEach(([id, title, rows, filterKey]) => {
    const box = document.getElementById(id);
    box.replaceChildren(rows.length === 0
      ? Object.assign(document.createElement("p"), { className: "note", textContent: "No dependencies." })
      : barChart(title, rows, total, (value) => onPick(filterKey, value), Math.max(200, box.clientWidth)));
  });
}

// Redraw at the new width when the chart boxes change size (window resized, phone turned).
let redrawPending = false;
let lastWidth = 0;
new ResizeObserver(() => {
  const width = document.getElementById("chart-status").clientWidth;
  if (!lastCharts || redrawPending || width === 0 || width === lastWidth) return;
  lastWidth = width;
  redrawPending = true;
  requestAnimationFrame(() => {
    redrawPending = false;
    drawCharts(...lastCharts);
  });
}).observe(document.querySelector(".glance-grid"));
