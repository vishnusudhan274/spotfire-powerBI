"""AssureBI Tableau install checker.  Run from the Backend folder:   python check_install.py
Reports files that are missing, imports that cannot resolve, and the two main.py lines."""
import os, re, sys, pathlib

REQUIRED = [
    "app/services/tableau_service.py", "app/services/source_extract.py", "app/rules/tableau_catalog.py",
    "app/powerbi/tableau_data.py", "app/powerbi/tableau_filters.py", "app/powerbi/tableau_visuals.py",
    "app/powerbi/tableau_expr.py", "app/powerbi/tableau_prepare.py",
    "app/desktop/tableau_sheet.py", "app/desktop/tableau_queue.py",
    "app/routers/tableau_extension.py",
    "app/desktop/tableau_extension/index.html", "app/desktop/tableau_extension/runner.js",
    "app/desktop/tableau_extension/lib/tableau.extensions.1.latest.min.js",
]
PRE_EXISTING = {"app/certification_evidence.py", "app/certification_signoffs.py"}   # also missing in the original project

problems = []
if not pathlib.Path("app").is_dir():
    sys.exit("Run this from the Backend folder (the one that contains the 'app' folder).")

for f in REQUIRED:
    if not os.path.exists(f):
        problems.append(f"MISSING FILE      {f}")

for f in pathlib.Path("app").rglob("*.py"):
    text = f.read_text(errors="ignore")
    for m in re.finditer(r"^\s*from (app(?:\.\w+)+) import|^\s*import (app(?:\.\w+)+)", text, re.M):
        mod = (m.group(1) or m.group(2)).replace(".", "/")
        if not (os.path.exists(mod + ".py") or os.path.isdir(mod)):
            tag = "already missing before the Tableau work" if mod + ".py" in PRE_EXISTING else "UNRESOLVED IMPORT"
            problems.append(f"{tag:<18} {mod}.py   (imported by {f.as_posix()})")

main = pathlib.Path("app/main.py")
if main.exists():
    t = main.read_text(errors="ignore")
    if "tableau_extension" not in t:
        problems.append("MAIN.PY           app/main.py has no 'tableau_extension' (see step 3 in FIX_STEPS.txt)")
    elif "include_router(tableau_extension.router)" not in t:
        problems.append("MAIN.PY           app/main.py imports tableau_extension but never calls "
                        "app.include_router(tableau_extension.router)")
st = pathlib.Path("app/desktop/stages.py")
if st.exists() and "tableau_prepare" not in st.read_text(errors="ignore"):
    problems.append("OLD stages.py     app/desktop/stages.py is not the Tableau version")

real = [p for p in problems if "already missing" not in p]
print("\n".join(problems) if problems else "All Tableau files and imports are in place.")
print()
print("RESULT: " + ("FIX THE LINES ABOVE" if real else "OK") )
