AssureBI local agent
====================
Easiest:  run_assurebi.bat in the package root (opens Desktop, refreshes, runs, uploads).

Manual:
1. Open the .pbip in Power BI Desktop and click Refresh (Home > Refresh).
2. One time:  pip install pythonnet     (not needed when assurebi_agent.exe is in this folder)
3. Double-click run_agent.bat   (or:  python assurebi_agent.py)

Options
  --auto        hands-free: wait for the engine, refresh through it, run, upload
  --after T     ignore Desktop sessions started before Unix time T (used by run_assurebi.ps1)
  --wait N      --auto: seconds to wait for Desktop to open the model (default 300)
  --refresh     ask the local engine to refresh first, then continue as normal
  --port N      use this Analysis Services port instead of auto-detect
  --list-ports  show detected Desktop engines
  --no-upload   only write powerbi_results.json (then upload it in the AssureBI UI)
  --server URL  backend address if different from config.json

The agent only reads the model (queries), plus the refresh command in --auto / --refresh.
It sends results to the backend named in config.json using the one-time token in that file.
