// flow-parsers.js — pure parsing helpers, no React/DOM deps.
// Concatenated into the SPA bundle by build.mjs (top-level function = global
// in the bundle scope). Also unit-tested in tests/spa/ via `new Function`.

function parseRunResult(data) {
  const text = (data && data.output) || '';
  const lines = text.split('\n');
  const tests = [];
  const errorMsgs = {};

  // 1. Per-test verbose lines: "tests/foo.py::test_one PASSED [25%]"
  for (const line of lines) {
    const m = line.match(/^(\S+\.py)::(\S+)\s+(PASSED|FAILED|ERROR|SKIPPED)/);
    if (m) {
      const status = (m[3] === 'PASSED' || m[3] === 'SKIPPED') ? 'pass' : 'fail';
      tests.push({ name: m[2], status, ms: 0 });
    }
  }

  // 2. Short summary line: "FAILED tests/foo.py::test_x - msg"
  for (const line of lines) {
    const f = line.match(/^FAILED\s+\S+::(\S+)\s*-\s*(.+)$/);
    if (f) errorMsgs[f[1]] = f[2];
  }

  // 3. FAILURES block: each "____ test_name ____" header followed by stack/asserts.
  const failHeader = /^_+\s+(\S+?)\s+_+$/;
  let i = 0;
  while (i < lines.length) {
    if (/^=+\s*FAILURES\s*=+/.test(lines[i])) {
      i++;
      while (i < lines.length && !/^=+\s*(short test summary|warnings|passed|failed|error)/i.test(lines[i])) {
        const h = lines[i].match(failHeader);
        if (h) {
          const name = h[1];
          const buf = [];
          i++;
          while (i < lines.length && !failHeader.test(lines[i]) && !/^=+/.test(lines[i])) {
            buf.push(lines[i]);
            i++;
          }
          const detail = buf.join('\n').trim().split('\n').slice(-6).join('\n').slice(0, 600);
          if (detail && !errorMsgs[name]) errorMsgs[name] = detail;
          continue;
        }
        i++;
      }
      continue;
    }
    i++;
  }
  tests.forEach(t => { if (errorMsgs[t.name]) t.msg = errorMsgs[t.name]; });

  const summary = [...lines].reverse().find(l => /\b\d+\s+(passed|failed|error)/.test(l));
  const summaryMsg = summary ? summary.replace(/=+/g, '').trim() : '';
  const rc = data ? data.returncode : 1;
  return {
    msg: summaryMsg || (rc === 0 ? 'pytest completed' : `pytest exited ${rc}`),
    tests: tests.length
      ? tests
      : [{ name: 'pytest', status: rc === 0 ? 'pass' : 'fail', ms: 0, msg: text.slice(-400) }],
    meta: { returncode: String(rc), coverage: (data && data.coverage) || '—' },
  };
}

// Merge two run-history arrays by id (later ts wins), capped to `cap`.
function mergeRunHistory(localRuns, remoteRuns, cap) {
  cap = cap || 200;
  const byId = new Map();
  for (const r of (remoteRuns || [])) {
    if (r && r.id) byId.set(r.id, r);
  }
  for (const r of (localRuns || [])) {
    if (!r || !r.id) continue;
    const existing = byId.get(r.id);
    if (!existing || (r.ts || 0) >= (existing.ts || 0)) byId.set(r.id, r);
  }
  return [...byId.values()]
    .sort((a, b) => (a.ts || 0) - (b.ts || 0))
    .slice(-cap);
}
