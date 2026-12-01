# -*- coding: utf-8 -*-
# AssureBI | Spotfire journey runner
# Run id      : __RUN_ID__
# Application : __APP_ID__
# Generated   : __GENERATED__
# Steps       : __STEP_COUNT__  (values to read: __VALUE_COUNT__)
#
# Run inside Spotfire Analyst with the analysis open: add a Text Area, insert an Action Control of type
# "Script", paste this script and run it. It writes Spotfire_Results___RUN_ID__.zip (values and screenshots)
# to <My Documents>\AssureBI\.

import os
import shutil
import clr
import traceback

clr.AddReference("System.Drawing")
clr.AddReference("System.IO.Compression.FileSystem")
from System import Environment, DateTime
from System.Drawing import Bitmap, Graphics, Rectangle, Color
from System.Drawing.Imaging import ImageFormat
from System.IO.Compression import ZipFile
from System.IO import StringWriter
from System.Collections.Generic import List

RUN_ID = "__RUN_ID__"
STEPS = __STEPS__

# ---------------------------------------------------------------------------------------------- helpers
try:
    text_type = unicode  # IronPython 2
except NameError:
    text_type = str


def _esc(s):
    out = []
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 32 or o > 126:
            out.append("\\u%04x" % o)
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def to_json(o, ind=0):
    pad = "  " * (ind + 1)
    end = "  " * ind
    if o is None:
        return "null"
    if o is True:
        return "true"
    if o is False:
        return "false"
    if isinstance(o, (int, float)):
        return repr(o)
    if isinstance(o, (list, tuple)):
        if not o:
            return "[]"
        return "[\n" + ",\n".join(pad + to_json(x, ind + 1) for x in o) + "\n" + end + "]"
    if isinstance(o, dict):
        if not o:
            return "{}"
        return "{\n" + ",\n".join(pad + _esc(text_type(k)) + ": " + to_json(v, ind + 1) for k, v in o.items()) + "\n" + end + "}"
    return _esc(text_type(o))


def now_text():
    return DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")


ROOT_DIR = os.path.join(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "AssureBI")
OUT_DIR = os.path.join(ROOT_DIR, RUN_ID)
SHOT_DIR = os.path.join(OUT_DIR, "screens")
ZIP_FILE = os.path.join(ROOT_DIR, "Spotfire_Results_%s.zip" % RUN_ID)
if os.path.isdir(OUT_DIR):
    shutil.rmtree(OUT_DIR)
os.makedirs(SHOT_DIR)
SCREENSHOTS = True          # one image per visual of the original page, after each step's filters
SHOT_WIDTH, SHOT_HEIGHT = 900, 600
RESULT_FILE = os.path.join(OUT_DIR, "Spotfire_Results_%s.json" % RUN_ID)
LOG_FILE = os.path.join(OUT_DIR, "Spotfire_Run_%s.log" % RUN_ID)
_log_lines = []


def log(msg):
    line = "%s  %s" % (now_text(), text_type(msg))
    _log_lines.append("".join(c if 31 < ord(c) < 127 else "?" for c in line))


def flush_log():
    f = open(LOG_FILE, "w")
    try:
        f.write("\n".join(_log_lines))
    finally:
        f.close()


# ---------------------------------------------------------------------------------------- Spotfire API
from Spotfire.Dxp.Application.Visuals import CrossTablePlot, VisualContent

try:
    from Spotfire.Dxp.Application.Filters import ListBoxFilter
except Exception:
    ListBoxFilter = None
try:
    from Spotfire.Dxp.Application.Filters import RangeFilter
except Exception:
    RangeFilter = None
try:
    from Spotfire.Dxp.Application.Filters import CheckBoxFilter
except Exception:
    CheckBoxFilter = None
try:
    from Spotfire.Dxp.Application.Filters import RadioButtonFilter
except Exception:
    RadioButtonFilter = None
try:
    from Spotfire.Dxp.Application.Filters import ItemFilter
except Exception:
    ItemFilter = None
try:
    from Spotfire.Dxp.Data import ValueRange
except Exception:
    ValueRange = None


def find_table(name):
    for t in Document.Data.Tables:
        if t.Name == name:
            return t
    raise Exception("Data table '%s' was not found in this analysis." % name)


def filter_collection(table):
    try:
        return Document.FilteringSchemes.DefaultFilteringSchemeReference[table]
    except Exception:
        return Document.FilteringSchemes[0][table]


def reset_filters():
    for t in Document.Data.Tables:
        try:
            filter_collection(t).ResetAllFilters()
        except Exception as ex:
            log("reset filters on '%s' failed: %s" % (t.Name, ex))


def _as(flt, cls):
    if cls is None:
        return None
    try:
        return flt.As[cls]()
    except Exception:
        return None


def _num(v):
    return float(str(v).replace(",", ""))


def apply_filter(f):
    """Apply one journey filter on top of the filters already applied."""
    table = find_table(f["table"])
    col = f["col"]
    flt = filter_collection(table)[col]
    op = f.get("op") or "eq"

    if op == "between":
        lo, hi = _num(f["min"]), _num(f["max"])
        rf = _as(flt, RangeFilter)
        if rf is None:
            raise Exception("'%s' is not a range filter in this analysis." % col)
        try:
            rf.Range = ValueRange[float](lo, hi)
        except Exception:
            rf.SetSelection(lo, hi)
        return

    vals = list(f["values"]) if op == "in" else [f["value"]]
    if f.get("numeric"):
        vals = [_num(v) for v in vals]

    lb = _as(flt, ListBoxFilter)
    if lb is not None:
        lb.IncludeAllValues = False
        try:
            lb.SetSelection(List[type(vals[0])](vals))
        except Exception:
            lb.SetSelection(*vals)
        return
    for cls in (CheckBoxFilter, RadioButtonFilter, ItemFilter):
        one = _as(flt, cls)
        if one is not None:
            if len(vals) > 1:
                raise Exception("'%s' allows a single value only." % col)
            one.Value = vals[0]
            return
    raise Exception("Filter type of '%s' is not supported (%s)." % (col, flt.GetType().Name))


