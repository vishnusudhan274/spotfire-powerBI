"""Approach A: validate the migrated model inside Power BI Desktop (no publishing).

Flow
  build    -> PBIP project (TMDL model + PBIR report + validation bundle + local agent) as a zip
  (user)   -> unzip, open the .pbip in Power BI Desktop, Refresh, run the agent
  results  -> agent uploads powerbi_results.json
  compare  -> Spotfire (source rows) vs Power BI (Desktop DAX) vs approved oracle
  replay   -> filter journeys replayed as DAX under filter context
"""
