"""Tableau calculated-field engine: formula -> DAX measure, and the SAME formula evaluated on the source rows.

Scope (anything else raises Unsupported -> the metric is reported BLOCKED, never guessed):
  * aggregates over row-level expressions: SUM AVG MIN MAX COUNT COUNTD MEDIAN
  * IF / ELSEIF / ELSE / END, CASE / WHEN, IIF, ZN, IFNULL, ISNULL, ABS, ROUND, UPPER, LOWER, LEN,
    CONTAINS, STARTSWITH, ENDSWITH, AND / OR / NOT, + - * /, comparisons
  * FIXED level-of-detail expressions, wrapped in an outer aggregate (AVG, MIN and MAX over one use one value per group, checked in Tableau Desktop; SUM, COUNT and MEDIAN are still per row and unconfirmed)
  * INCLUDE / EXCLUDE level-of-detail expressions as the argument of an outer aggregate, evaluated at the KPI
    level (a view with no dimensions): INCLUDE [d] groups by d inside the current filters, EXCLUDE [d] has no
    dimension left to remove, so it is the aggregate over the whole filtered set
  * % (remainder, sign of the dividend), ^ (power), COUNTD of an expression
  * SQRT EXP LN LOG POWER FLOOR CEILING SIGN, two-argument MIN / MAX, LEFT RIGHT TRIM
  * dates, as numbers: YEAR MONTH DAY QUARTER, DATEPART('year'|'quarter'|'month'|'day'|'weekday'),
    DATEDIFF('year'|'quarter'|'month'|'day', start, end) (counts boundaries crossed, like Tableau and DAX)
  * parameters (their current value is substituted before this engine sees the formula)
NOT supported (blocked with a reason): table calculations (their result depends on the worksheet's layout:
partitioning and direction), an INCLUDE / EXCLUDE LOD that is not the direct argument of an aggregate, a row-level
or LOD result with no aggregate, date literals / date arithmetic (DATEADD, DATETRUNC, TODAY), regex.

Semantics mirrored on both sides (the DAX differs from Tableau here, so it is guarded):
  null propagation in + and -, division by zero = blank, case-sensitive string equality, a null never
  satisfies a comparison.
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

import numpy as np
import pandas as pd

from app.powerbi.translator import Unsupported, dax_col, dax_table
from app.powerbi.translator import _is_num as is_num

AGG_FUNCS = {"SUM", "AVG", "MIN", "MAX", "COUNT", "COUNTD", "MEDIAN"}
TABLE_CALCS = re.compile(r"^(RUNNING_\w+|WINDOW_\w+|RANK\w*|LOOKUP|INDEX|FIRST|LAST|SIZE|TOTAL|PREVIOUS_VALUE)$", re.I)
SCALAR_FUNCS = {"ZN", "IFNULL", "ISNULL", "IIF", "ABS", "ROUND", "UPPER", "LOWER", "LEN",
                "CONTAINS", "STARTSWITH", "ENDSWITH", "SQRT", "EXP", "LN", "LOG", "POWER", "FLOOR", "CEILING",
                "SIGN", "LEFT", "RIGHT", "TRIM", "YEAR", "MONTH", "DAY", "QUARTER", "DATEPART", "DATEDIFF"}
_DATE_PARTS = ("year", "quarter", "month", "day", "weekday")
_VIEW_LODS = ("INCLUDE", "EXCLUDE")      # LODs whose meaning depends on the view's dimensions
SIGNAL = re.compile(r"\{|\bIF\b[^()]*\bTHEN\b|\bCASE\b|\bZN\s*\(|\bIFNULL\s*\(|\bIIF\s*\(|\[Parameters\]", re.I)


def looks_like_tableau(expression: str) -> bool:
    """True when the formula uses Tableau-only syntax (so the engine, not the simple translator, owns it)."""
    return bool(SIGNAL.search(expression or ""))


# ------------------------------------------------------------------ tokens
_TOKEN = re.compile(r"""\s*(?:
    (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")|
    (?P<num>\d+(?:\.\d+)?)|
    (?P<field>\[[^\]]+\])|
    (?P<op><=|>=|<>|!=|==|=|<|>|\+|-|\*|/|%|\^|\(|\)|,|:|\{|\}|\.)|
    (?P<word>[A-Za-z_][A-Za-z_0-9]*)
)""", re.X)
_KEYWORDS = {"IF", "THEN", "ELSEIF", "ELSE", "END", "CASE", "WHEN", "AND", "OR", "NOT",
             "TRUE", "FALSE", "NULL", "FIXED", "INCLUDE", "EXCLUDE"}


def _tokens(text: str) -> list[tuple[str, str]]:
    out, pos, text = [], 0, text.strip()
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            raise Unsupported(f"Cannot read the formula near '{text[pos:pos + 20]}'.")
        pos = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "word" and val.upper() in _KEYWORDS:
            kind, val = "kw", val.upper()
        out.append((kind, val))
    return out


# ------------------------------------------------------------------ parser
class _P:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        return self.t[self.i + k] if self.i + k < len(self.t) else ("eof", "")

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def eat(self, kind, val=None):
        k, v = self.peek()
        if k == kind and (val is None or v == val):
            self.i += 1
            return True
        return False

    def need(self, kind, val=None):
        if not self.eat(kind, val):
            raise Unsupported(f"Expected '{val or kind}' but found '{self.peek()[1] or 'end of formula'}'.")

    def parse(self):
        node = self.or_()
        if self.peek()[0] != "eof":
            raise Unsupported(f"Unexpected '{self.peek()[1]}' in the formula.")
        return node

    def or_(self):
        n = self.and_()
        while self.eat("kw", "OR"):
            n = ("bin", "OR", n, self.and_())
        return n

    def and_(self):
        n = self.not_()
        while self.eat("kw", "AND"):
            n = ("bin", "AND", n, self.not_())
        return n

    def not_(self):
        if self.eat("kw", "NOT"):
            return ("un", "NOT", self.not_())
        return self.cmp()

    def cmp(self):
        n = self.add()
        k, v = self.peek()
        if k == "op" and v in ("=", "==", "!=", "<>", "<", "<=", ">", ">="):
            self.take()
            return ("bin", {"==": "=", "!=": "<>"}.get(v, v), n, self.add())
        return n

    def add(self):
        n = self.mul()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            n = ("bin", op, n, self.mul())
        return n

    def mul(self):
        n = self.unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/", "%"):
            op = self.take()[1]
            n = ("bin", op, n, self.unary())
        return n

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return ("un", "-", self.unary())
        if self.peek() == ("op", "+"):
            self.take()
            return self.unary()
        return self.power()

    def power(self):
        base = self.primary()
        if self.peek() == ("op", "^"):          # right-associative, binds tighter than * / %
            self.take()
            return ("bin", "^", base, self.unary())
        return base

    def primary(self):
        k, v = self.take()
        if k == "num":
            return ("num", Decimal(v))
        if k == "str":
            return ("str", re.sub(r"\\(.)", r"\1", v[1:-1]))
        if k == "kw" and v in ("TRUE", "FALSE"):
            return ("bool", v == "TRUE")
        if k == "kw" and v == "NULL":
            return ("null",)
        if k == "field":
            name = v[1:-1]
            if name.lower() == "parameters" and self.peek() == ("op", "."):
                self.take()
                k2, v2 = self.take()
                if k2 != "field":
                    raise Unsupported("Expected a parameter name after [Parameters].")
                return ("param", v2[1:-1])
            return ("field", name)
        if k == "op" and v == "(":
            n = self.or_()
            self.need("op", ")")
            return n
        if k == "op" and v == "{":
            return self.lod()
        if k == "kw" and v == "IF":
            return self.if_()
        if k == "kw" and v == "CASE":
            return self.case_()
        if k == "word":
            if self.peek() != ("op", "("):
                raise Unsupported(f"Unknown name '{v}' in the formula.")
            self.take()
            args = []
            if not self.eat("op", ")"):
                args.append(self.or_())
                while self.eat("op", ","):
                    args.append(self.or_())
                self.need("op", ")")
            return ("call", v.upper(), args)
        raise Unsupported(f"Unexpected '{v or 'end of formula'}' in the formula.")

    def if_(self):
        branches = []
        cond = self.or_()
        self.need("kw", "THEN")
        branches.append((cond, self.or_()))
        other = None
        while True:
            if self.eat("kw", "ELSEIF"):
                c = self.or_()
                self.need("kw", "THEN")
                branches.append((c, self.or_()))
            elif self.eat("kw", "ELSE"):
                other = self.or_()
                self.need("kw", "END")
                break
            else:
                self.need("kw", "END")
                break
        return ("if", branches, other)

    def case_(self):
        subject = self.or_()
        whens = []
        other = None
        while self.eat("kw", "WHEN"):
            val = self.or_()
            self.need("kw", "THEN")
            whens.append((val, self.or_()))
        if self.eat("kw", "ELSE"):
            other = self.or_()
        self.need("kw", "END")
        if not whens:
            raise Unsupported("CASE needs at least one WHEN.")
        return ("case", subject, whens, other)

    def lod(self):
        kind, dims = "FIXED", []
        if self.peek()[0] == "kw" and self.peek()[1] in ("FIXED", "INCLUDE", "EXCLUDE"):
            kind = self.take()[1]
            while self.peek()[0] == "field":
                dims.append(self.take()[1][1:-1])
                if not self.eat("op", ","):
                    break
            self.need("op", ":")
        inner = self.or_()
        self.need("op", "}")
        return ("lod", kind, dims, inner)


def parse(expression: str):
    return _P(_tokens(expression)).parse()


# ------------------------------------------------------------------ analysis
def _walk(node):
    yield node
    t = node[0]
    if t == "bin":
        yield from _walk(node[2]); yield from _walk(node[3])
    elif t == "un":
        yield from _walk(node[2])
    elif t == "call":
        for a in node[2]:
            yield from _walk(a)
    elif t == "if":
        for c, r in node[1]:
            yield from _walk(c); yield from _walk(r)
        if node[2] is not None:
            yield from _walk(node[2])
    elif t == "case":
        yield from _walk(node[1])
        for c, r in node[2]:
            yield from _walk(c); yield from _walk(r)
        if node[3] is not None:
            yield from _walk(node[3])
    elif t == "lod":
        yield from _walk(node[3])


def _fields(node) -> list[str]:
    return [n[1] for n in _walk(node) if n[0] == "field"]


def _check_supported(node) -> None:
    for n in _walk(node):
        if n[0] == "call":
            name = n[1]
            if TABLE_CALCS.match(name):
                raise Unsupported(f"{name} is a table calculation: its result depends on the worksheet's "
                                  "layout (partitioning and direction), so it cannot be checked at KPI level.")
            if name not in AGG_FUNCS and name not in SCALAR_FUNCS:
                raise Unsupported(f"Function {name}() is not supported yet.")
        if n[0] == "param":
            raise Unsupported(f"Parameter [{n[1]}] was not found, so its value could not be substituted.")


def ty(node) -> str:
    """'const' | 'row' (one value per row) | 'agg' (one value for the whole filtered set)."""
    t = node[0]
    if t in ("num", "str", "bool", "null"):
        return "const"
    if t == "field":
        return "row"
    if t == "lod":
        inner = ty(node[3])
        if inner != "agg":
            raise Unsupported("A LOD expression must contain an aggregate, e.g. { FIXED [Region] : SUM([Sales]) }.")
        if node[1] in _VIEW_LODS:
            raise Unsupported(f"{node[1]} LOD without an outer aggregate: its result depends on the worksheet's "
                              "dimensions. Wrap it in SUM / AVG / MIN / MAX / COUNT / MEDIAN to define the KPI.")
        return "row"
    if t == "call" and node[1] in ("MIN", "MAX") and len(node[2]) == 2:       # MIN(a, b): scalar, not an aggregate
        kinds = {ty(k) for k in node[2]}
        if "row" in kinds and "agg" in kinds:
            raise Unsupported("The formula mixes aggregated and row-level values. Wrap the row-level part "
                              "(including any LOD) in SUM / AVG / MIN / MAX.")
        return "row" if "row" in kinds else "agg" if "agg" in kinds else "const"
    if t == "call" and node[1] in AGG_FUNCS:
        if len(node[2]) != 1:
            raise Unsupported(f"{node[1]}() takes exactly one argument.")
        a0 = node[2][0]
        if a0[0] == "lod" and a0[1] in _VIEW_LODS:
            if ty(a0[3]) != "agg":
                raise Unsupported("A LOD expression must contain an aggregate, e.g. "
                                  "{ INCLUDE [Region] : SUM([Sales]) }.")
            if node[1] == "COUNTD":
                raise Unsupported("COUNTD of an INCLUDE / EXCLUDE LOD is not supported.")
            if not a0[2] and node[1] == "COUNT":
                pass
            return "agg"
        if ty(node[2][0]) == "agg":
            raise Unsupported(f"{node[1]}() of an aggregate is not valid.")
        return "agg"
    kids = _children(node)
    kinds = {ty(k) for k in kids}
    if "row" in kinds and "agg" in kinds:
        raise Unsupported("The formula mixes aggregated and row-level values. Wrap the row-level part "
                          "(including any LOD) in SUM / AVG / MIN / MAX.")
    return "row" if "row" in kinds else "agg" if "agg" in kinds else "const"


def _children(node):
    t = node[0]
    if t == "bin":
        return [node[2], node[3]]
    if t == "un":
        return [node[2]]
    if t == "call":
        return list(node[2])
    if t == "if":
        out = [x for c, r in node[1] for x in (c, r)]
        return out + ([node[2]] if node[2] is not None else [])
    if t == "case":
        out = [node[1]] + [x for c, r in node[2] for x in (c, r)]
        return out + ([node[3]] if node[3] is not None else [])
    return []


# ------------------------------------------------------------------ table resolution
def _resolve_table(node, tables: dict[str, pd.DataFrame], index) -> str:
    names = set(_fields(node))
    found: set[str] = set()
    for c in names:
        hits = (index or {}).get(c.lower(), [])
        if not hits:
            raise Unsupported(f"Column [{c}] was not found in the extracted source tables.")
        if len(hits) > 1:
            raise Unsupported(f"Column [{c}] exists in several tables; table cannot be resolved.")
        found.add(hits[0][0])
    if not found:
        raise Unsupported("The formula uses no column of the source tables.")
    if len(found) != 1:
        raise Unsupported("Expression spans several tables (cross-table measures not supported).")
    return found.pop()


def _real(index, table: str, name: str) -> str:
    hit = next((c for t, c in (index or {}).get(name.lower(), []) if t == table), None)
    if hit is None:
        raise Unsupported(f"Column [{name}] was not found in table '{table}'.")
    return hit


# ------------------------------------------------------------------ DAX
class _Gen:
    def __init__(self, table: str, tables, index):
        self.t, self.tables, self.index = table, tables, index
        self.n = 0
        self.notes: list[str] = []
        self.has_iter = self.has_lod = False

    def col(self, name: str) -> str:
        return dax_col(self.t, _real(self.index, self.t, name))

    def is_str(self, node) -> bool:
        t = node[0]
        if t == "str":
            return True
        if t == "field":
            return not is_num(self.tables[self.t], _real(self.index, self.t, node[1]))
        if t == "call":
            return node[1] in ("UPPER", "LOWER")
        if t == "if":
            return any(self.is_str(r) for _, r in node[1])
        if t == "case":
            return any(self.is_str(r) for _, r in node[2])
        return False

    def var(self):
        self.n += 1
        return f"_v{self.n}"

    def guarded(self, left: str, right: str, expr_fn, skip_l=False, skip_r=False, otherwise="BLANK()"):
        """VAR-based null guard: Tableau gives null if either side is null, DAX would treat blank as 0."""
        lv, rv = self.var(), self.var()
        conds = []
        if not skip_l:
            conds.append(f"ISBLANK({lv})")
        if not skip_r:
            conds.append(f"ISBLANK({rv})")
        if not conds:
            return expr_fn(left, right)
        return (f"(VAR {lv} = {left} VAR {rv} = {right} RETURN "
                f"IF({' || '.join(conds)}, {otherwise}, {expr_fn(lv, rv)}))")

    def g(self, node) -> str:
        t = node[0]
        if t == "num":
            return str(node[1])
        if t == "str":
            return '"' + node[1].replace('"', '""') + '"'
        if t == "bool":
            return "TRUE()" if node[1] else "FALSE()"
        if t == "null":
            return "BLANK()"
        if t == "field":
            return self.col(node[1])
        if t == "un":
            return f"-({self.g(node[2])})" if node[1] == "-" else f"NOT({self.g(node[2])})"
        if t == "bin":
            return self.bin(node)
        if t == "if":
            out = self.g(node[2]) if node[2] is not None else "BLANK()"
            for c, r in reversed(node[1]):
                out = f"IF({self.g(c)}, {self.g(r)}, {out})"
            return out
        if t == "case":
            out = self.g(node[3]) if node[3] is not None else "BLANK()"
            for val, res in reversed(node[2]):
                out = f"IF({self.eq(node[1], val)}, {self.g(res)}, {out})"
            return out
        if t == "lod":
            return self.lod(node)
        if t == "call":
            return self.call(node)
        raise Unsupported("Unsupported formula element.")

    def eq(self, a, b) -> str:
        la, lb = self.g(a), self.g(b)
        if self.is_str(a) or self.is_str(b):
            return self.guarded(la, lb, lambda x, y: f"EXACT({x}, {y})", otherwise="FALSE()")
        return self.guarded(la, lb, lambda x, y: f"{x} = {y}", otherwise="FALSE()")

    def bin(self, node) -> str:
        op, a, b = node[1], node[2], node[3]
        if op in ("AND", "OR"):
            return f"({self.g(a)} {'&&' if op == 'AND' else '||'} {self.g(b)})"
        la, lb = self.g(a), self.g(b)
        lit_a, lit_b = a[0] == "num", b[0] == "num"
        if op in ("=", "<>"):
            core = self.eq(a, b)
            return core if op == "=" else f"NOT({core})"
        if op in ("<", "<=", ">", ">="):
            if self.is_str(a) or self.is_str(b):
                raise Unsupported("Ordering comparison of text is not supported yet.")
            return self.guarded(la, lb, lambda x, y: f"{x} {op} {y}", lit_a, lit_b, "FALSE()")
        if op == "*":
            return f"({la} * {lb})"
        if op == "/":
            return f"DIVIDE({la}, {lb})"
        if op in ("+", "-"):
            return self.guarded(la, lb, lambda x, y: f"{x} {op} {y}", lit_a, lit_b)
        if op == "%":      # Tableau: remainder with the sign of the dividend; zero divisor = null
            lv, rv = self.var(), self.var()
            return (f"(VAR {lv} = {la} VAR {rv} = {lb} RETURN "
                    f"IF(ISBLANK({lv}) || ISBLANK({rv}) || {rv} = 0, BLANK(), {lv} - {rv} * TRUNC({lv} / {rv})))")
        if op == "^":      # a negative base with a fractional exponent is null in Tableau, an error in DAX
            return self.guarded(la, lb, lambda x, y: f"IFERROR(POWER({x}, {y}), BLANK())")
        raise Unsupported(f"Operator '{op}' is not supported.")

    def call(self, node) -> str:
        n, args = node[1], node[2]
        if n in AGG_FUNCS and not (n in ("MIN", "MAX") and len(args) == 2):
            return self.agg(n, args[0])          # before the arguments are generated: a view LOD is not a FIXED LOD
        a = [self.g(x) for x in args]
        need = {"ZN": 1, "IFNULL": 2, "ISNULL": 1, "IIF": (3, 4), "ABS": 1, "ROUND": (1, 2), "UPPER": 1,
                "LOWER": 1, "LEN": 1, "CONTAINS": 2, "STARTSWITH": 2, "ENDSWITH": 2, "SQRT": 1, "EXP": 1,
                "LN": 1, "LOG": (1, 2), "POWER": 2, "FLOOR": 1, "CEILING": 1, "SIGN": 1, "LEFT": 2, "RIGHT": 2,
                "TRIM": 1, "MIN": 2, "MAX": 2, "YEAR": 1, "MONTH": 1, "DAY": 1, "QUARTER": 1, "DATEPART": 2,
                "DATEDIFF": 3}[n]
        ok = len(args) in need if isinstance(need, tuple) else len(args) == need
        if not ok:
            raise Unsupported(f"{n}() has the wrong number of arguments.")
        if n == "ZN":
            return f"COALESCE({a[0]}, 0)"
        if n == "IFNULL":
            return f"COALESCE({a[0]}, {a[1]})"
        if n == "ISNULL":
            return f"ISBLANK({a[0]})"
        if n == "IIF":
            if len(args) == 4:
                raise Unsupported("IIF with an 'unknown' branch is not supported yet.")
            return f"IF({a[0]}, {a[1]}, {a[2]})"
        if n == "ABS":
            return f"ABS({a[0]})"
        if n == "ROUND":
            return f"ROUND({a[0]}, {a[1] if len(a) > 1 else 0})"
        if n in ("UPPER", "LOWER", "LEN"):
            return f"{n}({a[0]})"
        if n in ("MIN", "MAX"):             # two-argument form: null if either side is null
            return self.guarded(a[0], a[1], lambda x, y: f"{n}({x}, {y})")
        if n in ("SQRT", "EXP", "LN", "FLOOR", "CEILING", "SIGN", "LOG", "TRIM"):
            v = self.var()
            body = {"SQRT": f"IFERROR(SQRT({v}), BLANK())", "EXP": f"IFERROR(EXP({v}), BLANK())",
                    "LN": f"IFERROR(LN({v}), BLANK())", "FLOOR": f"INT({v})", "CEILING": f"-INT(-{v})",
                    "SIGN": f"SIGN({v})", "TRIM": f"TRIM({v})",
                    "LOG": (f"IFERROR(LOG({v}, {a[1]}), BLANK())" if len(a) > 1 else f"IFERROR(LOG10({v}), BLANK())")}[n]
            return f"(VAR {v} = {a[0]} RETURN IF(ISBLANK({v}), BLANK(), {body}))"
        if n in ("YEAR", "MONTH", "DAY", "QUARTER"):
            v = self.var()
            return f"(VAR {v} = {a[0]} RETURN IF(ISBLANK({v}), BLANK(), {n}({v})))"
        if n in ("DATEPART", "DATEDIFF"):
            part = args[0][1].lower() if args[0][0] == "str" else None
            if part not in _DATE_PARTS or (n == "DATEDIFF" and part == "weekday"):
                raise Unsupported(f"{n}() date part must be a literal 'year', 'quarter', 'month', 'day'"
                                  f"{' or weekday' if n == 'DATEPART' else ''}.")
            if n == "DATEPART":
                v = self.var()
                inner = (f"WEEKDAY({v}, 1)" if part == "weekday" else f"{part.upper()}({v})")
                return f"(VAR {v} = {a[1]} RETURN IF(ISBLANK({v}), BLANK(), {inner}))"
            return self.guarded(a[1], a[2], lambda x, y: f"DATEDIFF({x}, {y}, {part.upper()})")
        if n == "POWER":
            return self.guarded(a[0], a[1], lambda x, y: f"IFERROR(POWER({x}, {y}), BLANK())")
        if n in ("LEFT", "RIGHT"):
            return self.guarded(a[0], a[1], lambda x, y: f"{n}({x}, {y})")
        if n == "CONTAINS":
            return f"(FIND({a[1]}, {a[0]}, 1, 0) > 0)"
        if n == "STARTSWITH":
            return f"EXACT(LEFT({a[0]}, LEN({a[1]})), {a[1]})"
        return f"EXACT(RIGHT({a[0]}, LEN({a[1]})), {a[1]})"

    def agg(self, fn: str, arg) -> str:
        tbl = dax_table(self.t)
        if arg[0] == "field":
            real = _real(self.index, self.t, arg[1])
            c = dax_col(self.t, real)
            numeric = is_num(self.tables[self.t], real)
            if fn in ("SUM", "AVG", "MIN", "MAX", "MEDIAN") and not numeric:
                raise Unsupported(f"{fn} on non-numeric column [{real}] is not supported.")
            return {"SUM": f"SUM({c})", "AVG": f"AVERAGE({c})", "MIN": f"MIN({c})", "MAX": f"MAX({c})",
                    "MEDIAN": f"MEDIAN({c})", "COUNTD": f"DISTINCTCOUNTNOBLANK({c})",
                    "COUNT": f"COUNT({c})" if numeric else f"COUNTA({c})"}[fn]
        if arg[0] == "lod" and arg[1] in _VIEW_LODS:
            return self.view_lod(fn, arg)
        if arg[0] == "lod" and arg[1] == "FIXED" and fn in _FIXED_GROUP_AGGS:
            return self.fixed_group_agg(fn, arg)
        if arg[0] == "lod" and arg[1] == "FIXED" and fn in ("SUM", "COUNT", "MEDIAN"):
            self.notes.append(f"{fn} over a FIXED LOD is computed per row here; confirm the number against Tableau "
                              "(AVG / MIN / MAX over a FIXED LOD were confirmed to use one value per group).")
        if fn == "COUNTD":     # distinct non-null values of the expression, one row of the table at a time
            self.has_iter = True
            return (f"COUNTROWS(FILTER(DISTINCT(SELECTCOLUMNS({tbl}, \"v\", {self.g(arg)})), "
                    f"NOT(ISBLANK([v]))))")
        self.has_iter = True
        return f"{ {'SUM': 'SUMX', 'AVG': 'AVERAGEX', 'MIN': 'MINX', 'MAX': 'MAXX', 'COUNT': 'COUNTX', 'MEDIAN': 'MEDIANX'}[fn] }({tbl}, {self.g(arg)})"

    def view_lod(self, fn: str, node) -> str:
        """AGG({INCLUDE|EXCLUDE ...: inner}) at the KPI level (the view has no dimensions of its own).
        INCLUDE [d]: one inner value per group of d inside the current filters, then the outer aggregate over the groups.
        EXCLUDE [d]: nothing left to remove, so it is the inner aggregate over the whole filtered set."""
        _, kind, dims, inner = node
        self.has_lod = True
        real = [_real(self.index, self.t, d) for d in dims]
        inner_dax = self.g(inner)
        if kind == "EXCLUDE" or not real:
            if fn == "COUNT":
                return f"IF(ISBLANK({inner_dax}), 0, 1)"
            self.notes.append(f"{kind} LOD at KPI level: the view has no dimension to {'add' if kind == 'INCLUDE' else 'remove'}, "
                              "so it equals the inner aggregate over the filtered rows (filters apply, unlike FIXED).")
            return inner_dax
        tbl = dax_table(self.t)
        cols = ", ".join(dax_col(self.t, c) for c in real)
        self.has_iter = True
        self.notes.append(f"INCLUDE LOD at KPI level: one value per {', '.join(real)} inside the current filters "
                          f"(SUMMARIZE), then {fn} over those groups.")
        iterator = {"SUM": "SUMX", "AVG": "AVERAGEX", "MIN": "MINX", "MAX": "MAXX", "COUNT": "COUNTX",
                    "MEDIAN": "MEDIANX"}[fn]
        return f"{iterator}(SUMMARIZE({tbl}, {cols}), CALCULATE({inner_dax}))"

    def fixed_group_agg(self, fn: str, node) -> str:
        """AVG / MIN / MAX of {FIXED dims : agg}: Tableau uses one value per FIXED group (checked in Tableau
        Desktop: AVG({FIXED [Region]: SUM([Sales])}) is the plain average of the region totals)."""
        _, _, dims, inner = node
        self.has_lod = True
        real = [_real(self.index, self.t, d) for d in dims if d.lower() in self.index]
        if len(real) != len(dims):
            raise Unsupported("A LOD dimension is not a column of the source table.")
        inner_dax = self.g(inner)
        tbl = dax_table(self.t)
        self.has_iter = True
        self.notes.append("FIXED LOD under an outer aggregate: one value per FIXED group over the whole table "
                          "(slicers and dimension filters do not apply), then the outer aggregate over those groups.")
        iterator = {"AVG": "AVERAGEX", "MIN": "MINX", "MAX": "MAXX"}[fn]
        if not real:
            return f"CALCULATE({inner_dax}, ALL({tbl}))"
        keep = ", ".join(dax_col(self.t, c) for c in real)
        return f"{iterator}(SUMMARIZE(ALL({tbl}), {keep}), CALCULATE({inner_dax}, ALLEXCEPT({tbl}, {keep})))"

    def lod(self, node) -> str:
        _, kind, dims, inner = node
        if kind in _VIEW_LODS:
            raise Unsupported(f"{kind} LOD without an outer aggregate.")
        self.has_lod = True
        real = [_real(self.index, self.t, d) for d in dims if d.lower() in self.index]
        if len(real) != len(dims):
            raise Unsupported("A LOD dimension is not a column of the source table.")
        inner_dax = self.g(inner)
        tbl = dax_table(self.t)
        keep = ", ".join(dax_col(self.t, c) for c in real)
        self.notes.append("FIXED LOD: ALLEXCEPT clears slicers and filters like Tableau's FIXED does; "
                          "its value is per row, so the outer aggregate decides the result.")
        return f"CALCULATE({inner_dax}, ALLEXCEPT({tbl}, {keep}))" if real else f"CALCULATE({inner_dax}, ALL({tbl}))"


# ------------------------------------------------------------------ source-row evaluation
_NA = np.nan
_FIXED_GROUP_AGGS = ("AVG", "MIN", "MAX")


def _dec(v) -> Optional[Decimal]:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return Decimal(str(v))


def _fl(v):
    return float(v) if isinstance(v, Decimal) else v


class _Ctx:
    def __init__(self, df: pd.DataFrame, full: Optional[pd.DataFrame], table: str, index):
        self.df, self.full, self.table, self.index = df, full, table, index

    def real(self, name: str) -> str:
        return _real(self.index, self.table, name)

    def sub(self, df):
        return _Ctx(df, self.full, self.table, self.index)


def _series(v, idx):
    if isinstance(v, pd.Series):
        return v
    return pd.Series([_fl(v)] * len(idx), index=idx, dtype=object if isinstance(v, str) or v is None else None)


def _truth(v, idx) -> pd.Series:
    s = _series(v, idx)
    return s.map(lambda x: bool(x) if x is not None and not (isinstance(x, float) and np.isnan(x)) else False)


def _row(node, c: _Ctx):
    """Row-level value: a Series over c.df (or a python scalar for constants)."""
    t = node[0]
    idx = c.df.index
    if t == "num":
        return float(node[1])
    if t in ("str", "bool"):
        return node[1]
    if t == "null":
        return None
    if t == "field":
        return c.df[c.real(node[1])]
    if t == "un":
        v = _row(node[2], c)
        if node[1] == "-":
            return -_series(v, idx) if not isinstance(v, (int, float)) else -v
        return ~_truth(v, idx)
    if t == "bin":
        return _bin(node, c)
    if t == "if":
        res = _series(_row(node[2], c) if node[2] is not None else None, idx).astype(object)
        for cond, r in reversed(node[1]):
            m = _truth(_row(cond, c), idx)
            res = _series(_row(r, c), idx).astype(object).where(m, res)
        return res.map(lambda x: _NA if x is None else x)
    if t == "case":
        subj = _series(_row(node[1], c), idx)
        res = _series(_row(node[3], c) if node[3] is not None else None, idx).astype(object)
        for val, r in reversed(node[2]):
            m = _equal(subj, _series(_row(val, c), idx))
            res = _series(_row(r, c), idx).astype(object).where(m, res)
        return res.map(lambda x: _NA if x is None else x)
    if t == "lod":
        return _lod_row(node, c)
    if t == "call":
        return _call(node, c)
    raise Unsupported("Unsupported formula element.")


def _equal(a: pd.Series, b: pd.Series) -> pd.Series:
    out = []
    for x, y in zip(a.tolist(), b.tolist()):
        xn = x is None or (isinstance(x, float) and np.isnan(x))
        yn = y is None or (isinstance(y, float) and np.isnan(y))
        out.append(False if (xn or yn) else x == y)
    return pd.Series(out, index=a.index, dtype=bool)


def _isnull(s: pd.Series) -> pd.Series:
    return s.map(lambda x: x is None or (isinstance(x, float) and np.isnan(x)))


def _num(v, idx) -> pd.Series:
    return pd.to_numeric(_series(v, idx), errors="coerce").astype(float)


def _bin(node, c: _Ctx):
    op, idx = node[1], c.df.index
    a, b = _row(node[2], c), _row(node[3], c)
    if op in ("AND", "OR"):
        x, y = _truth(a, idx), _truth(b, idx)
        return (x & y) if op == "AND" else (x | y)
    if op in ("=", "<>"):
        e = _equal(_series(a, idx), _series(b, idx))
        if op == "=":
            return e
        nul = _isnull(_series(a, idx)) | _isnull(_series(b, idx))
        return (~e) & (~nul)
    x, y = _num(a, idx), _num(b, idx)
    if op in ("<", "<=", ">", ">="):
        r = {"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y}[op]
        return r & x.notna() & y.notna()
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if op == "/":
        with np.errstate(divide="ignore", invalid="ignore"):
            r = x / y
        return r.where(y != 0, _NA).replace([np.inf, -np.inf], _NA)
    if op == "%":
        with np.errstate(divide="ignore", invalid="ignore"):
            r = pd.Series(np.fmod(x.to_numpy(), y.to_numpy()), index=x.index)     # sign of the dividend
        return r.where((y != 0) & x.notna() & y.notna(), _NA)
    if op == "^":
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            r = pd.Series(np.power(x.to_numpy(), y.to_numpy()), index=x.index)    # negative ** fraction -> nan
        return r.where(x.notna() & y.notna(), _NA).replace([np.inf, -np.inf], _NA)
    raise Unsupported(f"Operator '{op}' is not supported.")


def _as_dates(v, idx) -> pd.Series:
    return pd.to_datetime(_series(v, idx), errors="coerce")


def _date_fn(n, args, vals, idx):
    if n in ("YEAR", "MONTH", "DAY", "QUARTER"):
        d = _as_dates(vals[0], idx)
        r = {"YEAR": d.dt.year, "MONTH": d.dt.month, "DAY": d.dt.day, "QUARTER": d.dt.quarter}[n]
        return r.astype(float)
    part = args[0][1].lower() if args[0][0] == "str" else None
    if part not in _DATE_PARTS or (n == "DATEDIFF" and part == "weekday"):
        raise Unsupported(f"{n}() date part must be a literal 'year', 'quarter', 'month', 'day'"
                          f"{' or weekday' if n == 'DATEPART' else ''}.")
    if n == "DATEPART":
        d = _as_dates(vals[1], idx)
        if part == "weekday":
            return ((d.dt.dayofweek + 1) % 7 + 1).astype(float)          # Sunday = 1, like Tableau and DAX WEEKDAY(x, 1)
        return {"year": d.dt.year, "quarter": d.dt.quarter, "month": d.dt.month, "day": d.dt.day}[part].astype(float)
    a, b = _as_dates(vals[1], idx), _as_dates(vals[2], idx)
    if part == "day":
        r = (b.dt.normalize() - a.dt.normalize()).dt.days
    elif part == "year":
        r = b.dt.year - a.dt.year
    elif part == "quarter":
        r = (b.dt.year * 4 + b.dt.quarter) - (a.dt.year * 4 + a.dt.quarter)
    else:
        r = (b.dt.year * 12 + b.dt.month) - (a.dt.year * 12 + a.dt.month)
    return r.astype(float)


def _round_half_away(v: float, n: int) -> float:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return _NA
    q = Decimal(1).scaleb(-n)
    return float(Decimal(str(v)).quantize(q, rounding=ROUND_HALF_UP))


def _call(node, c: _Ctx):
    n, args, idx = node[1], node[2], c.df.index
    if n in AGG_FUNCS and not (n in ("MIN", "MAX") and len(args) == 2):
        raise Unsupported("Aggregate used where a row-level value is expected.")
    vals = [_row(a, c) for a in args]
    if n in ("MIN", "MAX"):
        x, y = _num(vals[0], idx), _num(vals[1], idx)
        r = np.minimum(x, y) if n == "MIN" else np.maximum(x, y)
        return r.where(x.notna() & y.notna(), _NA)
    if n in ("SQRT", "EXP", "LN", "LOG", "POWER", "FLOOR", "CEILING", "SIGN"):
        x = _num(vals[0], idx)
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            if n == "SQRT":
                r = np.sqrt(x.where(x >= 0, _NA))
            elif n == "EXP":
                r = np.exp(x)
            elif n == "LN":
                r = np.log(x.where(x > 0, _NA))
            elif n == "LOG":
                base = float(_fl(vals[1])) if len(vals) > 1 else 10.0
                r = np.log(x.where(x > 0, _NA)) / np.log(base)
            elif n == "POWER":
                y = _num(vals[1], idx)
                r = pd.Series(np.power(x.to_numpy(), y.to_numpy()), index=idx).where(y.notna())
            elif n == "FLOOR":
                r = np.floor(x)
            elif n == "CEILING":
                r = np.ceil(x)
            else:
                r = np.sign(x)
        return pd.Series(r, index=idx).replace([np.inf, -np.inf], _NA)
    if n in ("YEAR", "MONTH", "DAY", "QUARTER", "DATEPART", "DATEDIFF"):
        return _date_fn(n, args, vals, idx)
    if n in ("LEFT", "RIGHT"):
        s0, k = _series(vals[0], idx), _num(vals[1], idx)
        return pd.Series([(x[:int(m)] if n == "LEFT" else (x[len(x) - int(m):] if int(m) > 0 else ""))
                          if isinstance(x, str) and not np.isnan(m) and m >= 0 else _NA
                          for x, m in zip(s0.tolist(), k.tolist())], index=idx)
    if n == "TRIM":
        return _series(vals[0], idx).map(lambda x: x.strip(" ") if isinstance(x, str) else _NA)
    if n == "ZN":
        s = _series(vals[0], idx)
        return s.where(~_isnull(s), 0.0)
    if n == "IFNULL":
        s, d = _series(vals[0], idx).astype(object), _series(vals[1], idx).astype(object)
        return s.where(~_isnull(s), d)
    if n == "ISNULL":
        return _isnull(_series(vals[0], idx))
    if n == "IIF":
        m = _truth(vals[0], idx)
        return _series(vals[1], idx).astype(object).where(m, _series(vals[2], idx).astype(object))
    if n == "ABS":
        return _num(vals[0], idx).abs()
    if n == "ROUND":
        digits = int(_fl(vals[1])) if len(vals) > 1 else 0
        return _num(vals[0], idx).map(lambda v: _round_half_away(v, digits))
    s = _series(vals[0], idx)
    if n == "UPPER":
        return s.map(lambda x: x.upper() if isinstance(x, str) else _NA)
    if n == "LOWER":
        return s.map(lambda x: x.lower() if isinstance(x, str) else _NA)
    if n == "LEN":
        return s.map(lambda x: float(len(x)) if isinstance(x, str) else _NA)
    p = _series(vals[1], idx)
    fn = {"CONTAINS": lambda x, y: y in x, "STARTSWITH": lambda x, y: x.startswith(y),
          "ENDSWITH": lambda x, y: x.endswith(y)}[n]
    return pd.Series([fn(x, y) if isinstance(x, str) and isinstance(y, str) else False
                      for x, y in zip(s.tolist(), p.tolist())], index=idx, dtype=bool)


def _lod_row(node, c: _Ctx):
    """FIXED: computed on the FULL table (filters on dimensions do not apply), value attached to every row."""
    _, kind, dims, inner = node
    if c.full is None:
        raise Unsupported("A LOD expression needs the full source table, which is not available here.")
    full = c.full
    real = [c.real(d) for d in dims]
    fctx = _Ctx(full, full, c.table, c.index)
    if not real:
        v = _dec_float(_agg_value(inner, fctx))
        return pd.Series([v] * len(c.df), index=c.df.index, dtype=float)
    grp = full.groupby(real, dropna=False, sort=False)
    vals = {}
    for key, g in grp:
        vals[key if isinstance(key, tuple) else (key,)] = _dec_float(_agg_value(inner, fctx.sub(g)))
    keys = [tuple(r) for r in c.df[real].itertuples(index=False, name=None)]
    return pd.Series([_lookup(vals, k) for k in keys], index=c.df.index, dtype=float)


def _fixed_group_values(node, c: _Ctx) -> list:
    """One value per FIXED group, over the whole table (dimension filters do not apply)."""
    _, _, dims, inner = node
    if c.full is None:
        raise Unsupported("A LOD expression needs the full source table, which is not available here.")
    full = c.full
    fctx = _Ctx(full, full, c.table, c.index)
    real = [c.real(d) for d in dims]
    if not real:
        return [_dec_float(_agg_value(inner, fctx))]
    return [_dec_float(_agg_value(inner, fctx.sub(g))) for _, g in full.groupby(real, dropna=False, sort=False)]


def _lookup(vals, key):
    if key in vals:
        return vals[key]
    for k, v in vals.items():       # NaN keys never compare equal; match them structurally
        if len(k) == len(key) and all((a == b) or (pd.isna(a) and pd.isna(b)) for a, b in zip(k, key)):
            return v
    return _NA


def _dec_float(v) -> float:
    return _NA if v is None else float(v)


def _agg_value(node, c: _Ctx) -> Optional[Decimal]:
    """Scalar value of an 'agg' or 'const' node over c.df."""
    t = node[0]
    if t == "num":
        return node[1]
    if t == "call" and node[1] in AGG_FUNCS and not (node[1] in ("MIN", "MAX") and len(node[2]) == 2):
        fn = node[1]
        a0 = node[2][0]
        if a0[0] == "lod" and a0[1] in _VIEW_LODS:
            return _view_lod_value(fn, a0, c)
        if a0[0] == "lod" and a0[1] == "FIXED" and fn in _FIXED_GROUP_AGGS:
            vals = pd.Series(_fixed_group_values(a0, c), dtype=float).dropna()
            if vals.empty:
                return None
            return _dec({"AVG": vals.mean, "MIN": vals.min, "MAX": vals.max}[fn]())
        s = _row(node[2][0], c)
        s = _series(s, c.df.index)
        if fn == "COUNT":
            return Decimal(int(s.map(lambda x: not (x is None or (isinstance(x, float) and np.isnan(x)))).sum()))
        if fn == "COUNTD":
            return Decimal(int(s.dropna().nunique()))
        s = pd.to_numeric(s, errors="coerce")
        if s.count() == 0:
            return None
        v = {"SUM": s.sum, "AVG": s.mean, "MIN": s.min, "MAX": s.max, "MEDIAN": s.median}[fn]()
        return _dec(v)
    if t == "bin" and node[1] in ("+", "-", "*", "/", "%", "^"):
        a, b = _agg_value(node[2], c), _agg_value(node[3], c)
        if a is None or b is None:
            return None
        if node[1] == "%":
            return None if b == 0 else a % b                 # Decimal % keeps the sign of the dividend
        if node[1] == "^":
            try:
                r = float(a) ** float(b)
            except (OverflowError, ZeroDivisionError):
                return None
            return None if isinstance(r, complex) else _dec(r)
        if node[1] == "+":
            return a + b
        if node[1] == "-":
            return a - b
        if node[1] == "*":
            return a * b
        return None if b == 0 else a / b
    if t == "un" and node[1] == "-":
        v = _agg_value(node[2], c)
        return None if v is None else -v
    if t == "call":
        return _agg_scalar_fn(node, c)
    if t == "if":
        for cond, res in node[1]:
            if _agg_truth(cond, c):
                return _agg_value(res, c)
        return _agg_value(node[2], c) if node[2] is not None else None
    if t == "case":
        subj = _agg_any(node[1], c)
        for val, res in node[2]:
            if _eq_scalar(subj, _agg_any(val, c)):
                return _agg_value(res, c)
        return _agg_value(node[3], c) if node[3] is not None else None
    if t == "null":
        return None
    raise Unsupported("Unsupported aggregate formula element.")


def _view_lod_value(fn: str, node, c: _Ctx) -> Optional[Decimal]:
    """AGG({INCLUDE|EXCLUDE ... : inner}) at the KPI level. Matches the DAX: INCLUDE groups the FILTERED rows by the
    listed dimensions (null is a group of its own), EXCLUDE has no dimension left to remove."""
    _, kind, dims, inner = node
    real = [c.real(d) for d in dims]
    if kind == "EXCLUDE" or not real:
        groups = [_agg_value(inner, c)]
    else:
        groups = [_agg_value(inner, c.sub(g)) for _, g in c.df.groupby(real, dropna=False, sort=False)]
    present = [g for g in groups if g is not None]
    if fn == "COUNT":
        return Decimal(len(present))
    if not present:
        return None
    ser = pd.Series([float(g) for g in present])
    v = {"SUM": ser.sum, "AVG": ser.mean, "MIN": ser.min, "MAX": ser.max, "MEDIAN": ser.median}[fn]()
    return _dec(v)


def _agg_any(node, c):
    if node[0] == "str":
        return node[1]
    if node[0] == "bool":
        return node[1]
    return _agg_value(node, c)


def _eq_scalar(a, b) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        return a == b
    return a == b


def _agg_truth(node, c: _Ctx) -> bool:
    t = node[0]
    if t == "bool":
        return node[1]
    if t == "un" and node[1] == "NOT":
        return not _agg_truth(node[2], c)
    if t == "bin":
        op = node[1]
        if op == "AND":
            return _agg_truth(node[2], c) and _agg_truth(node[3], c)
        if op == "OR":
            return _agg_truth(node[2], c) or _agg_truth(node[3], c)
        a, b = _agg_any(node[2], c), _agg_any(node[3], c)
        if a is None or b is None:
            return False
        if op == "=":
            return a == b
        if op == "<>":
            return a != b
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    if t == "call" and node[1] == "ISNULL":
        return _agg_value(node[2][0], c) is None
    raise Unsupported("Unsupported condition on aggregates.")


def _agg_scalar_fn(node, c: _Ctx):
    n, args = node[1], node[2]
    if n == "ZN":
        v = _agg_value(args[0], c)
        return Decimal(0) if v is None else v
    if n == "IFNULL":
        v = _agg_value(args[0], c)
        return _agg_value(args[1], c) if v is None else v
    if n == "IIF":
        return _agg_value(args[1] if _agg_truth(args[0], c) else args[2], c)
    if n == "ABS":
        v = _agg_value(args[0], c)
        return None if v is None else abs(v)
    if n == "ROUND":
        v = _agg_value(args[0], c)
        if v is None:
            return None
        d = int(_agg_value(args[1], c)) if len(args) > 1 else 0
        return v.quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
    if n in ("MIN", "MAX") and len(args) == 2:
        a, b = _agg_value(args[0], c), _agg_value(args[1], c)
        return None if a is None or b is None else (min(a, b) if n == "MIN" else max(a, b))
    if n in ("SQRT", "EXP", "LN", "LOG", "POWER", "FLOOR", "CEILING", "SIGN"):
        import math
        a = _agg_value(args[0], c)
        if a is None:
            return None
        x = float(a)
        try:
            if n == "SQRT":
                r = math.sqrt(x)
            elif n == "EXP":
                r = math.exp(x)
            elif n == "LN":
                r = math.log(x)
            elif n == "LOG":
                r = math.log(x) / math.log(float(_agg_value(args[1], c))) if len(args) > 1 else math.log10(x)
            elif n == "POWER":
                b = _agg_value(args[1], c)
                if b is None:
                    return None
                r = x ** float(b)
                if isinstance(r, complex):
                    return None
            elif n == "FLOOR":
                return Decimal(math.floor(a))
            elif n == "CEILING":
                return Decimal(math.ceil(a))
            else:
                return Decimal((a > 0) - (a < 0))
        except (ValueError, OverflowError, ZeroDivisionError):
            return None
        return _dec(r)
    raise Unsupported(f"{n}() on an aggregate is not supported yet.")


# ------------------------------------------------------------------ public API
def translate_expr(expression: str, tables: dict[str, pd.DataFrame], index):
    """-> (dax, table, tier, notes). Raises Unsupported."""
    node = parse(expression)
    _check_supported(node)
    kind = ty(node)
    if kind == "const":
        raise Unsupported("The formula has no column or aggregate, so it is not a measure.")
    if kind == "row":
        has_lod = any(n[0] == "lod" for n in _walk(node))
        raise Unsupported(
            ("A LOD result with no outer aggregate: Tableau aggregates it per worksheet, so wrap it in "
             "SUM / AVG / MIN / MAX to define the KPI." if has_lod else
             "Row-level calculation (no aggregate): it becomes a calculated column, not a measure. "
             "Use it inside a SUM / AVG / COUNT formula to verify it."))
    table = _resolve_table(node, tables, index)
    gen = _Gen(table, tables, index)
    dax = " ".join(gen.g(node).split())
    tier = "lod" if gen.has_lod else "iterator" if gen.has_iter else "direct"
    return dax, table, tier, tuple(dict.fromkeys(gen.notes))


def evaluate_expr(expression: str, df: pd.DataFrame, table: str, index) -> Optional[Decimal]:
    node = parse(expression)
    _check_supported(node)
    if ty(node) != "agg":
        raise Unsupported("The formula is not an aggregate measure.")
    if len(df) == 0:
        return None
    full = getattr(index, "tables", {}).get(table)
    return _agg_value(node, _Ctx(df, full, table, index))
