/* Baladiya-Trust Portal client.
 *
 * Security notes (F4):
 *  - All server-provided strings are inserted with textContent / DOM nodes,
 *    never via raw HTML parsing, to prevent stored XSS.
 *  - The access token is kept in localStorage for this demo portal only; it is
 *    readable by any script on the origin, which is why a strict script-src
 *    'self' CSP is enforced. Production deployments should prefer HttpOnly
 *    cookies with SameSite=Strict.
 */
"use strict";

const TOKEN_KEY = "baladiya_portal_access";

function byId(id) {
  return document.getElementById(id);
}

function showStatus(text) {
  const box = byId("status-msg");
  box.textContent = String(text);
  box.classList.remove("hidden");
}

function clearStatus() {
  byId("status-msg").classList.add("hidden");
}

function el(tag, options = {}) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.text !== undefined) node.textContent = String(options.text);
  return node;
}

function makeRow(cells) {
  const tr = document.createElement("tr");
  for (const cell of cells) {
    if (cell instanceof Node) {
      const td = document.createElement("td");
      td.appendChild(cell);
      tr.appendChild(td);
    } else {
      tr.appendChild(el("td", { text: cell }));
    }
  }
  return tr;
}

function makeEmptyRow(colspan, message) {
  const tr = document.createElement("tr");
  const td = el("td", { className: "muted", text: message });
  td.colSpan = colspan;
  tr.appendChild(td);
  return tr;
}

function replaceRows(tbody, rows) {
  tbody.replaceChildren(...rows);
}

async function apiFetch(url, options = {}) {
  const token = localStorage.getItem(TOKEN_KEY);
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) headers["Authorization"] = "Bearer " + token;
  const resp = await fetch(url, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || JSON.stringify(data));
  }
  return data;
}

async function loadCitizenData() {
  const proposals = await apiFetch("/api/v1/proposals/");
  const tbody = byId("citizen-proposals-body");
  if (!Array.isArray(proposals) || proposals.length === 0) {
    replaceRows(tbody, [makeEmptyRow(4, "No proposals yet.")]);
    return;
  }
  replaceRows(tbody, proposals.map((p) => makeRow([
    `#${p.id}`,
    p.title,
    p.location_description || "-",
    p.status,
  ])));
}

async function submitProposal(event) {
  event.preventDefault();
  try {
    const created = await apiFetch("/api/v1/proposals/", {
      method: "POST",
      body: JSON.stringify({
        title: byId("prop-title").value.trim(),
        location_description: byId("prop-location").value.trim(),
        description: byId("prop-desc").value.trim(),
      }),
    });
    event.target.reset();
    showStatus(`Proposal #${created.id} submitted (${created.status}).`);
    await loadCitizenData();
  } catch (err) {
    showStatus("Error: " + err.message);
  }
}

