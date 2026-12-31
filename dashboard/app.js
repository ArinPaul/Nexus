const browserDemo = window.nexusBrowser;
let browserData;
const $ = (s) => document.querySelector(s);
const esc = (v) =>
  String(v).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const paths = {
  Overview: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  Search: "M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5",
  Documents: "M5 3h9l5 5v13H5zM14 3v6h5M9 13h6M9 17h4",
  Cluster: "M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4",
  Benchmarks: "M4 20V10m5 10V4m6 16v-7m5 7V7",
  play: "M6 4v16l14-8Z",
  moon: "M20 15A9 9 0 0 1 9 3a9 9 0 1 0 11 12Z",
  pulse: "M2 12h5l3-9 4 18 3-9h5",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
  check: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM8 12l3 3 5-6",
  db: "M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0ZM4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
};
const icon = (id, size = 17) =>
  `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[id]}"/></svg>`;
const pages = ["Overview", "Search", "Documents", "Cluster", "Benchmarks"];
const colors = ["var(--accent)", "var(--blue)", "var(--mint)", "var(--orange)"];
let catalog,
  trace,
  traceStep = 0,
  docPage = 0;
let state,
  page,
  timer,
  prefixTimer,
  benchmarks,
  filter = "All methods",
  busy = false;
function toast(msg) {
  clearTimeout(timer);
  $("#toast").textContent = msg;
  $("#toast").hidden = false;
  timer = setTimeout(() => ($("#toast").hidden = true), 4000);
}
async function api(op, body = {}) {
  if (browserDemo) return browserDemo.api(op, body);
  const r = await fetch("/api/" + op, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw Error((await r.json()).error);
  return op === "snapshot" ? r.blob() : r.json();
}
function heading(title, desc, action = "") {
  return `<div class="title"><div><h1>${title}</h1><p>${desc}</p></div>${action}</div>`;
}
const button = (op, text, cls = "compact", data = "") =>
  `<button type="button" data-op="${op}" class="${cls}" data-value="${esc(data)}">${text}</button>`;
const stat = (i, id, label, value, note) =>
  `<div class="card stat"><div class="row"><div class="symbol" style="--tone:${colors[i]}">${icon(id, 20)}</div>${label}</div><div class="value">${value}</div><small>${note}</small></div>`;
const table = (cols, rows) =>
  `<div class="table"><table><thead><tr>${cols.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const pill = (ok, label) =>
  `<span class="pill ${ok ? "" : "off"}"><i class="dot"></i>${esc(label)}</span>`;
const groups = () => [...new Set(state.replicas.map((r) => r.group))];
const healthy = (r) => r.online && r.current;
const percentile = (rows, p) =>
  rows.length
    ? [...rows]
        .sort((a, b) => a.ms - b.ms)
        [Math.ceil(p * rows.length) - 1].ms.toFixed(2)
    : "—";
const workload = () =>
  button("workload", icon("play") + "Run workload", "primary");
function chart() {
  const svg = $(".plot");
  if (!svg) return;
  const rows = state.calls
    .filter((c) => filter === "All methods" || c.method === filter)
    .slice(-48);
  if (!rows.length) {
    svg.replaceChildren();
    $("#chartNote").textContent = "No matching calls in the last 500 requests";
    return;
  }
  const w = svg.clientWidth - 48,
    h = 175,
    max = Math.max(0.1, ...rows.map((c) => c.ms)) * 1.08;
  const x = (i) => 36 + (w * i) / Math.max(1, rows.length - 1),
    y = (v) => h + 9 - (h * v) / max;
  const pts = rows.map((r, i) => `${x(i)},${y(r.ms)}`).join(" ");
  let lines = "";
  for (let i = 0; i < 5; i++) {
    const n = (max * i) / 4;
    lines += `<path d="M36 ${y(n)}h${w}" stroke="var(--line)" stroke-dasharray="4 4"/><text x="27" text-anchor="end" y="${y(n) + 4}">${+n.toFixed(2)}</text>`;
  }
  svg.innerHTML = `<defs><linearGradient id="fade" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#8563ff" stop-opacity=".31"/><stop offset="1" stop-color="#8563ff" stop-opacity=".01"/></linearGradient></defs>${lines}
    <polygon fill="url(#fade)" points="36,184 ${pts} ${x(rows.length - 1)},184"/>
    <polyline points="${pts}" fill="none" stroke="var(--accent)" stroke-linejoin="round" stroke-width="2.6"/>
    ${rows.map((r, i) => `<circle cx="${x(i)}" cy="${y(r.ms)}" r="${i === rows.length - 1 ? 4 : 5}" fill="var(--accent)" opacity="${i === rows.length - 1 ? 1 : 0}"><title>#${r.n} · ${r.method} · ${r.ms} ms</title></circle>`).join("")}
    ${Array.from({ length: Math.min(rows.length, 5) }, (_, i) =>
      rows.length <= 5 ? i : Math.round((i * (rows.length - 1)) / 4),
    )
      .map(
        (i) =>
          `<text text-anchor="middle" x="${x(i)}" y="207">#${rows[i].n}</text>`,
      )
      .join("")}`;
  $("#chartNote").textContent =
    `Last ${rows.length} calls · milliseconds by request ID`;
}
function ring() {
  let offset = 0;
  const parts = groups().map((name, i) => {
    const n = state.docs.filter((d) => d.group === name).length;
    const width = (100 * n) / state.docs.length;
    const color = ["var(--accent)", "var(--cyan)", "var(--orange)"][i];
    const arc = `<circle cx="80" cy="80" r="68" stroke="${color}" stroke-width="18" fill="none" pathLength="100" stroke-dasharray="${Math.max(0.15, width - 1)} 100" stroke-dashoffset="${-offset}"/>`;
    offset += width;
    return {
      arc: width ? arc : "",
      label: `<span class="inline"><i class="dot" style="color:${color}"></i>${name} <b>${n}</b></span>`,
    };
  });
  return `<div class="ring"><svg viewBox="0 0 160 160">${parts.map((p) => p.arc).join("")}</svg><div><b>${state.docs.length}</b><small>Documents</small></div></div><div class="legend">${parts.map((p) => p.label).join("")}</div>`;
}
function overview() {
  const s = state,
    rows = s.calls.slice(-48);
  return (
    heading(
      browserDemo ? "Search overview" : "Cluster overview",
      browserDemo
        ? "BM25 + MiniLM vectors · Live browser timings and recorded cluster health"
        : s.public
          ? "Distributed search · MiniLM + BM25 · Shared demo on one CPU host"
          : "Live performance and shard health for your local search cluster.",
      workload(),
    ) +
    `<div class="stats">
 ${stat(0, "Documents", "Indexed documents", s.docs.length, groups().length + " shards · 2 copies each")}
 ${stat(1, "pulse", "Total requests", s.total.toLocaleString(), browserDemo ? "This browser session" : "Since cluster startup")}
 ${stat(2, "clock", "P95 latency", percentile(rows, 0.95) + " <span>ms</span>", "Last 48 requests")}
 ${stat(3, "check", "Success rate", ((1 - s.errors / s.total) * 100).toFixed(1) + "<span>%</span>", s.errors + " failed requests")}
 </div>
 <section class="grid graphs"><div class="card"><div class="row"><div><h2>Request latency</h2><small id="chartNote"></small></div>
 <select id="filter" aria-label="Method">${["All methods", "Find", "Suggest", ...(browserDemo ? [] : ["Upsert"])].map((f) => `<option ${filter === f ? "selected" : ""}>${f}</option>`).join("")}</select></div>
 <svg class="plot" role="img" aria-label="Request latency in milliseconds"></svg></div>
 <div class="card"><div class="row"><h2>Shard distribution</h2><a class="small" href="#cluster">View cluster ↗</a></div><small>Unique documents by owner</small>${ring()}</div></section>
 <section class="grid"><div class="card"><div class="row"><h2>Recent requests</h2><a href="#search">Try search →</a></div>
 ${table(
   ["Time", "Method", "Query / ID", "Status", "Latency"],
   s.calls
     .slice(-6)
     .reverse()
     .map(
       (r) =>
         `<tr><td>${r.time}</td><td><span class="tag ${r.method}">${r.method}</span></td><td class="clip">${esc(r.query)}</td><td>${pill(r.status === "OK", r.status)}</td><td>${r.ms.toFixed(2)} ms</td></tr>`,
     ),
 )}</div>
 <div class="card"><div class="row"><h2>Replica health ${browserDemo ? '<span class="tag">Recorded</span>' : ""}</h2><span class="small">${s.replicas.filter(healthy).length} / ${s.replicas.length} online</span></div>
 ${s.replicas.map((r) => `<div class="row line"><div class="inline">${icon("db")} ${r.group}-0${r.slot}</div>${pill(healthy(r), !r.online ? "Stopped" : r.current ? "Healthy" : "Syncing")}</div>`).join("")}
 </div></section>`
  );
}
function search() {
  return (
    heading(
      "Search playground",
      "Compare exact term matches with semantic retrieval. Type a prefix for trie suggestions.",
    ) +
    `<div class="grid playground"><div><form id="search" class="card"><h2>Search the index</h2>
 <label for="q">Query ${state.public ? "· Use sample text only" : ""}</label><div class="row"><input id="q" maxlength="${state.public ? 256 : 512}" value="automobile" autocomplete="off" required><button class="primary">${icon("Search")}Search</button></div>
 <div class="inline" id="suggestions"></div>
 <div class="inline space">Try ${(state.public ? ["automobile", "parse a URL", "compress a file", "read CSV"] : ["automobile", "search", "python", "flat tire"]).map((t) => button("term", t, "compact", t)).join("")}</div></form>
 <div id="results" class="card space" aria-live="polite">Searching…</div></div>
 <div class="card" style="align-self:start"><h2>Ranking controls</h2><p>${state.model} · ${state.docs.length} documents</p>
 <label for="weight">Semantic weight · <output id="weightLabel">0.60</output></label><input id="weight" type="range" min="0" max="1" step=".05" value=".6">
 <div class="row"><small>BM25 only</small><small>Semantic only</small></div>
 <label for="k">Maximum results</label><input id="k" type="number" min="1" max="${state.public ? 20 : 100}" value="5" required form="search">
 <div class="line"><h3>How scoring works</h3><p>Weight 0 uses raw BM25. Hybrid queries blend bounded BM25 with positive cosine similarity. Weight 1 uses only cosine.</p>${browserDemo ? "<p>This browser uses precomputed MiniLM vectors for the sample queries. Other queries average available term vectors. Unknown terms contribute only to BM25.</p>" : ""}</div>
 <p>Change the controls and press Search to rerank.</p></div></div>`
  );
}
let sequence = 0;
async function find() {
  const id = ++sequence;
  const text = $("#q").value.trim(),
    weight = +$("#weight").value,
    k = +$("#k").value;
  const data = await api("search", { text, weight, k });
  if (id !== sequence || !$("#results")) return;
  $("#results").innerHTML =
    `<div class="row"><h2>${data.hits.length} results</h2><small>${data.ms.toFixed(2)} ms · weight ${weight}</small></div><p>“${esc(text)}”</p>` +
    (data.hits
      .map((h, i) => {
        const d = state.docs.find((d) => d.id === h.id);
        return `<div class="line result"><div class="row"><h3>${i + 1}. ${esc(h.id)}</h3><span class="tag">Score ${h.score.toFixed(4)}</span></div><p>${esc(d?.text || "")}</p><small>${d?.group || ""} · BM25 ${h.bm25.toFixed(4)} · Cosine ${weight ? h.cosine.toFixed(4) : "skipped"}</small></div>`;
      })
      .join("") ||
      '<p class="line">No matching documents. Try a broader query or increase semantic weight.</p>');
}
function publicDocuments() {
  const start = docPage * 12;
  const list = state.docs.slice(start, start + 12);
  return (
    heading(
      "Document collection",
      "Sample documents and Python standard library excerpts. Explore a shard or try indexing your own text.",
    ) +
    `<div class="grid collection"><div class="card"><div class="row"><h2>Documents ${start + 1}–${start + list.length} of ${state.docs.length}</h2><div class="inline">${docPage ? button("prev", "Previous") : ""}${start + 12 < state.docs.length ? button("next", "Next") : ""}</div></div>
 ${list.map((d) => `<div class="line result"><h3>${esc(d.id)} <span class="tag">${d.group}</span></h3><p>${esc(d.text)}</p></div>`).join("")}</div>
 <form class="card" id="preview" style="align-self:start"><h2>Index a sample</h2><p>${browserDemo ? "Score a sample in this tab using term vectors and BM25. Your text stays in the browser." : "Test one document in a private, single-request index. The shared collection stays unchanged. Use sample text only."}</p>
 <label for="sample">Document</label><textarea id="sample" rows="4" maxlength="1500" required>Repair a bicycle puncture by replacing the inner tube.</textarea>
 <label for="probe">Query</label><input id="probe" required maxlength="128" value="flat tire">
 <button class="primary space">Index and score</button><p id="preview-score" role="status"></p>
 <div class="line"><small>Semantic weight 0.6 · Single-document BM25 statistics</small></div></form></div>`
  );
}
function documents() {
  if (state.public) return publicDocuments();

  return (
    heading(
      "Documents",
      "Inspect shard ownership and update the searchable collection.",
    ) +
    `<div class="grid collection"><div class="card"><div class="row"><h2>Index contents</h2><span class="tag">${state.docs.length} documents</span></div>
 ${state.docs.map((d, i) => `<div class="line result"><div class="row"><h3>${esc(d.id)} <span class="tag">${d.group}</span></h3>${button("edit", "Edit", "bare", i)}</div><p>${esc(d.text)}</p></div>`).join("")}</div>
 <form id="put" class="card" style="align-self:start"><h2>Index a document</h2><p>Reusing an ID replaces its existing text. Changes last until this server stops.</p><label for="key">Document ID</label><input id="key" maxlength="128" required placeholder="guide-01"><label for="body">Text</label><textarea id="body" rows="6" required maxlength="65536" placeholder="Enter searchable content"></textarea><button class="primary space">Save document</button></form></div>`
  );
}
function exercise() {
  const step = trace[traceStep];
  return `<h2>Failover exercise</h2><p>Recorded during this build on a separate 18-document cluster. Follow the same query through four real gRPC searches.</p>
 <div class="line"><span class="tag">Step ${traceStep + 1} / ${trace.length}</span><h3 class="space">${esc(step.label)}</h3><p>${step.running} replicas running · ${step.generation}</p>
 <p>Secondary reads: ${step.counters.failovers} · Cutovers: ${step.counters.cutovers}</p>
 <p>Query “search” returned ${step.ids.map(esc).join(", ")}</p></div>
 ${button("step", traceStep + 1 === trace.length ? "Replay exercise" : "Next step →", "primary")}`;
}
function cluster() {
  const s = state;
  const action = (title, desc, op, label) =>
    `<div class="line"><h3>${title}</h3><p>${desc}</p><div class="space">${button(op, label)}</div></div>`;
  return (
    heading(
      browserDemo
        ? "Cluster snapshot"
        : s.public
          ? "Cluster health"
          : "Cluster controls",
      (browserDemo
        ? "Recorded on a single-host Nexus cluster · mTLS · generation "
        : s.public
          ? "Live replicas · mTLS over loopback · generation "
          : "Disposable sandbox · mTLS on all gRPC connections · generation ") +
        s.generation,
      workload(),
    ) +
    `<div class="stats">${stat(0, "db", "Journal position", s.epoch, "Committed events")}
 ${stat(1, "Cluster", "Failovers", s.counters.failovers, "Secondary read attempts")}
 ${stat(2, "pulse", "Search retries", s.counters.retries, "Concurrent changes")}
 ${stat(3, "check", "Cutovers", s.counters.cutovers, "Completed migrations")}</div>
 <div class="grid"><div class="card"><h2>Replica groups</h2><p>${browserDemo ? "Recorded after indexing the catalog in Docker. Running a browser workload does not change this snapshot." : s.public ? "Current positions and lag on the shared search cluster. The exercise uses an isolated recording." : "Stop the first replica and run a workload. Secondary reads increment failovers. Restart to replay missed writes."}</p>
 ${groups()
   .map((g) => {
     const nodes = s.replicas.filter((r) => r.group === g);
     return `<div class="line"><div class="row"><h3>${g} · ${s.docs.filter((d) => d.group === g).length} documents</h3>${s.public ? "" : button("toggle", (nodes[0].online ? "Stop " : "Restart ") + g + "-01", "compact", g)}</div>
 ${nodes.map((r) => `<div class="row space"><span>${g}-0${r.slot}</span><small>${r.online && r.position >= 0 ? "Position " + r.position + " · Lag " + (s.epoch - r.position) : "No heartbeat"}</small>${pill(healthy(r), !r.online ? "Stopped" : r.current ? "Healthy" : "Syncing")}</div>`).join("")}</div>`;
   })
   .join("")}</div>
 <div class="card">${
   s.public
     ? exercise()
     : `<h2>Operations</h2>
 ${action("Online migration", "Replay the journal onto a fresh generation with " + (groups().length === 2 ? 3 : 2) + " groups. This replaces the sandbox replicas.", "migrate", "Migrate shards")}
 ${action("Access control", "Try writing as a reader. An expected denial counts as one failed request.", "permission", "Test reader permissions")}
 ${action("Journal snapshot", "Download a verified SQLite backup containing all demo document versions.", "snapshot", "Download snapshot")}`
 }</div></div>`
  );
}
function bench() {
  const b = benchmarks["snapshot-load"];
  const baseline = benchmarks["replicated-load"];
  const q = benchmarks.quality;
  return (
    heading(
      "Benchmarks",
      "Live session timings and recorded Python benchmarks.",
      workload(),
    ) +
    `<div class="card"><div class="row"><h2>${browserDemo ? "Browser workload" : "Latest session workload"}</h2>${pill(true, "Live session")}</div>
 <div class="value">${state.rate.toFixed(1)} <span>${browserDemo ? "operations/s" : "RPC/s"}</span></div>
 <p>48 sequential calls · 38 Find and 10 Suggest · ${state.model} · ${browserDemo ? "in this tab" : "mTLS"}. Runs once on startup and when you select Run workload.</p></div>
 <div class="grid equal space"><div class="card"><h2>Snapshot reads <span class="tag">Recorded</span></h2>
 <p>${b.documents.toLocaleString()} documents · ${b.requests.toLocaleString()} requests · ${b.clients} clients</p>
 <div class="value">${b.successful_per_s} <span>operations/s</span></div><p>Plaintext local RPCs · lexical queries · latency in ms</p>
 ${table(
   ["Method", "Count", "P50", "P95", "P99"],
   ["find", "suggest", "upsert"].map(
     (m) =>
       `<tr><td>${m}</td><td>${b[m].count}</td><td>${b[m].p50_ms}</td><td>${b[m].p95_ms}</td><td>${b[m].p99_ms}</td></tr>`,
   ),
 )}
 <p>During replication, searches use the last position available in every shard group. Each replica keeps two index buffers.</p>
 <p>Original run · ${baseline.successful_per_s} operations/s · ${baseline.upsert.p99_ms} ms upsert p99. Initial ingestion measured ${baseline.ingest_per_s} docs/s originally and ${b.ingest_per_s} docs/s with snapshots. The original hardware is unknown.</p></div>
 <div class="card"><h2>Search quality <span class="tag">Recorded</span></h2>
 <p>${q.queries} labeled queries · ${q.documents} example documents · exact Python ranking. This small evaluation is separate from the browser catalog.</p>
 ${table(
   ["Mode", "Weight", "Recall@" + q.k, "nDCG@" + q.k],
   [["bm25", "BM25"], ["semantic", "MiniLM"], ["hybrid", "Hybrid"]].map(
     ([key, name]) =>
       `<tr><td>${name}</td><td>${q.weights[key]}</td><td>${q.averages[key].recall.toFixed(4)}</td><td>${q.averages[key].ndcg.toFixed(4)}</td></tr>`,
   ),
 )}
 <p>Recall measures how many relevant results appeared. nDCG rewards placing them earlier. For “flat tire on my bike”, MiniLM ranked the bicycle guide first and hybrid placed it second.</p>
 </div></div>
 <div class="card space"><h2>HNSW recall <span class="tag">Recorded</span></h2><p>10,000 synthetic vectors · 384 dimensions · 100 queries. Increasing search effort improves recall at higher lookup cost.</p>
 ${table(
   ["efSearch", "Recall@10", "P95 lookup"],
   ["ann-ef96", "ann"].map(
     (n, i) =>
       `<tr><td>${i ? 384 : 96}</td><td>${(100 * benchmarks[n].mean_recall_at_10).toFixed(1)}%</td><td>${benchmarks[n].p95_lookup_ms} ms</td></tr>`,
   ),
 )}</div>`
  );
}
function render() {
  $("nav").innerHTML = pages
    .map(
      (n) =>
        `<a href="#${n.toLowerCase()}" class="${page === n ? "active" : ""}">${icon(n)}${n}</a>`,
    )
    .join("");
  $("#main").innerHTML = {
    Overview: overview,
    Search: search,
    Documents: documents,
    Cluster: cluster,
    Benchmarks: bench,
  }[page]();
  if (page === "Overview") chart();
  if (page === "Search") find().catch((e) => toast(e.message));
}
async function refresh(force = false) {
  const data = await api("state");
  if (data.public) {
    if (!catalog) {
      const responses = browserDemo
        ? [browserData.catalog, browserData.trace]
        : await Promise.all(
            ["/catalog", "/trace"].map((path) =>
              fetch(path).then((r) => r.json()),
            ),
          );
      [catalog, trace] = responses;
      $("footer a").href = "https://github.com/ArinPaul/Nexus";
      $("footer a").textContent = "Source on GitHub ↗";
      $("footer").insertAdjacentHTML(
        "beforeend",
        `<a href="${browserDemo ? "./python-license.txt" : "/python-license"}" target="_blank" rel="noopener">Python license ↗</a>`,
      );
    }
    data.docs = catalog;
  }
  const changed =
    !state ||
    state.total !== data.total ||
    JSON.stringify(state.replicas) !== JSON.stringify(data.replicas);
  state = data;
  $("#live").textContent = browserDemo
    ? "Browser demo"
    : state.ready
      ? "Live"
      : "Syncing";
  $("#live").className = state.ready ? "" : "off";
  $("#env").textContent = browserDemo
    ? "In-browser search · Recorded gRPC cluster · No server-side queries"
    : `${state.public ? "Public demo" : "Local demo"} · ${state.model} · mTLS · ${state.public ? "Query history hidden" : "Temporary data"}`;
  if (
    force ||
    (changed &&
      ["Overview", "Cluster", "Benchmarks"].includes(page) &&
      !$("#filter:focus"))
  )
    render();
}
async function go() {
  page =
    pages.find((n) => n.toLowerCase() === location.hash.slice(1)) || "Overview";
  await refresh(true);
  window.scrollTo(0, 0);
}
document.addEventListener("input", (e) => {
  if (e.target.id === "weight")
    $("#weightLabel").value = Number(e.target.value).toFixed(2);
  if (e.target.id === "q") {
    clearTimeout(prefixTimer);
    const text = e.target.value.trim();
    $("#suggestions").innerHTML = "";
    if (text)
      prefixTimer = setTimeout(async () => {
        try {
          const data = await api("suggest", { text, k: 6 });
          if ($("#q")?.value.trim() === text)
            $("#suggestions").innerHTML = data.terms
              .map((t) => button("term", esc(t), "compact", t))
              .join("");
        } catch (e) {
          toast(e.message);
        }
      }, 160);
  }
});
document.addEventListener("change", (e) => {
  if (e.target.id === "filter") {
    filter = e.target.value;
    chart();
  }
});
document.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    if (e.target.id === "preview") {
      const out = $("#preview-score");
      out.textContent = "Scoring…";
      try {
        const result = await api("preview", {
          document: $("#sample").value,
          text: $("#probe").value,
        });
        out.textContent =
          "Score " +
          result.score.toFixed(4) +
          " · BM25 " +
          result.bm25.toFixed(4) +
          " · Cosine " +
          result.cosine.toFixed(4);
      } catch (err) {
        out.textContent = err.message;
      }
      return;
    }
    if (e.target.id === "search") return await find();
    const id = $("#key").value.trim(),
      text = $("#body").value;
    if (
      state.docs.some((d) => d.id === id) &&
      !confirm("Replace the text of " + id + "?")
    )
      return;
    await api("put", { id, text });
    await refresh(true);
    toast("Indexed " + id);
  } catch (err) {
    toast(err.message);
  }
});
document.addEventListener("click", async (e) => {
  const el = e.target.closest("[data-op]");
  if (!el || busy) return;
  const { op, value } = el.dataset;
  if (op === "step") {
    traceStep = (traceStep + 1) % trace.length;
    render();
    return;
  }
  if (op === "prev" || op === "next") {
    docPage += op === "prev" ? -1 : 1;
    const form = $("#preview");
    render();
    $("#preview").replaceWith(form);
    return;
  }
  if (op === "term") {
    $("#q").value = value;
    $("#suggestions").innerHTML = "";
    return $("#search").requestSubmit();
  }
  if (op === "edit") {
    const d = state.docs[value];
    $("#key").value = d.id;
    $("#body").value = d.text;
    $("#body").focus();
    return;
  }
  if (
    op === "migrate" &&
    !confirm("Replace sandbox replicas and replay the current journal?")
  )
    return;
  busy = true;
  el.disabled = true;
  const before = el.innerHTML;
  el.textContent = "Working…";
  try {
    const reply = await api(op, { group: value });
    if (op === "snapshot") {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(reply);
      a.download = "nexus-demo.db";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    }
    await refresh(true);
    toast(
      reply.message ||
        {
          workload: "48 calls completed · " + state.rate.toFixed(1) + " RPC/s",
          toggle: "Replica state updated",
          migrate: "Migration completed",
          snapshot: "Snapshot verified",
        }[op],
    );
  } catch (err) {
    toast(err.message);
  } finally {
    busy = false;
    el.disabled = false;
    el.innerHTML = before;
  }
});
$("#theme").innerHTML = icon("moon", 20);
$("#theme").onclick = () => document.documentElement.classList.toggle("dark");
window.addEventListener("resize", chart);
window.addEventListener("hashchange", () =>
  go().catch((e) => toast(e.message)),
);
async function init() {
  try {
    if (browserDemo) browserData = await browserDemo.init();
    benchmarks = browserDemo
      ? browserData.benchmarks
      : await (await fetch("/benchmarks")).json();
    await go();
    if (browserDemo) return;
    setInterval(() => {
      if (!busy && !document.hidden)
        refresh().catch(() => {
          $("#live").textContent = "Offline";
          $("#live").className = "off";
        });
    }, 2500);
  } catch (e) {
    $("#main").textContent = "Unable to load the cluster. " + e.message;
  }
}
init();
