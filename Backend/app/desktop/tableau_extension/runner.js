/* AssureBI journey runner for a Tableau dashboard extension.
 * For every journey step: clear the journey fields, apply the step's filters on the validation
 * worksheet, read the KPI from the worksheet's summary data, and record the number.
 * Nothing is guessed: if a filter cannot be applied or a KPI cannot be found, the row gets an
 * error and a null value. Pure logic; the Tableau object is passed in so it can be tested with a mock.
 */
(function (root) {
  "use strict";

  function norm(s) { return String(s == null ? "" : s).toLowerCase().replace(/[^a-z0-9]+/g, ""); }

  // "SUM(Sales)", "AGG(Total Sales)", "Total Sales" -> compare on the bare name too
  function bare(s) {
    var m = /^[A-Za-z]+\((.*)\)$/.exec(String(s || "").trim());
    return norm(m ? m[1] : s);
  }

  function toNumber(v) {
    if (typeof v === "number") return isFinite(v) ? v : null;
    if (v == null) return null;
    var t = String(v).replace(/[,\s$€£%]/g, "");
    if (t === "" || isNaN(Number(t))) return null;
    return Number(t);
  }

  /* table: {columns:[{fieldName}], rows:[[value,...]]}. Finds the KPI named `measure`.
   * Wide layout: a column named like the measure. Long layout: Measure Names / Measure Values columns. */
  function readKpi(table, measure) {
    var cols = table.columns.map(function (c) { return c.fieldName; });
    var want = norm(measure), wantBare = bare(measure);
    var hit = -1, i;
    for (i = 0; i < cols.length && hit < 0; i++) if (norm(cols[i]) === want) hit = i;
    for (i = 0; i < cols.length && hit < 0; i++) if (bare(cols[i]) === wantBare) hit = i;
    if (hit >= 0) {
      if (table.rows.length === 0) return { value: null, error: "The sheet returned no rows for this filter state." };
      if (table.rows.length > 1) return { value: null, error: "The sheet returned " + table.rows.length +
        " rows; the validation sheet must show one mark (no dimensions)." };
      var n = toNumber(table.rows[0][hit]);
      return n === null ? { value: null, error: "The value of '" + cols[hit] + "' is not a number." } : { value: n, error: null };
    }
    var ni = -1, vi = -1;
    cols.forEach(function (c, k) { if (norm(c) === "measurenames") ni = k; if (norm(c) === "measurevalues") vi = k; });
    if (ni >= 0 && vi >= 0) {
      var found = table.rows.filter(function (r) { var nm = r[ni]; return norm(nm) === want || bare(nm) === wantBare; });
      if (found.length === 1) {
        var m = toNumber(found[0][vi]);
        return m === null ? { value: null, error: "The value of '" + measure + "' is not a number." } : { value: m, error: null };
      }
      return { value: null, error: found.length === 0 ? "Measure '" + measure + "' is not in Measure Names on the sheet."
        : "Measure '" + measure + "' appears " + found.length + " times." };
    }
    return { value: null, error: "No column or measure named '" + measure + "' on the sheet. Columns: " + cols.join(", ") };
  }

  function fieldsOf(rows) {
    var seen = {}, out = [];
    rows.forEach(function (r) { (r.filterDefs || []).forEach(function (f) { if (!seen[f.col]) { seen[f.col] = 1; out.push(f.col); } }); });
    return out;
  }

  function groupSteps(rows) {
    var order = [], map = {};
    rows.forEach(function (r) {
      var k = r.journey + "\u0000" + r.step;
      if (!map[k]) { map[k] = { journey: r.journey, step: r.step, action: r.action, filterDefs: r.filterDefs || [], rows: [] }; order.push(map[k]); }
      map[k].rows.push(r);
    });
    return order;
  }

  async function readTable(ws) {
    var reader = await ws.getSummaryDataReaderAsync(10000, { ignoreSelection: true });
    var columns = null, rows = [];
    try {
      for (var p = 0; p < reader.pageCount; p++) {
        var page = await reader.getPageAsync(p);
        columns = columns || page.columns;
        page.data.forEach(function (r) { rows.push(r.map(function (c) { return c.value; })); });
      }
    } finally { await reader.releaseAsync(); }
    return { columns: columns || [], rows: rows };
  }

  async function applyFilter(tableau, ws, f) {
    var T = tableau.FilterUpdateType;
    if (f.op === "between") {
      return ws.applyRangeFilterAsync(f.col, { min: Number(f.min), max: Number(f.max) });
    }
    var vals = f.op === "in" ? f.values : [f.value];
    if (f.numeric) {
      // numeric equality as a one point range: works for measures and number dimensions alike
      if (vals.length === 1) return ws.applyRangeFilterAsync(f.col, { min: Number(vals[0]), max: Number(vals[0]) });
    }
    return ws.applyFilterAsync(f.col, vals, T.Replace);
  }

  /* template: the JSON from /tableau/results-template. Returns the same object with values filled in. */
  async function runAll(opts) {
    var tableau = opts.tableau, ws = opts.worksheet, tpl = opts.template, log = opts.log || function () {};
    var fields = fieldsOf(tpl.values);
    var steps = groupSteps(tpl.values);
    var done = 0;
    for (var s = 0; s < steps.length; s++) {
      var st = steps[s], stepError = null;
      try {
        for (var c = 0; c < fields.length; c++) await ws.clearFilterAsync(fields[c]);
        for (var f = 0; f < st.filterDefs.length; f++) {
          try { await applyFilter(tableau, ws, st.filterDefs[f]); }
          catch (e) { throw new Error("Could not apply filter on '" + st.filterDefs[f].col + "': " + (e && e.message || e) +
            ". Drag this field to the Filters shelf of the validation sheet and try again."); }
        }
      } catch (e) { stepError = e.message; }
      var table = null;
      if (!stepError) { try { table = await readTable(ws); } catch (e2) { stepError = "Could not read the sheet: " + (e2 && e2.message || e2); } }
      st.rows.forEach(function (r) {
        if (stepError) { r.value = null; r.error = stepError; return; }
        var k = readKpi(table, r.measure);
        r.value = k.value; r.error = k.error;
      });
      done++;
      log({ done: done, total: steps.length, journey: st.journey, step: st.step, error: stepError });
    }
    // leave the sheet as we found it
    for (var c2 = 0; c2 < fields.length; c2++) { try { await ws.clearFilterAsync(fields[c2]); } catch (e3) {} }
    tpl.executed_by = "Tableau Desktop extension (AssureBI Validation 0.1.0)";
    tpl.measured_at = new Date().toISOString();
    tpl.evidence_level = 2;
    return tpl;
  }

  var api = { norm: norm, bare: bare, toNumber: toNumber, readKpi: readKpi, fieldsOf: fieldsOf,
              groupSteps: groupSteps, runAll: runAll };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.AssureRunner = api;
})(typeof window !== "undefined" ? window : this);