async function submitDarja(event) {
  event.preventDefault();
  const btn = byId("darja-submit-btn");
  const out = byId("darja-result");
  btn.disabled = true;
  btn.textContent = "Processing...";
  out.textContent = "Running Baladiya-Trust Darja agent...";
  out.classList.remove("hidden");
  try {
    const res = await apiFetch("/api/v1/darja-intent/", {
      method: "POST",
      body: JSON.stringify({ darja_text: byId("darja-text").value.trim() }),
    });
    const intent = res.parsed_intent || {};
    const receipt = res.commitment_receipt || {};
    const answer = res.llm_reasoning || res.final_explanation || "";
    const meta = [
      `Topic: ${intent.normalized_title || "-"}`,
      `Urgency: ${intent.urgency || "-"}`,
      `Thread: ${res.thread_id}`,
      `Status: ${res.execution_status || "-"}`,
    ];
    if (res.execution_status !== "ANSWERED") {
      const tx = receipt.tx_hash ? receipt.tx_hash.slice(0, 18) + "..." : "Not anchored";
      meta.push(`Commitment Tx (salted hash, not ZK): ${tx}`);
    }
    out.replaceChildren();
    out.appendChild(el("div", { text: answer }));
    out.appendChild(el("div", {
      className: "muted status-inline",
      text: meta.join(" · "),
    }));
    showStatus(`Darja request processed (${res.thread_id}).`);
  } catch (err) {
    out.textContent = "Error: " + err.message;
    showStatus("Error: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Send Darja Request";
  }
}

function updateVoteCost() {
  const amount = parseInt(byId("vote-amount").value, 10);
  byId("vote-cost").textContent = String((Number.isFinite(amount) ? amount * amount : 0));
}

async function submitVote(event) {
  event.preventDefault();
  try {
    const pid = byId("vote-proposal-id").value;
    const votes = parseInt(byId("vote-amount").value, 10);
    const res = await apiFetch(`/api/v1/proposals/${encodeURIComponent(pid)}/vote/`, {
      method: "POST",
      body: JSON.stringify({ votes }),
    });
    showStatus(`Vote saved on proposal #${pid}: ${res.votes ?? votes} votes.`);
  } catch (err) {
    showStatus("Vote error: " + err.message);
  }
}

async function submitInspection(event) {
  event.preventDefault();
  try {
    const created = await apiFetch("/api/v1/inspections/", {
      method: "POST",
      body: JSON.stringify({
        milestone: parseInt(byId("insp-milestone").value, 10),
        observed_progress: byId("insp-progress").value,
        latitude: byId("insp-lat").value,
        longitude: byId("insp-lon").value,
        description: byId("insp-desc").value.trim(),
      }),
    });
    showStatus(`Field inspection #${created.id} submitted (${created.observed_progress}%).`);
  } catch (err) {
    showStatus("Inspection error: " + err.message);
  }
}

async function checkSimilar(proposalId) {
  try {
    const res = await apiFetch(`/api/v1/proposals/${encodeURIComponent(proposalId)}/similar/`);
    const matches = res.matches || [];
    byId("similar-output").textContent = matches.length
      ? `Similar to #${proposalId}: ` + matches.map((m) => `#${m.proposal_id} (${m.similarity_score})`).join(", ")
      : `No similar duplicates found for proposal #${proposalId}.`;
  } catch (err) {
    showStatus("Similarity check error: " + err.message);
  }
}

async function loadAuditorData() {
  const [proposals, inspections, anomalies] = await Promise.all([
    apiFetch("/api/v1/proposals/"),
    apiFetch("/api/v1/inspections/"),
    apiFetch("/api/v1/anomalies/"),
  ]);

  const propBody = byId("auditor-proposals-body");
  if (!Array.isArray(proposals) || proposals.length === 0) {
    replaceRows(propBody, [makeEmptyRow(5, "No proposals found.")]);
  } else {
    replaceRows(propBody, proposals.map((p) => {
      const button = el("button", { className: "secondary", text: "Similar?" });
      button.type = "button";
      button.addEventListener("click", () => checkSimilar(p.id));
      return makeRow([`#${p.id}`, p.title, p.author_username || "-", p.status, button]);
    }));
  }

  const inspBody = byId("auditor-inspections-body");
  if (!Array.isArray(inspections) || inspections.length === 0) {
    replaceRows(inspBody, [makeEmptyRow(4, "No inspections submitted yet.")]);
  } else {
    replaceRows(inspBody, inspections.map((i) => makeRow([
      `#${i.id}`,
      `#${i.milestone}`,
      `${i.observed_progress}%`,
      i.description,
    ])));
  }

  const rows = (anomalies && anomalies.results) || [];
  const anomalyBody = byId("auditor-anomalies-body");
  if (rows.length === 0) {
    replaceRows(anomalyBody, [makeEmptyRow(5, "No anomalies logged yet.")]);
  } else {
    replaceRows(anomalyBody, rows.map((a) => makeRow([
      a.anomaly_type,
      a.severity,
      `${Number(a.disbursement_lag_pct).toFixed(2)}%`,
      Number(a.geo_distance_km).toFixed(2),
      (a.detected_at || "").slice(0, 19),
    ])));
  }
}

async function reviewInspection(event) {
  event.preventDefault();
  try {
    const id = byId("rev-insp-id").value;
    const res = await apiFetch(`/api/v1/inspections/${encodeURIComponent(id)}/review/`, {
      method: "POST",
      body: JSON.stringify({
        decision: byId("rev-decision").value,
        comment: byId("rev-comment").value.trim(),
      }),
    });
    showStatus(`Inspection #${id} reviewed: ${res.decision}.`);
  } catch (err) {
    showStatus("Review error: " + err.message);
  }
}

async function validateMilestone(event) {
  event.preventDefault();
  try {
    const mid = byId("val-milestone-id").value;
    const res = await apiFetch(`/api/v1/milestones/${encodeURIComponent(mid)}/validate/`, {
      method: "POST",
      body: JSON.stringify({
        inspection_id: parseInt(byId("val-insp-id").value, 10),
        comment: byId("val-comment").value.trim(),
      }),
    });
    showStatus(`Milestone #${mid} status: ${res.milestone_status}.`);
  } catch (err) {
    showStatus("Validation error: " + err.message);
  }
}

async function handleLogin(event) {
  event.preventDefault();
  clearStatus();
  try {
    const username = byId("username").value.trim();
    const password = byId("password").value;
    const tokens = await apiFetch("/api/auth/login/", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    localStorage.setItem(TOKEN_KEY, tokens.access);
    await loadSession();
  } catch (err) {
    showStatus("Login failed: " + err.message);
  }
}

function logout() {
  localStorage.removeItem(TOKEN_KEY);
  clearStatus();
  byId("login-section").classList.remove("hidden");
  byId("user-bar").classList.add("hidden");
  byId("citizen-section").classList.add("hidden");
  byId("auditor-section").classList.add("hidden");
}

async function loadSession() {
  const token = localStorage.getItem(TOKEN_KEY);
  if (!token) return;
  try {
    const me = await apiFetch("/api/auth/me/");
    if (me.role !== "COOP_MEMBER" && me.role !== "REGIONAL_AUDITOR") {
      localStorage.removeItem(TOKEN_KEY);
      showStatus("This portal is reserved for Citizens (COOP_MEMBER) and Auditors (REGIONAL_AUDITOR).");
      return;
    }
    byId("login-section").classList.add("hidden");
    byId("user-bar").classList.remove("hidden");
    byId("user-badge").textContent = `${me.username} (${me.role} — ${me.governorate || "Tunisia"})`;

    if (me.role === "COOP_MEMBER") {
      byId("citizen-section").classList.remove("hidden");
      byId("auditor-section").classList.add("hidden");
      await loadCitizenData();
    } else {
      byId("auditor-section").classList.remove("hidden");
      byId("citizen-section").classList.add("hidden");
      await loadAuditorData();
    }
  } catch (err) {
    logout();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  byId("logout-btn").addEventListener("click", logout);
  byId("login-form").addEventListener("submit", handleLogin);
  byId("proposal-form").addEventListener("submit", submitProposal);
  byId("darja-form").addEventListener("submit", submitDarja);
  byId("vote-form").addEventListener("submit", submitVote);
  byId("vote-amount").addEventListener("input", updateVoteCost);
  byId("inspection-form").addEventListener("submit", submitInspection);
  byId("review-form").addEventListener("submit", reviewInspection);
  byId("validate-form").addEventListener("submit", validateMilestone);
  updateVoteCost();
  loadSession();
});
