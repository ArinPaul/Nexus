const assert = require("node:assert/strict");
const data = require(process.argv[2]);
global.window = {};
global.fetch = async () => ({ ok: true, json: async () => data });
require("./browser.js");
(async () => {
  const {init, api} = window.nexusBrowser;
  await init();
  assert.equal(data.catalog.length, 2048);
  for (const report of ["snapshot-load", "replicated-load", "quality"]) {
    assert.deepEqual(data.benchmarks[report], require("../../benchmarks/" + report + ".json"));
  }
  const query = {text:"automobile", k:5, weight:0};
  const lexical = api("search",query);
  const hybrid = api("search",{...query, weight:0.6});
  assert(!lexical.hits.some(h=>h.id==="doc-002"));
  assert(hybrid.hits.some(h=>h.id==="doc-002" && h.bm25===0 && h.cosine>0));
  assert(api("suggest",{text:"veh",k:10}).terms.includes("vehicle"));
  const count=api("state").total;
  api("workload");
  assert.equal(api("state").total,count+48);
  console.log("Static demo search, prefix completion and workload passed");
})();
