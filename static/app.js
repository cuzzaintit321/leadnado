"use strict";

const $ = (id) => document.getElementById(id);

async function api(path, opts) {
  const response = await fetch(path, opts);
  if (!response.ok) {
    const raw = await response.text();
    let message = raw || `Request failed (${response.status})`;
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.detail === "string") {
        message = parsed.detail;
      }
    } catch {
      // Keep plain text error message
    }
    throw new Error(message);
  }
  return response.json();
}

function renderTable(id, captionText, headers, rows) {
  const tableEl = $(id);
  tableEl.replaceChildren();

  if (!headers.length && !rows.length) {
    return;
  }

  const caption = document.createElement("caption");
  caption.className = "sr-only";
  caption.textContent = captionText;
  tableEl.append(caption);

  const thead = document.createElement("thead");
  const headerRow = document.createElement("tr");
  for (const heading of headers) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = heading;
    headerRow.append(th);
  }
  thead.append(headerRow);
  tableEl.append(thead);

  const tbody = document.createElement("tbody");
  for (const row of rows) {
    const tr = document.createElement("tr");
    for (const value of row) {
      const td = document.createElement("td");
      td.textContent = value;
      tr.append(td);
    }
    tbody.append(tr);
  }
  tableEl.append(tbody);
}

async function loadSites() {
  const sites = await api("/api/sites");
  const select = $("sites");
  const previous = select.value;
  select.replaceChildren(...sites.map((site) => new Option(site.domain, site.id)));
  if (sites.some((site) => site.id === previous)) {
    select.value = previous;
  }
  await loadStats();
}

async function loadStats() {
  const siteId = $("sites").value;
  if (!siteId) {
    $("totals").textContent = "No website selected";
    $("snippet").textContent = "";
    renderTable("leads", "Engaged visitors", [], []);
    renderTable("recent", "Recent page views", [], []);
    return;
  }

  $("snippet").textContent =
    `<script src="${location.origin}/static/pixel.js" data-site="${siteId}"><` +
    `/script>\n// After consent: window.leadnadoTrack();`;

  const data = await api(`/api/stats/${encodeURIComponent(siteId)}`);
  $("totals").textContent = `${data.totals.views} page views · ${data.totals.visitors} browsers`;

  renderTable(
    "leads",
    "Engaged visitors",
    ["Browser", "Views", "Score"],
    data.leads.map((item) => [item.visitor, item.views, item.score])
  );
  renderTable(
    "recent",
    "Recent page views",
    ["Page", "Time", "Browser"],
    data.recent.map((item) => [item.path, new Date(item.created).toLocaleString(), item.visitor])
  );
}

function withErrorHandling(fn) {
  return async (event) => {
    event?.preventDefault();
    try {
      $("error").textContent = "";
      await fn();
    } catch (err) {
      $("error").textContent = err instanceof Error ? err.message : String(err);
    }
  };
}

async function loadContacts() {
  const contacts = await api("/api/contacts");
  renderTable(
    "contacts",
    "Permission-based contacts",
    ["Name", "Email", "Permission", "Action"],
    contacts.map((contact) => [contact.name, contact.email, contact.permission_note, ""])
  );
  const tbody = $("contacts").tBodies[0];
  if (!tbody) {
    return;
  }
  contacts.forEach((contact, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "danger";
    button.textContent = "Delete";
    button.onclick = withErrorHandling(async () => {
      if (confirm("Delete contact?")) {
        await api(`/api/contacts/${encodeURIComponent(contact.id)}`, { method: "DELETE" });
        await loadContacts();
      }
    });
    tbody.rows[index].cells[3].append(button);
  });
}

async function loadDrafts() {
  const drafts = await api("/api/campaigns");
  renderTable(
    "drafts",
    "Saved campaign drafts",
    ["Subject", "Message", "Action"],
    drafts.map((draft) => [draft.subject, draft.body, ""])
  );
  const tbody = $("drafts").tBodies[0];
  if (!tbody) {
    return;
  }
  drafts.forEach((draft, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "danger";
    button.textContent = "Delete";
    button.onclick = withErrorHandling(async () => {
      await api(`/api/campaigns/${encodeURIComponent(draft.id)}`, { method: "DELETE" });
      await loadDrafts();
    });
    tbody.rows[index].cells[2].append(button);
  });
}

$("add").onsubmit = withErrorHandling(async () => {
  await api("/api/sites", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ domain: $("domain").value }),
  });
  $("domain").value = "";
  await loadSites();
});

$("sites").onchange = withErrorHandling(loadStats);
$("refresh").onclick = withErrorHandling(loadStats);
$("remove").onclick = withErrorHandling(async () => {
  const siteId = $("sites").value;
  if (siteId && confirm("Delete this website and all its data?")) {
    await api(`/api/sites/${encodeURIComponent(siteId)}`, { method: "DELETE" });
    await loadSites();
  }
});

$("contactForm").onsubmit = withErrorHandling(async () => {
  await api("/api/contacts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: $("contactName").value,
      email: $("contactEmail").value,
      permission_note: $("permission").value,
    }),
  });
  $("contactForm").reset();
  await loadContacts();
});

$("draftForm").onsubmit = withErrorHandling(async () => {
  await api("/api/campaigns", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      subject: $("subject").value,
      body: $("body").value,
    }),
  });
  $("draftForm").reset();
  await loadDrafts();
});

$("aiForm").onsubmit = withErrorHandling(async () => {
  const result = await api("/api/ai/draft", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ brief: $("brief").value }),
  });
  $("body").value = result.draft;
  $("aiStatus").textContent = "Review and edit before saving.";
});

withErrorHandling(async () => {
  await loadSites();
  await loadContacts();
  await loadDrafts();
  const status = await api("/api/integrations");
  $("aiStatus").textContent = status.ai_configured
    ? "AI configured; administrator access only."
    : "AI not configured.";
  $("aiForm").hidden = !status.ai_configured;
})();
