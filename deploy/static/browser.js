// Self-contained browser search. No visitor text is sent to a server.
window.nexusBrowser = (() => {
  const dim = 384;
  const words = (text) => text.toLowerCase().match(/[\p{L}\p{N}_]+/gu) || [];
  const frequencies = (text) => {
    const terms = new Map();
    for (const t of words(text)) terms.set(t, (terms.get(t) || 0) + 1);
    return terms;
  };
  function normalize(v) {
    const norm = Math.hypot(...v) || 1;
    for (let j = 0; j < dim; j++) v[j] /= norm;
    return v;
  }
  function decode(encoded) {
    const bytes = atob(encoded),
      rows = [];
    for (let i = 0; i < bytes.length; i += dim) {
      const row = new Float32Array(dim);
      for (let j = 0; j < dim; j++) {
        const b = bytes.charCodeAt(i + j);
        row[j] = b > 127 ? b - 256 : b;
      }
      rows.push(normalize(row));
    }
    return rows;
  }
  function cosine(a, b) {
    let value = 0;
    for (let j = 0; j < dim; j++) value += a[j] * b[j];
    return Math.min(1, Math.max(-1, value));
  }
  const trie = new Map(),
    postings = new Map(),
    lengths = [],
    calls = [];
  let docs, vectors, embeddings, avg, state;
  function embed(text) {
    const exact = embeddings.get(text.trim().toLowerCase());
    if (exact) return exact;
    const sum = new Float32Array(dim);
    for (const word of words(text)) {
      const row = embeddings.get(word);
      if (row) for (let j = 0; j < dim; j++) sum[j] += row[j];
    }
    return normalize(sum);
  }
  function index(doc, i) {
    const terms = frequencies(doc.text);
    lengths[i] = words(doc.text).length;
    for (const [term, tf] of terms) {
      if (!postings.has(term)) {
        postings.set(term, []);
        let node = trie;
        for (const c of term) {
          if (!node.has(c)) node.set(c, new Map());
          node = node.get(c);
        }
        node.set("", term);
      }
      postings.get(term).push([i, tf]);
    }
  }
  function suggest(text, k) {
    let node = trie;
    for (const c of text.toLowerCase()) node = node?.get(c);
    const terms = [];
    function walk(n) {
      if (!n || terms.length >= k) return;
      for (const c of [...n.keys()].sort()) {
        if (terms.length >= k) break;
        if (c === "") terms.push(n.get(c));
        else walk(n.get(c));
      }
    }
    walk(node);
    return { terms };
  }
  function bm25(n, df, tf, ratio) {
    return (
      (Math.log1p((n - df + 0.5) / (df + 0.5)) * tf * 2.2) /
      (tf + 1.2 * (0.25 + 0.75 * ratio))
    );
  }
  function hit(id, bm25, cosine, w) {
    const score = w
      ? ((1 - w) * bm25) / (1 + bm25) + w * Math.max(0, cosine)
      : bm25;
    return { id, score, bm25, cosine };
  }
  function search(text, k, weight) {
    const scores = new Float64Array(docs.length);
    for (const term of frequencies(text).keys()) {
      const list = postings.get(term) || [];
      for (const [i, tf] of list)
        scores[i] += bm25(docs.length, list.length, tf, lengths[i] / avg);
    }
    const v = weight ? embed(text) : null;
    const hits = [];
    for (let i = 0; i < docs.length; i++) {
      const h = hit(
        docs[i].id,
        scores[i],
        v ? cosine(v, vectors[i]) : 0,
        weight,
      );
      if (h.score > 1e-10) hits.push(h);
    }
    hits.sort((a, b) => b.score - a.score || (a.id < b.id ? -1 : 1));
    return { hits: hits.slice(0, k) };
  }
  function preview({ document, text }) {
    const tf = frequencies(document);
    let score = 0;
    for (const t of frequencies(text).keys())
      if (tf.has(t)) score += bm25(1, 1, tf.get(t), 1);
    return hit("preview", score, cosine(embed(document), embed(text)), 0.6);
  }
  function record(method, text, k, weight) {
    const start = performance.now();
    const data = method === "Find" ? search(text, k, weight) : suggest(text, k);
    data.ms = performance.now() - start;
    calls.push({
      method,
      query: text,
      n: ++state.total,
      ms: data.ms,
      status: "OK",
      time: new Date().toTimeString().slice(0, 8),
    });
    if (calls.length > 500) calls.shift();
    return data;
  }
  function workload() {
    const start = performance.now();
    for (let i = 0; i < 48; i++) {
      const term = [
        "search",
        "automobile",
        "python",
        "engine",
        "road",
        "software",
        "index",
        "retrieval",
      ][i % 8];
      if (i % 5 === 0) record("Suggest", term.slice(0, 2), 5, 0);
      else record("Find", term, 5, i % 3 ? 0.6 : 0);
    }
    state.rate = 48000 / Math.max(0.001, performance.now() - start);
    return {};
  }
  async function init() {
    const response = await fetch("./collection.json");
    if (!response.ok) throw Error("Could not load the sample collection");
    const data = await response.json();
    docs = data.catalog;
    vectors = decode(data.vectors);
    const rows = decode(data.queries);
    embeddings = new Map(data.terms.map((term, i) => [term, rows[i]]));
    docs.forEach(index);
    avg = lengths.reduce((a, b) => a + b, 0) / docs.length;
    state = {
      ...data.snapshot,
      public: true,
      ready: true,
      total: 0,
      errors: 0,
      model: "MiniLM vectors",
      calls,
    };
    workload();
    return data;
  }
  function api(op, body) {
    switch (op) {
      case "state":
        return { ...state };
      case "workload":
        return workload();
      case "search":
        return record("Find", body.text, body.k, body.weight);
      case "suggest":
        return record("Suggest", body.text, body.k, 0);
      case "preview":
        return preview(body);
      default:
        throw Error("This operation requires a local Nexus server");
    }
  }
  return { init, api };
})();