class Probe(object):
    """A temporary page with one cross table that evaluates an expression under the current filters."""

    def __init__(self):
        self.original = Document.ActivePageReference
        self.page = Document.Pages.AddNew("AssureBI probe")
        self.vis = self.page.Visuals.AddNew[CrossTablePlot]()
        self.table = None

    def value(self, table, expression):
        if self.table is not table:
            self.vis.Data.DataTableReference = table
            self.table = table
        self.vis.CellValue.Expression = expression
        w = StringWriter()
        self.vis.As[VisualContent]().ExportText(w)
        text = w.ToString()
        return parse_export(text), text

    def capture(self, tag):
        """Render every visual of the page the analysis was opened on. Never raises."""
        files = []
        try:
            Document.ActivePageReference = self.original
            n = 0
            for vis in self.original.Visuals:
                n += 1
                try:
                    content = vis.As[VisualContent]()
                    if content is None:
                        continue
                    bmp = Bitmap(SHOT_WIDTH, SHOT_HEIGHT)
                    g = Graphics.FromImage(bmp)
                    g.Clear(Color.White)
                    content.Render(g, Rectangle(0, 0, SHOT_WIDTH, SHOT_HEIGHT))
                    name = "%s_%02d.png" % (tag, n)
                    bmp.Save(os.path.join(SHOT_DIR, name), ImageFormat.Png)
                    g.Dispose()
                    bmp.Dispose()
                    files.append("screens/" + name)
                except Exception as ex:
                    log("  screenshot of visual %d failed: %s" % (n, ex))
        except Exception as ex:
            log("  screenshots skipped: %s" % ex)
        finally:
            try:
                Document.ActivePageReference = self.page
            except Exception:
                pass
        return files

    def close(self):
        try:
            Document.ActivePageReference = self.original
            Document.Pages.Remove(self.page)
        except Exception as ex:
            log("could not remove the probe page: %s" % ex)


def parse_export(text):
    lines = [l for l in text.replace("\r", "").split("\n") if l.strip()]
    if not lines:
        return None
    cells = [c.strip().strip('"') for c in lines[-1].split("\t")]
    cells = [c for c in cells if c != ""]
    return cells[-1] if cells else None


# ----------------------------------------------------------------------------------------------- run
def run():
    results = []
    captures = []
    shot_no = 0
    probe = None
    try:
        probe = Probe()
        reset_filters()
        current = None
        last_step_error = None
        for row in STEPS:
            sid = (row["journey_id"], row["step"])
            step_error = None
            if sid != current:
                current = sid
                reset_filters()
                log("Journey '%s' step %s: %s" % (row["journey"], row["step"], row["filters_text"]))
                try:
                    for f in row["filters"]:
                        apply_filter(f)
                except Exception as ex:
                    step_error = "filter failed: %s" % ex
                    log("  " + step_error)
                last_step_error = step_error
                if SCREENSHOTS and not step_error:
                    shot_no += 1
                    shots = probe.capture("s%03d" % shot_no)
                    captures.append({"journey_id": row["journey_id"], "journey": row["journey"], "step": row["step"],
                                     "filters": row["filters_text"], "files": shots})
            else:
                step_error = last_step_error
            entry = {"key": row["key"], "filters": row["filters_text"], "value": None, "raw": None, "error": None}
            if step_error:
                entry["error"] = step_error
            elif not row["expression"]:
                entry["error"] = "no Spotfire expression for this calculation"
            else:
                try:
                    value, raw_text = probe.value(find_table(row["table"]), row["expression"])
                    entry["value"] = entry["raw"] = value
                    log("  %s = %s" % (row["measure"], value))
                    if value is None:
                        entry["error"] = "the expression returned no value"
                        log("  export text: %r" % raw_text)
                except Exception as ex:
                    entry["error"] = "evaluation failed: %s" % ex
                    log("  %s: %s" % (row["measure"], entry["error"]))
            results.append(entry)
    except Exception as ex:
        log("run aborted: %s" % ex)
        log(traceback.format_exc())
        done = set(r["key"] for r in results)
        for row in STEPS:
            if row["key"] not in done:
                results.append({"key": row["key"], "filters": row["filters_text"], "value": None, "raw": None,
                                "error": "run aborted: %s" % ex})
    finally:
        if probe is not None:
            probe.close()
        try:
            reset_filters()
        except Exception:
            pass

    payload = {"schema": 1, "run_id": RUN_ID, "executed_by": Environment.UserName, "executed_at": now_text(),
               "values": results, "captures": captures}
    f = open(RESULT_FILE, "w")
    try:
        f.write(to_json(payload))
    finally:
        f.close()
    flush_log()
    ok = len([r for r in results if r["value"] is not None])
    if os.path.isfile(ZIP_FILE):
        os.remove(ZIP_FILE)
    ZipFile.CreateFromDirectory(OUT_DIR, ZIP_FILE)
    return ok, len(results)


ok, total = run()
try:
    from System.Windows.Forms import MessageBox
    MessageBox.Show("%d of %d values read.\n\nResults file:\n%s" % (ok, total, ZIP_FILE), "AssureBI")
except Exception:
    print("%d of %d values read. Results file: %s" % (ok, total, ZIP_FILE))
