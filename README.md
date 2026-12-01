# AssureBI - Approach A: validate in Power BI Desktop (no publishing)

The migrated model is built as a **Power BI Project (PBIP)**, opened in Power BI Desktop, queried locally,
and the values are compared with Spotfire and the approved oracle. Nothing is published, no Fabric/Power BI
workspace, tenant or sign-in is needed. (Approach B, publish + trial workspace, is the separate project.)

```
AssureBI-ApproachA-Desktop/
  Frontend/                         unchanged React app
  Backend/
    app/desktop/                    NEW  plan, PBIP/TMDL writer, results comparison, stages, persistence
    app/desktop/agent_src/          NEW  the local agent that ships inside every package
    app/routers/desktop.py          NEW  /v1/desktop/... endpoints
    journey_runner/desktop_journey_runner.py   NEW  publishes DAX journey results (no browser)
    app/comparator.py, journey_executor.py, powerbi/{translator,queries,model_builder,source_data,...}  reused
    tests/test_desktop_mode.py      NEW  offline tests
    scripts/make_sample_pbip.py     NEW  build a try-me package from source_data/*.csv
```

## Flow
1. Backend `.env`: copy `.env.example`, set `ASSUREBI_TARGET_MODE=DESKTOP` (and `ASSUREBI_PUBLIC_URL`).
2. Upload the DXP and start a run in the UI as usual. The run goes Discover, Assess, Generate, **Build** (creates the
   package) and then pauses at **Refresh** (status BLOCKED, "Waiting for Power BI Desktop").
3. Download the package: `GET /v1/desktop/runs/{run_id}/package`. Unzip it.
4. Double-click `<name>.pbip`. In Power BI Desktop click **Refresh** (data is embedded, no credentials needed).
5. On that machine: `pip install pythonnet`, then double-click `assurebi/run_agent.bat`.
   The agent finds the local Analysis Services port, runs every DAX query and journey step, saves
   `powerbi_results.json` and uploads it (token in `config.json`).
6. The backend continues the same run from Refresh: Compare (Spotfire vs Power BI vs oracle), Replay (DAX journeys),
   Detect, Repair, Retest, Certify.
   No upload possible? Post the file to `POST /v1/desktop/runs/{run_id}/results/manual`.

## What is and is not validated
- Validated: every translated measure, total and per-slice, and every journey step *as DAX under filter context*
  (filter, add a second filter, clear), on the model as Desktop loads it. Verdict rules are Approach B's comparator:
  no approved oracle means parity only, which can never PASS.
- Not validated: how visuals render, slicer / cross-filter behaviour in the report UI, report-level security.
  Journey "behavior" here only means the filtered query ran.
- Calculations the translator cannot express are reported BLOCKED with the reason, not guessed.

## Certification gates
DEPLOYMENT passes once the agent has queried the model open in Desktop; REFRESH passes when the model's refresh is
confirmed Completed. COMPARE etc. come from the persisted comparison as before.

## Try it without a real run
`python scripts/make_sample_pbip.py Sample_Desktop_Model_pbip.zip` builds a package from `source_data/*.csv`.
Open it in Desktop, Refresh, run the agent with `--no-upload`, and look at `powerbi_results.json`.

## Changes in this drop
- Agent also finds the ADOMD client DLL inside Power BI Desktop's own `bin` folder (set `ADOMD_DLL_DIR` to override).
- Measures use `formatString: #,0.00`; `run_agent.bat` uses CRLF line endings.

## Not yet verified on a real machine (read before the demo)
- Power BI Desktop opening the generated TMDL/PBIR (preview features may need enabling: PBIP, TMDL, PBIR).
  If the report is rejected set `ASSUREBI_DESKTOP_VISUALS=0` and rebuild.
- The agent against a live Desktop engine (port discovery, ADOMD DLL discovery, column naming of results).
  `--refresh` (TMSL refresh from the agent) is experimental; the manual Refresh click is the supported path.
- The web/DB layer (router, stages, persistence) was syntax-checked but not run here; the offline tests cover the
  plan, PBIP files, agent core, comparison and journey logic.
- Frontend has no "Download package" / "Upload results" buttons yet; use the endpoints.

## Tests
`pytest tests/test_desktop_mode.py` (or `python tests/test_desktop_mode.py`).
