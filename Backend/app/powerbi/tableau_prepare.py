"""Make every Tableau calculation self-contained before it is planned.

Tableau formulas reference other calculated fields ([Profit Flag]) and parameters ([Parameters].[Top N]).
The plan stores one expression per measure and later stages evaluate that string alone, so references are
replaced here, once, by the formula / current value they stand for (parameters keep the value they have in the
workbook: parity is checked at that setting).
"""
from __future__ import annotations

import copy
import re

_PARAM = re.compile(r"\[Parameters\]\.\[([^\]]+)\]", re.I)
_REF = re.compile(r"(?<!\.)\[([^\]]+)\]")


def prepare_items(items: list) -> list:
    params = {str(i.name).strip().lower(): i.expressionOrCode for i in items
              if i.type == "parameter" and i.expressionOrCode}
    calcs = {str(i.name).strip().lower(): i.expressionOrCode for i in items
             if i.type in ("calculation", "script") and i.expressionOrCode}

    def inline(expr: str, stack: frozenset) -> str:
        expr = _PARAM.sub(lambda m: f"({params[m.group(1).strip().lower()]})"
                          if m.group(1).strip().lower() in params else m.group(0), expr)

        def ref(m):
            nm = m.group(1).strip().lower()
            if nm in calcs and nm not in stack:
                return "(" + inline(calcs[nm], stack | {nm}) + ")"
            return m.group(0)
        return _REF.sub(ref, expr)

    out = []
    for i in items:
        if i.type in ("calculation", "script") and i.expressionOrCode:
            j = i.model_copy() if hasattr(i, "model_copy") else copy.copy(i)
            j.expressionOrCode = inline(i.expressionOrCode, frozenset({str(i.name).strip().lower()}))
            out.append(j)
        else:
            out.append(i)
    return out
