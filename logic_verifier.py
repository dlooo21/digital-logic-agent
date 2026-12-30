"""Pure Python 3.12 stdlib deterministic Boolean verifier, exact Q-M minimizer, FSM checker, and Spec Assertion engine.

100% offline, zero third-party deps, zero eval()/exec() usage.
Provides:
  - Safe recursive-descent Boolean expression parser & evaluator (with recursion depth guard)
  - Exhaustive truth table generation & equivalence checking with first counterexample
  - Exact Quine-McCluskey SOP minimization (<= 6 variables) via branch-and-bound optimal cover
  - Finite-state-machine reachability / cycle / self-start graph verification
  - Independent functional spec assertion evaluator against simulator results (zero empty/truncated false PASS)
"""

from __future__ import annotations

from fractions import Fraction
import itertools
import math
import re
from typing import Any

MAX_EXHAUSTIVE_VARS = 10
MAX_SIMPLIFY_VARS = 6
MAX_EXPR_DEPTH = 48

# ---------------------------------------------------------------------------
# 1. Safe Whitelist Boolean Expression Parser (Recursive Descent, NO eval!)
# ---------------------------------------------------------------------------
_TOKEN_RE = re.compile(
    r"\s*(?:(?P<LPAREN>\()|(?P<RPAREN>\))|(?P<COMMA>,)|"
    r"(?P<NOT>[~!])|(?P<PRIME>')|"
    r"(?P<AND>[&*·])|(?P<OR>[|+])|(?P<XOR>\^|⊕)|"
    r"(?P<CONST>[01](?![A-Za-z0-9_]))|"
    r"(?P<IDENT>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)?))"
)

_FUNC_NAMES = frozenset({"NOT", "AND", "OR", "NAND", "NOR", "XOR", "XNOR"})
_RESERVED_CONST_NAMES = frozenset({"TRUE", "FALSE", "VCC", "GND", "HIGH", "LOW"})
_INFIX_KW_OPS = {"AND": "AND", "OR": "OR", "XOR": "XOR"}
_PREFIX_KW_OPS = {"NOT": "NOT"}
_VALUE_END_TOKENS = frozenset({"IDENT", "CONST", "RPAREN", "PRIME"})
_VALID_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)?$")


class ExprError(ValueError):
    """Raised when a Boolean expression has invalid syntax or disallowed tokens."""


def _tokenize_bool_expr(expr: str) -> list[tuple[str, str]]:
    s = str(expr or "").strip()
    if not s:
        raise ExprError("布尔表达式不能为空")
    if len(s) > 1024:
        raise ExprError("布尔表达式长度不能超过 1024 字符")
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(s):
        m = _TOKEN_RE.match(s, pos)
        if not m:
            raise ExprError(f"表达式在位置 {pos} 存在非法字符: {s[pos:pos+16]!r}")
        kind = m.lastgroup or ""
        val = m.group(kind)
        pos = m.end()
        prev_kind = tokens[-1][0] if tokens else ""
        if kind == "IDENT":
            up = val.upper()
            followed_by_lparen = pos < len(s) and s[pos:].lstrip().startswith("(")
            if up in ("TRUE", "VCC", "HIGH"):
                tokens.append(("CONST", "1"))
            elif up in ("FALSE", "GND", "LOW"):
                tokens.append(("CONST", "0"))
            elif up in _INFIX_KW_OPS and prev_kind in _VALUE_END_TOKENS:
                # Infix operator: e.g. `A AND (B | C)` or `A XOR (B)`
                tokens.append((_INFIX_KW_OPS[up], up))
            elif up in _FUNC_NAMES and followed_by_lparen:
                tokens.append(("FUNC", up))
            elif up in _PREFIX_KW_OPS:
                tokens.append((_PREFIX_KW_OPS[up], up))
            elif up in _INFIX_KW_OPS:
                tokens.append((_INFIX_KW_OPS[up], up))
            else:
                tokens.append(("IDENT", val))
        else:
            tokens.append((kind, val))
    tokens.append(("EOF", ""))
    return tokens


class _BoolParser:
    """Grammar (with strict recursion depth limit MAX_EXPR_DEPTH):
      expr    := or_e
      or_e    := xor_e ( '|' xor_e )*
      xor_e   := and_e ( '^' and_e )*
      and_e   := unary ( '&' unary )*
      unary   := ('~'|'!'|'NOT') unary | postfix
      postfix := primary ( "'" )*
      primary := CONST | IDENT | FUNC '(' expr (',' expr)* ')' | '(' expr ')'
    """

    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.depth = 0
        self.vars_seen: list[str] = []

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_EXPR_DEPTH:
            raise ExprError(f"表达式嵌套深度超过上限 ({MAX_EXPR_DEPTH})")

    def _leave(self) -> None:
        self.depth -= 1

    def _peek(self) -> tuple[str, str]:
        return self.tokens[self.pos]

    def _consume(self, expected: str | None = None) -> tuple[str, str]:
        tok = self.tokens[self.pos]
        if expected is not None and tok[0] != expected:
            raise ExprError(f"语法错误：期望 {expected}，实际遇到 {tok[0]} ({tok[1]!r})")
        self.pos += 1
        return tok

    def parse(self) -> tuple[Any, list[str]]:
        ast = self._parse_or()
        if self._peek()[0] != "EOF":
            tok = self._peek()
            raise ExprError(f"表达式末尾存在多余符号: {tok[1]!r}")
        return ast, self.vars_seen

    def _parse_or(self) -> Any:
        node = self._parse_xor()
        while self._peek()[0] == "OR":
            self._consume("OR")
            rhs = self._parse_xor()
            node = ("OR", node, rhs)
        return node

    def _parse_xor(self) -> Any:
        node = self._parse_and()
        while self._peek()[0] == "XOR":
            self._consume("XOR")
            rhs = self._parse_and()
            node = ("XOR", node, rhs)
        return node

    def _parse_and(self) -> Any:
        node = self._parse_unary()
        while self._peek()[0] == "AND":
            self._consume("AND")
            rhs = self._parse_unary()
            node = ("AND", node, rhs)
        return node

    def _parse_unary(self) -> Any:
        if self._peek()[0] == "NOT":
            self._enter()
            try:
                self._consume("NOT")
                return ("NOT", self._parse_unary())
            finally:
                self._leave()
        return self._parse_postfix()

    def _parse_postfix(self) -> Any:
        node = self._parse_primary()
        while self._peek()[0] == "PRIME":
            self._consume("PRIME")
            node = ("NOT", node)
        return node

    def _parse_primary(self) -> Any:
        kind, val = self._peek()
        if kind == "CONST":
            self._consume("CONST")
            return ("CONST", int(val))
        if kind == "IDENT":
            self._consume("IDENT")
            if val not in self.vars_seen:
                self.vars_seen.append(val)
            return ("VAR", val)
        if kind == "FUNC":
            self._enter()
            try:
                fn_name = self._consume("FUNC")[1]
                self._consume("LPAREN")
                args = [self._parse_or()]
                while self._peek()[0] == "COMMA":
                    self._consume("COMMA")
                    args.append(self._parse_or())
                self._consume("RPAREN")
                if fn_name == "NOT":
                    if len(args) != 1:
                        raise ExprError("NOT() 仅接受 1 个参数")
                    return ("NOT", args[0])
                if len(args) < 2:
                    raise ExprError(f"{fn_name}() 至少需要 2 个参数")
                return ("FUNC", fn_name, args)
            finally:
                self._leave()
        if kind == "LPAREN":
            self._enter()
            try:
                self._consume("LPAREN")
                inner = self._parse_or()
                self._consume("RPAREN")
                return inner
            finally:
                self._leave()
        raise ExprError(f"无法解析的符号: {val!r}")


def parse_bool_expr(expr: str) -> tuple[Any, list[str]]:
    tokens = _tokenize_bool_expr(expr)
    return _BoolParser(tokens).parse()


def eval_bool_ast(node: Any, env: dict[str, int]) -> int:
    op = node[0]
    if op == "CONST":
        return 1 if node[1] else 0
    if op == "VAR":
        nm = node[1]
        if nm in env:
            return 1 if env[nm] else 0
        for k, v in env.items():
            if k.upper() == nm.upper():
                return 1 if v else 0
        raise ExprError(f"表达式引用了未提供的输入变量: {nm!r}")
    if op == "NOT":
        return 0 if eval_bool_ast(node[1], env) else 1
    if op == "AND":
        return 1 if (eval_bool_ast(node[1], env) and eval_bool_ast(node[2], env)) else 0
    if op == "OR":
        return 1 if (eval_bool_ast(node[1], env) or eval_bool_ast(node[2], env)) else 0
    if op == "XOR":
        return eval_bool_ast(node[1], env) ^ eval_bool_ast(node[2], env)
    if op == "FUNC":
        fn, args = node[1], node[2]
        vals = [eval_bool_ast(a, env) for a in args]
        if fn == "AND":
            return 1 if all(vals) else 0
        if fn == "NAND":
            return 0 if all(vals) else 1
        if fn == "OR":
            return 1 if any(vals) else 0
        if fn == "NOR":
            return 0 if any(vals) else 1
        if fn == "XOR":
            acc = 0
            for v in vals:
                acc ^= v
            return acc
        if fn == "XNOR":
            acc = 0
            for v in vals:
                acc ^= v
            return 0 if acc else 1
    raise ExprError(f"不支持的 AST 节点: {op}")


# ---------------------------------------------------------------------------
# 2. Truth Table, Equivalence Check & Exact Quine-McCluskey Minimizer
# ---------------------------------------------------------------------------
def _validate_var_list(inputs: list[str], *, max_vars: int) -> list[str]:
    order: list[str] = []
    seen_upper: set[str] = set()
    for v in inputs:
        s = str(v or "").strip()
        if not s or not _VALID_VAR_RE.match(s):
            raise ExprError(f"非法变量名: {v!r}")
        su = s.upper()
        if su in _RESERVED_CONST_NAMES:
            raise ExprError(f"保留常量名 '{s}' 不能作为信号变量名（TRUE/FALSE/VCC/GND/HIGH/LOW 为逻辑常量）")
        if su in seen_upper:
            raise ExprError(f"输入变量列表中存在重复变量: {s!r}")
        seen_upper.add(su)
        order.append(s)
    if len(order) > max_vars:
        raise ExprError(f"变量数 {len(order)} 超过上限 ({max_vars})")
    return order


def _resolve_var_order(inputs: list[str] | None, detected_vars: list[str], *, max_vars: int = MAX_EXHAUSTIVE_VARS) -> list[str]:
    order: list[str] = []
    seen_upper: set[str] = set()
    if inputs is not None:
        if not isinstance(inputs, list):
            raise ExprError("inputs 必须是变量名数组")
        order = _validate_var_list(inputs, max_vars=max_vars)
        seen_upper = {x.upper() for x in order}
    for v in detected_vars:
        if v.upper() not in seen_upper:
            seen_upper.add(v.upper())
            order.append(v)
    if len(order) > max_vars:
        raise ExprError(f"变量数 {len(order)} 超过上限 ({max_vars})")
    return order


def check_boolean_equiv(
    expected_expr: str,
    candidate_expr: str,
    inputs: list[str] | None = None,
) -> dict[str, Any]:
    ast_exp, v_exp = parse_bool_expr(expected_expr)
    ast_cand, v_cand = parse_bool_expr(candidate_expr)
    var_order = _resolve_var_order(inputs, v_exp + v_cand)
    checked = 0
    mismatches: list[dict[str, Any]] = []
    for bits in itertools.product((0, 1), repeat=len(var_order)):
        env = dict(zip(var_order, bits))
        ev = eval_bool_ast(ast_exp, env)
        cv = eval_bool_ast(ast_cand, env)
        checked += 1
        if ev != cv:
            mismatches.append({"inputs": env, "expected": ev, "actual": cv})
    if not mismatches:
        return {
            "ok": True,
            "mode": "equiv",
            "inputs": var_order,
            "equivalent": True,
            "checked_cases": checked,
            "exhaustive": True,
        }
    return {
        "ok": True,
        "mode": "equiv",
        "inputs": var_order,
        "equivalent": False,
        "checked_cases": checked,
        "mismatch_count": len(mismatches),
        "counterexample": mismatches[0],
        "sample_mismatches": mismatches[:4],
        "exhaustive": True,
    }


def build_truth_table(
    expressions: dict[str, str],
    inputs: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(expressions, dict) or not expressions:
        raise ExprError("expressions 必须是非空字典，例如 {'Y': 'A & B'}")
    parsed: dict[str, Any] = {}
    expr_vars: dict[str, list[str]] = {}
    seen_out_upper: dict[str, str] = {}
    for out_nm, expr_str in expressions.items():
        onm = str(out_nm).strip()
        if not onm:
            raise ExprError("expressions 输出名不能为空")
        ou = onm.upper()
        if ou in _RESERVED_CONST_NAMES:
            raise ExprError(f"保留常量名 '{onm}' 不能作为输出信号名（TRUE/FALSE/VCC/GND/HIGH/LOW 为逻辑常量）")
        if ou in seen_out_upper:
            raise ExprError(f"expressions 中存在大小写冲突的重复输出名: '{seen_out_upper[ou]}' 与 '{onm}'")
        seen_out_upper[ou] = onm
        ast, vs = parse_bool_expr(str(expr_str))
        parsed[onm] = ast
        expr_vars[onm] = vs

    explicit_in_upper: set[str] = set()
    if inputs is not None:
        if not isinstance(inputs, list):
            raise ExprError("inputs 必须是变量名数组")
        explicit_in_upper = {str(v or "").strip().upper() for v in inputs if str(v or "").strip()}

    # Compose named expressions into a DAG when an output expression references another output name
    # (unless that name was explicitly declared as a primary input). Detect cycles deterministically.
    out_by_upper: dict[str, str] = {k.upper(): k for k in parsed.keys()}
    deps: dict[str, set[str]] = {k: set() for k in parsed.keys()}
    for k, vs in expr_vars.items():
        for v in vs:
            vu = v.upper()
            if vu in out_by_upper and vu not in explicit_in_upper:
                deps[k].add(out_by_upper[vu])

    # Topological sort (Kahn's algorithm) with cycle check
    indeg: dict[str, int] = {k: len(d) for k, d in deps.items()}
    rev_deps: dict[str, list[str]] = {k: [] for k in parsed.keys()}
    for k, dset in deps.items():
        for d in dset:
            rev_deps[d].append(k)
    ready = [k for k in parsed.keys() if indeg[k] == 0]
    eval_order: list[str] = []
    while ready:
        cur = ready.pop(0)
        eval_order.append(cur)
        for nxt in rev_deps[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                ready.append(nxt)
    if len(eval_order) != len(parsed):
        cyc = sorted(k for k in parsed.keys() if k not in eval_order)
        raise ExprError(f"expressions 存在循环依赖: {', '.join(cyc)}")

    composed_upper = {k.upper() for k in parsed.keys() if k.upper() not in explicit_in_upper}
    all_vars: list[str] = []
    composed_used: list[str] = []
    for k in eval_order:
        for v in expr_vars[k]:
            vu = v.upper()
            if vu in composed_upper:
                ref_k = out_by_upper[vu]
                if ref_k not in composed_used:
                    composed_used.append(ref_k)
                continue
            if v not in all_vars:
                all_vars.append(v)

    var_order = _resolve_var_order(inputs, all_vars)
    rows: list[dict[str, Any]] = []
    minterms: dict[str, list[int]] = {k: [] for k in parsed}
    maxterms: dict[str, list[int]] = {k: [] for k in parsed}
    for idx, bits in enumerate(itertools.product((0, 1), repeat=len(var_order))):
        env = dict(zip(var_order, bits))
        eval_env = dict(env)
        outs: dict[str, int] = {}
        for k in eval_order:
            val = eval_bool_ast(parsed[k], eval_env)
            outs[k] = val
            if k.upper() not in explicit_in_upper:
                eval_env[k] = val
        # Preserve original insertion order in row["out"]
        ordered_outs = {k: outs[k] for k in parsed.keys()}
        for k, v in ordered_outs.items():
            if v == 1:
                minterms[k].append(idx)
            else:
                maxterms[k].append(idx)
        rows.append({"idx": idx, "in": env, "out": ordered_outs})
    width = len(var_order)
    zero_inputs: dict[str, list[str]] = {
        k: [f"{m:0{width}b}({m})" if width > 0 else f"({m})" for m in zlist]
        for k, zlist in maxterms.items()
        if 0 < len(zlist) <= 8
    }
    res: dict[str, Any] = {
        "ok": True,
        "mode": "truth_table",
        "inputs": var_order,
        "outputs": list(parsed.keys()),
        "row_count": len(rows),
        "minterms": minterms,
        "maxterms": maxterms,
        "rows": rows[:64],
        "truncated": len(rows) > 64,
    }
    if zero_inputs:
        res["zero_inputs"] = zero_inputs
    if composed_used:
        res["composed_expressions"] = composed_used
    return res


def _resolve_predicate_spec(
    bus: list[str],
    expected: dict[str, Any],
    *,
    bit_order: str = "msb_first",
    active_level: int = 1,
    domain: Any = None,
) -> tuple[list[str], str, int, list[int], Any]:
    """Validate and resolve bus, bit_order, active_level, domain states, and predicate callable."""
    bus_order = _validate_var_list(bus, max_vars=MAX_EXHAUSTIVE_VARS)
    n = len(bus_order)
    full_max = (1 << n) - 1
    bo = str(bit_order or "msb_first").strip().lower()
    if bo not in ("msb_first", "lsb_first"):
        raise ExprError(f"bit_order 必须是 'msb_first' 或 'lsb_first'，收到: {bit_order!r}")
    if isinstance(active_level, bool) or not isinstance(active_level, int) or active_level not in (0, 1):
        raise ExprError(f"active_level 必须是整数 0 或 1，收到: {active_level!r}")
    # Accept unambiguous shorthand for expected predicate (int -> eq, list[int] -> in, str -> eq/expr)
    if isinstance(expected, int) and not isinstance(expected, bool):
        expected = {"op": "eq", "value": expected}
    elif isinstance(expected, list) and expected and all(isinstance(x, int) and not isinstance(x, bool) for x in expected):
        expected = {"op": "in", "values": list(expected)}
    elif isinstance(expected, str) and expected.strip():
        s_exp = expected.strip()
        if re.fullmatch(r"[0-9]{1,6}", s_exp):
            expected = {"op": "eq", "value": int(s_exp)}
        else:
            expected = {"op": "expr", "expr": s_exp}
    if not isinstance(expected, dict) or not expected:
        raise ExprError("expected 必须是谓词对象（如 {'op': 'eq', 'value': 10} / {'op': 'range', 'min': 10, 'max': 15} / {'op': 'in', 'values': [10, 11]}）或整数/整数列表")

    bus_upper = {b.upper(): b for b in bus_order}

    if domain is None:
        dom_states = list(range(1 << n))
    elif isinstance(domain, dict):
        dmin = domain.get("min", 0)
        dmax = domain.get("max", full_max)
        if isinstance(dmin, bool) or isinstance(dmax, bool) or not isinstance(dmin, int) or not isinstance(dmax, int):
            raise ExprError("domain.min 与 domain.max 必须是整数")
        if dmin < 0 or dmax > full_max or dmin > dmax:
            raise ExprError(f"domain 范围 [{dmin}, {dmax}] 超出 {n} 位总线范围 [0, {full_max}]")
        dom_states = list(range(dmin, dmax + 1))
    elif isinstance(domain, list):
        dom_states = []
        for x in domain:
            if isinstance(x, bool) or not isinstance(x, int) or not (0 <= x <= full_max):
                raise ExprError(f"domain 元素 {x!r} 必须是 0..{full_max} 的整数")
            if x not in dom_states:
                dom_states.append(x)
        if not dom_states:
            raise ExprError("domain 不能为空")
        dom_states.sort()
    else:
        raise ExprError("domain 必须是 {'min':..., 'max':...} 或整数数组")

    op = str(expected.get("op") or "").strip().lower()
    exp_ast = None
    val_set: set[int] = set()
    if op == "expr":
        exp_ast, exp_vs = parse_bool_expr(str(expected.get("expr") or ""))
        bad_ev = [v for v in exp_vs if v.upper() not in bus_upper]
        if bad_ev:
            raise ExprError(f"expected.expr 包含未在 bus 中声明的变量: {bad_ev}")
    elif op in ("eq", "ne", "ge", "gt", "le", "lt"):
        val = expected.get("value")
        if isinstance(val, bool) or not isinstance(val, int):
            raise ExprError(f"expected.value 必须是整数，收到: {val!r}")
        if op in ("eq", "ne") and not (0 <= val <= full_max):
            raise ExprError(f"expected.value ({val}) 超出 {n} 位总线范围 [0, {full_max}]")
    elif op == "in":
        vals = expected.get("values")
        if not isinstance(vals, list) or not vals or any(isinstance(x, bool) or not isinstance(x, int) for x in vals):
            raise ExprError("expected.values 必须是非空整数数组")
        oob_vals = [x for x in vals if not (0 <= x <= full_max)]
        if oob_vals:
            raise ExprError(f"expected.values 包含超出 {n} 位总线范围 [0, {full_max}] 的值: {oob_vals}")
        val_set = set(vals)
    elif op == "range":
        rmin = expected.get("min")
        rmax = expected.get("max")
        if isinstance(rmin, bool) or isinstance(rmax, bool) or not isinstance(rmin, int) or not isinstance(rmax, int) or rmin > rmax:
            raise ExprError("expected.min/max 必须是合法整数区间")
        if rmin < 0 or rmax > full_max:
            raise ExprError(f"expected 区间 [{rmin}, {rmax}] 超出 {n} 位总线范围 [0, {full_max}]")
    else:
        raise ExprError(f"不支持的 expected.op: {op!r}（可选 eq/ne/in/range/ge/gt/le/lt/expr）")

    def _pred_holds(s_int: int, env: dict[str, int]) -> bool:
        if op == "expr":
            return bool(eval_bool_ast(exp_ast, env))
        if op == "eq":
            return s_int == expected["value"]
        if op == "ne":
            return s_int != expected["value"]
        if op == "ge":
            return s_int >= expected["value"]
        if op == "gt":
            return s_int > expected["value"]
        if op == "le":
            return s_int <= expected["value"]
        if op == "lt":
            return s_int < expected["value"]
        if op == "in":
            return s_int in val_set
        if op == "range":
            return expected["min"] <= s_int <= expected["max"]
        return False

    return bus_order, bo, active_level, dom_states, _pred_holds


def derive_predicate(
    bus: list[str],
    expected: dict[str, Any],
    *,
    bit_order: str = "msb_first",
    active_level: int = 1,
    domain: Any = None,
) -> dict[str, Any]:
    """Derive exact and domain-simplified boolean expressions from a bus predicate specification."""
    bus_order, bo, act_lvl, dom_states, pred_holds = _resolve_predicate_spec(
        bus, expected, bit_order=bit_order, active_level=active_level, domain=domain
    )
    n = len(bus_order)
    if n > MAX_SIMPLIFY_VARS:
        raise ExprError(f"derive_predicate 最多支持 {MAX_SIMPLIFY_VARS} 位总线，收到 {n} 位")
    dom_set = set(dom_states)
    # Reorder variables into MSB-first index order for QM minterm indexing
    qm_vars = list(bus_order) if bo == "msb_first" else list(reversed(bus_order))

    def _state_to_env(s_int: int) -> dict[str, int]:
        if bo == "msb_first":
            return {bus_order[i]: (s_int >> (n - 1 - i)) & 1 for i in range(n)}
        return {bus_order[i]: (s_int >> i) & 1 for i in range(n)}

    asserted_states: list[str] = []
    exact_pos_ones: list[int] = []
    dom_pos_ones: list[int] = []
    dom_dcs: list[int] = []

    for s_int in range(1 << n):
        env = _state_to_env(s_int)
        holds = pred_holds(s_int, env)
        if holds:
            exact_pos_ones.append(s_int)
        if s_int in dom_set:
            if holds:
                dom_pos_ones.append(s_int)
                asserted_states.append(f"{s_int:0{n}b}({s_int})")
        else:
            dom_dcs.append(s_int)

    def _format_for_polarity(pos_ones: list[int], dcs: list[int]) -> str:
        if not pos_ones:
            return "1" if act_lvl == 0 else "0"
        if len(pos_ones) + len(dcs) == (1 << n) and len(pos_ones) == len(dom_states) and (not dcs or len(pos_ones) == (1 << n)):
            return "0" if act_lvl == 0 else "1"
        imps = _qm_minimize(n, pos_ones, dcs)
        terms = [_implicant_to_expr(p, qm_vars) for p in imps]
        pos_expr = " | ".join(f"({t})" if " & " in t and len(terms) > 1 else t for t in terms)
        if act_lvl == 0:
            return f"~({pos_expr})" if (" " in pos_expr) else f"~{pos_expr}"
        return pos_expr

    exact_expr = _format_for_polarity(exact_pos_ones, [])
    dom_expr = _format_for_polarity(dom_pos_ones, dom_dcs) if dom_dcs else exact_expr

    res: dict[str, Any] = {
        "ok": True,
        "mode": "derive_predicate",
        "bus": bus_order,
        "bit_order": bo,
        "active_level": act_lvl,
        "domain_size": len(dom_states),
        "asserted_states": asserted_states[:16],
        "exact_expr": exact_expr,
        "expr": dom_expr,
        "hint": "可直接将 expr 传入 synthesize_comb 自动综合为可用门芯片，或传入 check_predicate 校验候选电路。",
    }
    if dom_dcs and dom_expr != exact_expr:
        res["domain_simplified_expr"] = dom_expr
    return res


def check_predicate(
    bus: list[str],
    expected: dict[str, Any],
    candidate: str,
    *,
    bit_order: str = "msb_first",
    active_level: int = 1,
    domain: Any = None,
) -> dict[str, Any]:
    """Verify a candidate boolean expression against a high-level bus predicate specification."""
    if not str(candidate or "").strip():
        return {
            "ok": False,
            "mode": "check_predicate",
            "code": "MISSING_CANDIDATE",
            "field": "candidate",
            "error": "check_predicate 用于验证候选布尔表达式，必须提供非空 candidate 字段。",
            "hint": "若需要根据总线与 expected 谓词自动生成表达式，请改用 mode='derive_predicate'；若需直接综合门电路并写入网表，请调用 synthesize_comb。",
        }
    bus_order, bo, act_lvl, dom_states, _pred_holds = _resolve_predicate_spec(
        bus, expected, bit_order=bit_order, active_level=active_level, domain=domain
    )
    n = len(bus_order)
    ast_cand, cand_vars = parse_bool_expr(str(candidate or ""))
    bus_upper = {b.upper(): b for b in bus_order}
    unknown_vars = [v for v in cand_vars if v.upper() not in bus_upper]
    if unknown_vars:
        raise ExprError(
            f"候选表达式包含未在 bus 中声明的变量: {unknown_vars}（bus={bus_order}；电源常量请用 VCC/GND 或 1/0）"
        )
    dom_set = set(dom_states)

    def _state_to_env(s_int: int) -> dict[str, int]:
        if bo == "msb_first":
            return {bus_order[i]: (s_int >> (n - 1 - i)) & 1 for i in range(n)}
        return {bus_order[i]: (s_int >> i) & 1 for i in range(n)}

    mismatches: list[dict[str, Any]] = []
    asserted_in_dom: list[str] = []
    asserted_out_dom: list[str] = []
    expected_asserted: list[str] = []

    for s_int in range(1 << n):
        env = _state_to_env(s_int)
        actual = eval_bool_ast(ast_cand, env)
        label = f"{s_int:0{n}b}({s_int})"
        if s_int in dom_set:
            holds = _pred_holds(s_int, env)
            exp_out = act_lvl if holds else (1 - act_lvl)
            if holds:
                expected_asserted.append(label)
            if actual == act_lvl:
                asserted_in_dom.append(label)
            if actual != exp_out:
                mismatches.append({
                    "decimal": s_int,
                    "binary": f"{s_int:0{n}b}",
                    "bits": env,
                    "expected": exp_out,
                    "actual": actual,
                })
        else:
            if actual == act_lvl:
                asserted_out_dom.append(label)

    out_res: dict[str, Any] = {
        "ok": True,
        "mode": "check_predicate",
        "bus": bus_order,
        "bit_order": bo,
        "active_level": act_lvl,
        "domain_size": len(dom_states),
        "equivalent": len(mismatches) == 0,
        "mismatch_count": len(mismatches),
        "expected_asserted_states": expected_asserted[:16],
        "asserted_states_in_domain": asserted_in_dom[:16],
    }
    if mismatches:
        out_res["first_counterexample"] = mismatches[0]
        out_res["sample_mismatches"] = mismatches[:4]
    if asserted_out_dom:
        out_res["asserted_states_outside_domain"] = asserted_out_dom[:16]
    return out_res


def _pattern_literals(p: str) -> int:
    return sum(1 for ch in p if ch != "-")


def _exact_min_cover(ones_rem: set[int], prime_cov: dict[str, set[int]]) -> list[str]:
    """Exact minimum-cost set cover (minimizing term_count first, then literal_count) via branch-and-bound."""
    best_solution: list[str] | None = None
    best_cost: tuple[int, int] = (10**9, 10**9)

    def _reduce(rem: set[int], pcov: dict[str, set[int]]) -> tuple[list[str], set[int], dict[str, set[int]]]:
        picked: list[str] = []
        rem = set(rem)
        pcov = {p: (c & rem) for p, c in pcov.items() if (c & rem)}
        changed = True
        while changed and rem:
            changed = False
            # 1. Essential prime implicants
            for m in list(rem):
                holders = [p for p, c in pcov.items() if m in c]
                if len(holders) == 1:
                    ep = holders[0]
                    picked.append(ep)
                    rem -= pcov[ep]
                    pcov = {p: (c & rem) for p, c in pcov.items() if p != ep and (c & rem)}
                    changed = True
                    break
            if changed or not rem:
                continue
            # 2. Row dominance: drop implicant p1 if p2 covers a superset of p1 with <= literals
            keys = sorted(pcov.keys(), key=lambda p: (_pattern_literals(p), -len(pcov[p]), p))
            drop: set[str] = set()
            for i in range(len(keys)):
                p1 = keys[i]
                if p1 in drop:
                    continue
                for j in range(len(keys)):
                    if i == j:
                        continue
                    p2 = keys[j]
                    if p2 in drop:
                        continue
                    if pcov[p1] <= pcov[p2] and _pattern_literals(p2) <= _pattern_literals(p1):
                        if pcov[p1] < pcov[p2] or _pattern_literals(p2) < _pattern_literals(p1) or p2 < p1:
                            drop.add(p1)
                            break
            if drop:
                for d in drop:
                    pcov.pop(d, None)
                changed = True
        return picked, rem, pcov

    def _search(rem: set[int], pcov: dict[str, set[int]], acc: list[str], acc_lits: int) -> None:
        nonlocal best_solution, best_cost
        picked, rem2, pcov2 = _reduce(rem, pcov)
        cur_acc = acc + picked
        cur_lits = acc_lits + sum(_pattern_literals(p) for p in picked)
        cur_terms = len(cur_acc)
        if (cur_terms, cur_lits) >= best_cost:
            return
        if not rem2:
            best_cost = (cur_terms, cur_lits)
            best_solution = list(cur_acc)
            return
        # Lower bound: at least 1 more term needed
        if (cur_terms + 1, cur_lits) >= best_cost:
            return
        # Branch on the minterm covered by the fewest implicants (MRV heuristic)
        target_m = min(rem2, key=lambda m: sum(1 for c in pcov2.values() if m in c))
        cands = [p for p, c in pcov2.items() if target_m in c]
        cands.sort(key=lambda p: (-len(pcov2[p]), _pattern_literals(p), p))
        for p in cands:
            nxt_rem = rem2 - pcov2[p]
            nxt_pcov = {k: (v & nxt_rem) for k, v in pcov2.items() if k != p and (v & nxt_rem)}
            _search(nxt_rem, nxt_pcov, cur_acc + [p], cur_lits + _pattern_literals(p))

    _search(ones_rem, prime_cov, [], 0)
    return sorted(best_solution or [])


def _qm_minimize(num_vars: int, ones: list[int], dont_cares: list[int] | None = None) -> list[str]:
    """Exact Quine-McCluskey SOP minimizer for <= 6 variables (pure stdlib, exact branch-and-bound cover)."""
    if num_vars == 0:
        return [""] if (ones and 0 in ones) else []
    max_idx = (1 << num_vars) - 1
    ones_set: list[int] = []
    for raw_m in ones:
        if isinstance(raw_m, bool) or not isinstance(raw_m, int):
            raise ExprError(f"最小项编号必须是整数，实际为 {raw_m!r}")
        if not (0 <= raw_m <= max_idx):
            raise ExprError(f"最小项编号 {raw_m} 超出 {num_vars} 变量范围 [0..{max_idx}]")
        if raw_m not in ones_set:
            ones_set.append(raw_m)
    ones_set.sort()

    dc_set: list[int] = []
    for raw_d in (dont_cares or []):
        if isinstance(raw_d, bool) or not isinstance(raw_d, int):
            raise ExprError(f"无关项编号必须是整数，实际为 {raw_d!r}")
        if not (0 <= raw_d <= max_idx):
            raise ExprError(f"无关项编号 {raw_d} 超出 {num_vars} 变量范围 [0..{max_idx}]")
        if raw_d not in ones_set and raw_d not in dc_set:
            dc_set.append(raw_d)
    dc_set.sort()

    if not ones_set:
        return []
    if len(ones_set) + len(dc_set) == (1 << num_vars):
        return ["-" * num_vars]

    # Step 1: Prime implicant generation
    cur: dict[str, set[int]] = {format(m, f"0{num_vars}b"): {m} for m in sorted(set(ones_set) | set(dc_set))}
    primes: dict[str, set[int]] = {}
    while cur:
        nxt: dict[str, set[int]] = {}
        used: set[str] = set()
        items = list(cur.items())
        for i in range(len(items)):
            p1, cov1 = items[i]
            for j in range(i + 1, len(items)):
                p2, cov2 = items[j]
                diffs = [k for k in range(num_vars) if p1[k] != p2[k]]
                if len(diffs) == 1:
                    d = diffs[0]
                    merged = p1[:d] + "-" + p1[d + 1:]
                    nxt[merged] = nxt.get(merged, set()) | cov1 | cov2
                    used.add(p1)
                    used.add(p2)
        for p, cov in items:
            if p not in used:
                primes[p] = cov
        cur = nxt

    # Step 2: Exact minimum cover (essential prime implicants + branch-and-bound cyclic core)
    ones_rem = set(ones_set)
    prime_cov = {p: (cov & ones_rem) for p, cov in primes.items() if (cov & ones_rem)}
    return _exact_min_cover(ones_rem, prime_cov)


def _implicant_to_expr(pattern: str, var_order: list[str]) -> str:
    lits: list[str] = []
    for ch, vn in zip(pattern, var_order):
        if ch == "1":
            lits.append(vn)
        elif ch == "0":
            lits.append(f"~{vn}")
    if not lits:
        return "1"
    return " & ".join(lits) if len(lits) > 1 else lits[0]


def simplify_boolean(
    *,
    expr: str | None = None,
    inputs: list[str] | None = None,
    minterms: list[int] | None = None,
    dont_cares: list[int] | None = None,
) -> dict[str, Any]:
    if expr is not None and str(expr).strip():
        ast, vs = parse_bool_expr(str(expr))
        var_order = _resolve_var_order(inputs, vs, max_vars=MAX_SIMPLIFY_VARS)
        ones = [
            idx
            for idx, bits in enumerate(itertools.product((0, 1), repeat=len(var_order)))
            if eval_bool_ast(ast, dict(zip(var_order, bits))) == 1
        ]
    else:
        if not isinstance(inputs, list) or not inputs:
            raise ExprError("未传 expr 时必须提供非空 inputs 与 minterms")
        if not isinstance(minterms, list):
            raise ExprError("未传 expr 时必须显式提供 minterms 数组（例如 [0, 1, 3]）")
        var_order = _validate_var_list(inputs, max_vars=MAX_SIMPLIFY_VARS)
        ones = list(minterms)

    dc_list = list(dont_cares) if isinstance(dont_cares, list) else ([] if dont_cares is None else None)
    if dc_list is None:
        raise ExprError("dont_cares 必须是整数数组")

    implicants = _qm_minimize(len(var_order), ones, dc_list)
    clean_ones = sorted(set(ones))
    clean_dc = sorted({x for x in dc_list if x not in clean_ones})
    if not implicants:
        sop = "0"
    elif implicants == ["-" * len(var_order)]:
        sop = "1"
    else:
        terms = [_implicant_to_expr(p, var_order) for p in implicants]
        sop = " | ".join(f"({t})" if " & " in t and len(terms) > 1 else t for t in terms)

    return {
        "ok": True,
        "mode": "simplify",
        "inputs": var_order,
        "minterms": clean_ones,
        "dont_cares": clean_dc,
        "sop": sop,
        "term_count": 0 if sop in ("0", "1") else len(implicants),
        "exact_minimum": True,
    }


# ---------------------------------------------------------------------------
# 3. Finite-State-Machine Graph Verifier (Reachability, Cycle, Self-Start)
# ---------------------------------------------------------------------------
def _strip_accidental_outer_quotes(raw: Any) -> tuple[str, bool]:
    """Strip ONE unambiguous layer of accidental outer JSON/string quotes (e.g. '\"000\"' -> '000')."""
    s = str(raw).strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        inner = s[1:-1].strip()
        if inner and s[0] not in inner:
            return inner, True
    return s, False


def _detect_state_label_kind(labels: list[str]) -> str:
    if not labels:
        return "empty"
    if all(lb and all(ch in "01" for ch in lb) for lb in labels):
        lens = {len(lb) for lb in labels}
        if len(lens) == 1 and next(iter(lens)) >= 2:
            return f"binary({next(iter(lens))}-bit)"
        if len(lens) > 1:
            return "mixed_width_binary"
    if all(lb.isdigit() for lb in labels):
        return "integer"
    return "symbolic"


def check_fsm_transitions(
    transitions: dict[str, str],
    initial_state: str | None = None,
    state_bits: int | None = None,
    state_domain: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(transitions, dict) or not transitions:
        raise ExprError("transitions 必须是非空状态转移字典，例如 {'001':'100', ...}")
    norm_warnings: list[str] = []
    trans: dict[str, str] = {}
    for rk, rv in transitions.items():
        k_clean, k_stripped = _strip_accidental_outer_quotes(rk)
        v_clean, v_stripped = _strip_accidental_outer_quotes(rv)
        if k_stripped or v_stripped:
            norm_warnings.append(f"已自动剥离 transitions 中多余的外层引号: {rk!r}->{k_clean!r}")
        if k_clean in trans:
            raise ExprError(f"STATE_ENCODING_MISMATCH: transitions 归一化后键 {k_clean!r} 重复冲突，请移除多余引号并保持状态键唯一")
        trans[k_clean] = v_clean

    if initial_state is not None:
        init, init_stripped = _strip_accidental_outer_quotes(initial_state)
        if init_stripped:
            norm_warnings.append(f"已自动剥离 initial_state 多余的外层引号: {initial_state!r}->{init!r}")
    else:
        init = next(iter(trans.keys()))

    if init not in trans:
        sample_keys = list(trans.keys())[:8]
        key_kind = _detect_state_label_kind(list(trans.keys()))
        init_kind = _detect_state_label_kind([init])
        if key_kind != init_kind:
            raise ExprError(
                f"STATE_ENCODING_MISMATCH: 初始态 {init!r}（编码 {init_kind}）与 transitions 键编码（{key_kind}，示例 {sample_keys}）不一致；"
                "请将 initial_state、transitions 与 state_domain 统一为同一种状态编码（例如统一用定宽二进制或统一用十进制字符串）。"
            )
        raise ExprError(f"初始态 {init!r} 不在 transitions 中（transitions 键示例: {sample_keys}）")

    # Determine full physical state domain and strictly validate state_bits / state_domain consistency
    # so out-of-range states or inconsistent domains NEVER produce a bogus PROVEN!
    keys_list = list(trans.keys())
    all_nodes_set = set(trans.keys()) | set(trans.values())
    inferred_bits: int | None = None
    full_domain: list[str] | None = None

    sb: int | None = None
    if state_bits is not None:
        if isinstance(state_bits, bool):
            raise ExprError(f"INVALID_STATE_DOMAIN: state_bits 必须是整数，实际为 {state_bits!r}")
        try:
            sb = int(state_bits)
        except (TypeError, ValueError) as exc:
            raise ExprError(f"INVALID_STATE_DOMAIN: state_bits 必须是整数，实际为 {state_bits!r}") from exc
        if sb < 1 or sb > 10:
            raise ExprError(f"INVALID_STATE_DOMAIN: state_bits 超出范围 (1..10): {sb}")
        inferred_bits = sb

    if state_domain is not None:
        if not isinstance(state_domain, list) or not state_domain:
            raise ExprError("INVALID_STATE_DOMAIN: state_domain 必须是非空状态字符串列表")
        cleaned_dom: list[str] = []
        for s in state_domain:
            sc, s_stripped = _strip_accidental_outer_quotes(s)
            if s_stripped:
                norm_warnings.append(f"已自动剥离 state_domain 中多余的外层引号: {s!r}->{sc!r}")
            if sc:
                cleaned_dom.append(sc)
        if len(cleaned_dom) != len(state_domain):
            raise ExprError("INVALID_STATE_DOMAIN: state_domain 包含空状态名")
        if len(set(cleaned_dom)) != len(cleaned_dom):
            raise ExprError("INVALID_STATE_DOMAIN: state_domain 包含重复状态")
        if sb is not None and len(cleaned_dom) != (1 << sb):
            raise ExprError(
                f"INVALID_STATE_DOMAIN: state_bits={sb} 要求完整物理状态域包含 {1 << sb} 个不同状态，实际提供 {len(cleaned_dom)} 个。若使用标准二进制或十进制编码，可省略 state_domain 自动生成；若使用自定义状态名，请显式提供全部 {1 << sb} 个状态。"
            )
        full_domain = cleaned_dom
    else:
        all_bin = all(k and all(ch in "01" for ch in k) for k in keys_list)
        bin_lens = {len(k) for k in keys_list} if all_bin else set()
        all_dec = all(k.isdigit() for k in keys_list)
        if sb is not None:
            if all_bin and len(bin_lens) == 1 and next(iter(bin_lens)) == sb:
                full_domain = [format(i, f"0{sb}b") for i in range(1 << sb)]
            elif all_dec and not (all_bin and len(bin_lens) == 1 and sb > 1):
                full_domain = [str(i) for i in range(1 << sb)]
            else:
                full_domain = [format(i, f"0{sb}b") for i in range(1 << sb)]
        elif all_bin and len(bin_lens) == 1 and 2 <= next(iter(bin_lens)) <= 8:
            inferred_bits = next(iter(bin_lens))
            full_domain = [format(i, f"0{inferred_bits}b") for i in range(1 << inferred_bits)]
        elif all_dec:
            nums = [int(k) for k in keys_list]
            max_n = max(nums) if nums else 0
            if len(keys_list) >= 2 and max_n < 256:
                inferred_bits = max(1, max_n.bit_length())
                full_domain = [str(i) for i in range(1 << inferred_bits)]

    if full_domain is not None:
        domain_set = set(full_domain)
        out_of_domain = sorted(s for s in all_nodes_set if s not in domain_set)
        if out_of_domain:
            raise ExprError(
                f"INVALID_STATE_DOMAIN: 状态 {out_of_domain[:8]} 超出物理状态域（位宽 {inferred_bits or '?'}，合法域大小 {len(full_domain)}）"
            )
        missing_states = [s for s in full_domain if s not in trans]
    else:
        missing_states = []

    seen_idx: dict[str, int] = {}
    path: list[str] = []
    cur = init
    while cur in trans and cur not in seen_idx:
        seen_idx[cur] = len(path)
        path.append(cur)
        cur = trans[cur]
    if cur not in seen_idx:
        # Path reached a state whose outgoing transition is missing/unknown -> UNPROVEN (not DISPROVEN!)
        res_dangling: dict[str, Any] = {
            "ok": True,
            "mode": "fsm_check",
            "initial_state": init,
            "main_path_closed": False,
            "all_states_closed": False,
            "declared_graph_closed": False,
            "closed": False,
            "dangling_state": cur,
            "path": path,
            "provided_states": len(trans),
            "physical_states": len(full_domain) if full_domain is not None else None,
            "state_bits": inferred_bits,
            "missing_states": missing_states[:32],
            "missing_states_count": len(missing_states),
            "unknown_paths": {init: [*path, cur]},
            "trapped_cycles": {},
            "physical_self_starting": "UNPROVEN",
            "is_self_starting": False,
        }
        if norm_warnings:
            res_dangling["warnings"] = norm_warnings[:8]
        return res_dangling
    main_cycle = path[seen_idx[cur]:]
    main_set = set(main_cycle)

    converging: dict[str, int] = {}
    trapped_cycles: dict[str, list[str]] = {}
    unknown_paths: dict[str, list[str]] = {}
    dangling_targets: list[str] = []
    for st, nxt_st in trans.items():
        if nxt_st not in trans and nxt_st not in dangling_targets:
            dangling_targets.append(nxt_st)

    for st in trans:
        if st in main_set:
            continue
        p = [st]
        visited = {st}
        node = st
        while True:
            nxt = trans.get(node)
            if nxt is None:
                unknown_paths[st] = p
                break
            if nxt in main_set:
                converging[st] = len(p)
                break
            if nxt in visited:
                p.append(nxt)
                trapped_cycles[st] = p
                break
            visited.add(nxt)
            p.append(nxt)
            node = nxt

    all_closed = len(dangling_targets) == 0
    declared_self_starting = len(trapped_cycles) == 0 and len(unknown_paths) == 0 and all_closed
    if trapped_cycles:
        phys_status = "DISPROVEN"
    elif unknown_paths or not all_closed or missing_states:
        phys_status = "UNPROVEN"
    elif full_domain is not None:
        phys_status = "PROVEN"
    else:
        phys_status = "DECLARED_ONLY"

    is_self_starting = (phys_status == "PROVEN") or (phys_status == "DECLARED_ONLY" and declared_self_starting)
    trapped_combined = {**trapped_cycles, **unknown_paths}
    res: dict[str, Any] = {
        "ok": True,
        "mode": "fsm_check",
        "initial_state": init,
        "main_path_closed": True,
        "all_states_closed": all_closed,
        "declared_graph_closed": all_closed,
        "closed": all_closed,
        "dangling_states": dangling_targets,
        "period": len(main_cycle),
        "main_cycle": main_cycle,
        "provided_states": len(trans),
        "physical_states": len(full_domain) if full_domain is not None else None,
        "state_bits": inferred_bits,
        "missing_states": missing_states[:32],
        "missing_states_count": len(missing_states),
        "declared_self_starting": declared_self_starting,
        "physical_self_starting": phys_status,
        "is_self_starting": is_self_starting,
        "converging_states_count": len(converging),
        "trapped_cycles": trapped_cycles,
        "unknown_paths": unknown_paths,
        "trapped_states": trapped_combined,
    }
    if phys_status == "UNPROVEN":
        res["warning"] = (
            f"仅验证了已声明的 {len(trans)} 个状态，尚有 {len(missing_states)} 个未覆盖物理编码态 "
            f"{missing_states[:12]}{'...' if len(missing_states) > 12 else ''} 或未封闭转移，物理自启动尚未证明(UNPROVEN)！"
            "请勿重复提交仅含主循环态的 fsm_check——要么补全全部物理态转移，要么直接搭建网表后用 simulate_netlist(check_self_start=True) 一次完成全物理态自启动验证。"
        )
    elif phys_status == "DECLARED_ONLY":
        res["note"] = "当前使用符号状态名且未提供 state_bits/state_domain，仅验证了已声明状态图闭环；实际电路自启动仍须通过网表仿真验证。"
    if norm_warnings:
        res["warnings"] = norm_warnings[:8]
    return res


def run_verify_logic(arguments: dict[str, Any]) -> dict[str, Any]:
    mode = str(arguments.get("mode") or "").strip().lower()
    raw_exp = arguments.get("expected") if arguments.get("expected") is not None else arguments.get("predicate")
    has_pred_exp = (
        isinstance(raw_exp, dict)
        or (isinstance(raw_exp, int) and not isinstance(raw_exp, bool))
        or (isinstance(raw_exp, list) and bool(raw_exp))
        or (isinstance(raw_exp, str) and bool(re.fullmatch(r"\s*[0-9]{1,6}\s*", raw_exp)))
    )
    if not mode:
        if "bus" in arguments and "candidate" in arguments and has_pred_exp:
            mode = "check_predicate"
        elif "bus" in arguments and (has_pred_exp or (isinstance(raw_exp, str) and raw_exp.strip())) and "candidate" not in arguments:
            mode = "derive_predicate"
        elif "candidate" in arguments and "expected" in arguments:
            mode = "equiv"
        elif "transitions" in arguments:
            mode = "fsm_check"
        elif "expressions" in arguments:
            mode = "truth_table"
        else:
            mode = "simplify"

    if mode == "timing_plan":
        return analyze_timing_plan(
            arguments.get("divisor") if "divisor" in arguments else arguments.get("expected"),
            require_uniform_edges=arguments.get("require_uniform_edges", True),
            duty_cycle=arguments.get("duty_cycle"),
        )
    if mode == "derive_predicate":
        return derive_predicate(
            arguments.get("bus") or arguments.get("inputs") or [],
            raw_exp,
            bit_order=str(arguments.get("bit_order") or "msb_first"),
            active_level=arguments.get("active_level") if arguments.get("active_level") is not None else 1,
            domain=arguments.get("domain"),
        )
    if mode == "check_predicate":
        return check_predicate(
            arguments.get("bus") or arguments.get("inputs") or [],
            raw_exp,
            str(arguments.get("candidate") or ""),
            bit_order=str(arguments.get("bit_order") or "msb_first"),
            active_level=arguments.get("active_level") if arguments.get("active_level") is not None else 1,
            domain=arguments.get("domain"),
        )
    if mode == "equiv":
        return check_boolean_equiv(
            str(arguments.get("expected") or ""),
            str(arguments.get("candidate") or ""),
            inputs=arguments.get("inputs"),
        )
    if mode == "truth_table":
        exprs = arguments.get("expressions")
        if exprs is None and arguments.get("expr"):
            exprs = {"Y": str(arguments["expr"])}
        return build_truth_table(exprs, inputs=arguments.get("inputs"))
    if mode == "simplify":
        return simplify_boolean(
            expr=arguments.get("expr"),
            inputs=arguments.get("inputs"),
            minterms=arguments.get("minterms"),
            dont_cares=arguments.get("dont_cares"),
        )
    if mode == "fsm_check":
        return check_fsm_transitions(
            arguments.get("transitions") or {},
            initial_state=arguments.get("initial_state"),
            state_bits=arguments.get("state_bits"),
            state_domain=arguments.get("state_domain"),
        )
    raise ExprError(f"不支持的 verify_logic 模式: {mode!r}（可选 equiv / derive_predicate / check_predicate / truth_table / simplify / fsm_check）")


# ---------------------------------------------------------------------------
# 4. Independent Functional Spec Assertion Evaluator (SPEC_PASS vs SPEC_FAIL)
# ---------------------------------------------------------------------------
def _parse_bits_int(val: Any) -> int | None:
    if isinstance(val, int):
        return val
    if isinstance(val, str) and val and all(c in "01" for c in val):
        return int(val, 2)
    return None


def canonical_state_cycle(states: list[str]) -> list[str]:
    """Primitive word and least rotation. Never trim a partial lap or reverse a cycle."""
    n = len(states)
    if n < 2:
        return states[:]
    prefix = [0] * n
    for i in range(1, n):
        j = prefix[i - 1]
        while j and states[i] != states[j]:
            j = prefix[j - 1]
        prefix[i] = j + int(states[i] == states[j])
    p = n - prefix[-1]
    if n % p:
        p = n
    doubled = states[:p] * 2
    i, j, k = 0, 1, 0
    while i < p and j < p and k < p:
        a, b = doubled[i + k], doubled[j + k]
        if a == b:
            k += 1
            continue
        if a > b:
            i = max(i + k + 1, j + 1)
        else:
            j = max(j + k + 1, i + 1)
        k = 0
    start = min(i, j)
    return doubled[start:start + p]


def _is_cyclic_equal(actual: list[str], expected: list[str]) -> bool:
    return bool(actual and expected and canonical_state_cycle(actual) == canonical_state_cycle(expected))


def _lookup_key_ci(mapping: dict[str, Any], key: str) -> tuple[bool, Any]:
    if key in mapping:
        return True, mapping[key]
    ku = key.upper()
    for k, v in mapping.items():
        if str(k).upper() == ku:
            return True, v
    return False, None


_SEQ_REG_WIDTHS: dict[str, int] = {
    "74HC74": 1,
    "74HC161": 4,
    "74HC191": 4,
    "74HC194": 4,
    "74HC374": 8,
    "74HC573": 8,
}

_SUPPORTED_ASSERTION_TYPES = (
    "truth_table_expr",
    "truth_table_rows",
    "period",
    "reg_range",
    "reg_bounds",
    "reg_coverage",
    "cross_transition",
    "display_sequence",
    "output_sequence",
    "output_vector_sequence",
    "freq_div",
    "state_sequence",
    "self_start",
    "reset_state",
    "initial_state",
)


def _supported_assertions_for_observables(
    *,
    has_regs: bool,
    has_displays: bool,
    has_outputs: bool,
) -> list[str]:
    """Return assertion types strictly compatible with the circuit's actual observables."""
    out: list[str] = []
    if has_outputs:
        out.extend(["truth_table_expr", "truth_table_rows", "output_sequence", "output_vector_sequence", "freq_div"])
    if has_regs:
        out.extend([
            "period",
            "reg_range",
            "reg_bounds",
            "reg_coverage",
            "cross_transition",
            "state_sequence",
            "self_start",
            "reset_state",
            "initial_state",
        ])
    elif has_outputs:
        out.extend(["reset_state", "initial_state"])
    if has_displays:
        out.append("display_sequence")
    return out


def describe_netlist_observables(
    netlist: dict[str, Any] | None,
    *,
    scope: list[str] | None = None,
    boundary_inputs: dict[str, Any] | None = None,
    observe: list[str] | None = None,
) -> dict[str, Any]:
    """Summarize observable outputs, registers, displays, and compatible assertion types for a netlist."""
    nl = netlist if isinstance(netlist, dict) else {}
    scope_ci = {str(x).strip().upper() for x in (scope or []) if str(x).strip()}
    available_regs: dict[str, int] = {}
    available_displays: list[str] = []
    for c in (nl.get("components") or []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        cname = _canonical_chip_name(c.get("chip"))
        if not cid:
            continue
        if cname in ("SEG7_CC", "SEG7_CA") and (not scope_ci or cid.upper() in scope_ci):
            available_displays.append(cid)
        if cname in _SEQ_REG_WIDTHS and (not scope_ci or cid.upper() in scope_ci):
            available_regs[cid] = _SEQ_REG_WIDTHS[cname]

    available_inputs: list[str] = []
    seen_in: set[str] = set()
    for inp in (nl.get("inputs") or []):
        if isinstance(inp, dict) and str(inp.get("name") or "").strip():
            nm = str(inp["name"]).strip()
            if nm.upper() not in seen_in:
                seen_in.add(nm.upper())
                available_inputs.append(nm)
    for k in (boundary_inputs or {}).keys():
        nm = str(k or "").strip()
        if nm and nm.upper() not in seen_in:
            seen_in.add(nm.upper())
            available_inputs.append(nm)

    available_outputs: list[str] = []
    seen_out: set[str] = set()
    for o in (nl.get("outputs") or []):
        if isinstance(o, dict) and str(o.get("name") or "").strip():
            nm = str(o["name"]).strip()
            if nm.upper() not in seen_out:
                seen_out.add(nm.upper())
                available_outputs.append(nm)
    for nm_raw in (observe or []):
        nm = str(nm_raw or "").strip()
        if nm and nm.upper() not in seen_out:
            seen_out.add(nm.upper())
            available_outputs.append(nm)

    return {
        "available_observables": {
            "outputs": available_outputs,
            "registers": sorted(available_regs.keys()),
            "displays": available_displays,
            "inputs": available_inputs,
        },
        "supported_assertions": _supported_assertions_for_observables(
            has_regs=bool(available_regs),
            has_displays=bool(available_displays),
            has_outputs=bool(available_outputs),
        ),
    }


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_bool(val: Any) -> bool:
    return isinstance(val, bool)


_MAX_FREQ_DIV = 4096
_MAX_FREQ_DIV_MIN_PERIODS = 512


def _parse_bounded_rational(
    val: Any,
    *,
    low: Fraction | None = None,
    high: Fraction | None = None,
    low_inclusive: bool = True,
    high_inclusive: bool = True,
) -> Fraction | None:
    """Safely parse a bounded finite int/float into an exact Fraction WITHOUT float() overflow on giant ints (e.g. 10**400)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    # Raw comparison first: Python compares arbitrary-size int against int/Fraction without float overflow!
    if low is not None:
        if low_inclusive:
            if val < low:
                return None
        else:
            if val <= low:
                return None
    if high is not None:
        if high_inclusive:
            if val > high:
                return None
        else:
            if val >= high:
                return None
    try:
        frac = Fraction(val) if isinstance(val, int) else Fraction(str(val))
    except (ValueError, OverflowError, ZeroDivisionError):
        return None
    if low is not None:
        if (frac < low) if low_inclusive else (frac <= low):
            return None
    if high is not None:
        if (frac > high) if high_inclusive else (frac >= high):
            return None
    return frac


def _parse_exact_half_int_divisor(raw_div: Any) -> tuple[Fraction | None, int | None, int | float | None]:
    """Strictly parse a freq_div divisor in [1.5, 4096] that is an EXACT integer or half-integer (zero float tolerance)."""
    frac = _parse_bounded_rational(
        raw_div,
        low=Fraction(3, 2),
        high=Fraction(_MAX_FREQ_DIV, 1),
        low_inclusive=True,
        high_inclusive=True,
    )
    if frac is None:
        return None, None, None
    doubled = frac * 2
    if doubled.denominator != 1 or doubled.numerator < 3:
        return None, None, None
    target_hc = int(doubled.numerator)
    div_clean: int | float = int(frac) if frac.denominator == 1 else float(frac)
    return frac, target_hc, div_clean


def analyze_timing_plan(
    raw_div: Any,
    *,
    require_uniform_edges: Any = True,
    duty_cycle: Any = None,
) -> dict[str, Any]:
    """General-purpose sequential timing decomposition for integer or half-integer frequency division."""
    if not _is_strict_bool(require_uniform_edges):
        return {"ok": False, "error": "timing_plan 的 require_uniform_edges 必须是布尔值"}
    dv_frac, target_hc, div_clean = _parse_exact_half_int_divisor(raw_div)
    if dv_frac is None or target_hc is None or div_clean is None:
        return {"ok": False, "error": f"timing_plan 的 divisor ({raw_div!r}) 须在 [1.5, {_MAX_FREQ_DIV}] 内且为精确整数或半整数"}
    dc_frac: Fraction | None = None
    if duty_cycle is not None:
        dc_frac = _parse_bounded_rational(duty_cycle, low=Fraction(0), high=Fraction(1), low_inclusive=False, high_inclusive=False)
        if dc_frac is None:
            return {"ok": False, "error": "timing_plan 的 duty_cycle 必须是 (0, 1) 开区间内的有限数值"}
    is_odd_half_cycle = (target_hc % 2 == 1)
    min_state_mod = target_hc if is_odd_half_cycle else (target_hc // 2)
    uniform_period_single_edge_feasible = (not is_odd_half_cycle) or (not require_uniform_edges)
    exact_half_cycle_duty_achievable: bool | None = None
    exact_duty_single_edge_feasible: bool | None = None
    high_hc_exact: int | None = None
    if dc_frac is not None:
        hi_exact = dc_frac * target_hc
        exact_half_cycle_duty_achievable = (hi_exact.denominator == 1)
        if exact_half_cycle_duty_achievable:
            high_hc_exact = int(hi_exact.numerator)
        # Single-edge clocked outputs can ONLY toggle on even half-cycle boundaries (2k half-cycles = kT)!
        exact_duty_single_edge_feasible = bool(
            uniform_period_single_edge_feasible
            and exact_half_cycle_duty_achievable
            and (high_hc_exact is not None)
            and (high_hc_exact % 2 == 0)
        )
        single_edge_feasible = exact_duty_single_edge_feasible
    else:
        single_edge_feasible = uniform_period_single_edge_feasible
    phase_shaping_required = not single_edge_feasible

    if dc_frac is not None and not exact_half_cycle_duty_achievable:
        shaping_goal = (
            f"目标 {div_clean} 分频（{target_hc} 半拍）与占空比 {duty_cycle} 对应高电平 {float(dc_frac * target_hc):.3g} 半拍（非整数半拍）："
            "仅靠上升沿+下降沿半拍网格也无法精确实现逐周期等脉宽，须改用更细相位时钟或放宽逐周期占空比口径（如 2.5 分频半拍网格精确可达 40%/60%）"
        )
    elif phase_shaping_required:
        shaping_goal = (
            f"目标 {div_clean} 分频（{target_hc} 半拍"
            + (f"，高电平 {high_hc_exact} 半拍" if high_hc_exact is not None else "")
            + "）存在奇数半拍边沿约束：单边沿寄存器只能在偶数半拍（整数个时钟周期）翻转，"
            "必须引入双沿/反相时钟寄存（如反相沿 D 触发器移半拍再与原相位信号合并）"
        )
    elif not is_odd_half_cycle:
        shaping_goal = f"偶数半拍（{target_hc} 半拍 = {target_hc // 2}T）且边沿落在整拍网格，可由单边沿同步状态机直接实现"
    else:
        shaping_goal = f"非等间隔平均 {div_clean} 分频允许相邻沿间隔交替（请确认题目是否允许非等间隔平均分频）"

    subgoals: list[dict[str, Any]] = [
        {
            "stage": "1_state_cycle",
            "goal": f"构建模 {min_state_mod} 状态循环（至少需 {max(1, (min_state_mod - 1).bit_length())} 位寄存器）",
            "modulus": min_state_mod,
        },
        {
            "stage": "2_output_decode",
            "goal": (
                f"从模 {min_state_mod} 状态译码目标高/低电平区间"
                + (f"（目标占空比 {duty_cycle}，半拍周期 {target_hc}）" if dc_frac is not None else "")
            ),
        },
        {
            "stage": "3_edge_phase_shaping",
            "required": bool(phase_shaping_required),
            "goal": shaping_goal,
        },
    ]
    res_tp: dict[str, Any] = {
        "ok": True,
        "mode": "timing_plan",
        "divisor": div_clean,
        "half_cycles_per_period": target_hc,
        "is_fractional_half_int": is_odd_half_cycle,
        "require_uniform_edges": bool(require_uniform_edges),
        "uniform_period_single_edge_feasible": uniform_period_single_edge_feasible,
        "exact_duty_single_edge_feasible": exact_duty_single_edge_feasible,
        "exact_half_cycle_duty_achievable": exact_half_cycle_duty_achievable,
        "phase_shaping_required": phase_shaping_required,
        "single_edge_sufficient": single_edge_feasible,
        "recommended_state_modulus": min_state_mod,
        "subgoals": subgoals,
        "verification_assertion": {
            "type": "freq_div",
            "output": "<OUT>",
            "divisor": div_clean,
            "require_uniform_edges": bool(require_uniform_edges),
            **({"duty_cycle": float(dc_frac)} if dc_frac is not None else {}),
        },
    }
    if high_hc_exact is not None:
        res_tp["high_half_cycles_per_period"] = high_hc_exact
    return res_tp


def _canonical_chip_name(raw_chip: Any) -> str:
    cname = str(raw_chip or "").strip()
    if not cname:
        return ""
    try:
        import chips as chips_mod
        ch = chips_mod.get_chip(cname)
        if isinstance(ch, dict) and ch.get("name"):
            return str(ch["name"]).strip().upper()
    except Exception:
        pass
    return cname.upper()


def _parse_display_at_ticks(raw_at: Any) -> tuple[dict[int, str] | None, str | None]:
    """Validate and normalize display_sequence.at_ticks mapping {tick_int: expected_str}."""
    if not isinstance(raw_at, dict) or not raw_at:
        return None, "display_sequence 的 at_ticks 必须是非空对象（映射 非负整数拍索引 -> 期望显示字符串）"
    parsed: dict[int, str] = {}
    for raw_k, raw_v in raw_at.items():
        if isinstance(raw_k, bool):
            return None, f"display_sequence.at_ticks 的拍索引 {raw_k!r} 不能是布尔值"
        if isinstance(raw_k, int):
            t_idx = raw_k
        elif isinstance(raw_k, str) and re.fullmatch(r"\s*[0-9]+\s*", raw_k):
            k_stripped = raw_k.strip()
            if len(k_stripped) > 7:
                return None, "display_sequence.at_ticks 的拍索引过大（上限 999999）"
            try:
                t_idx = int(k_stripped)
            except ValueError:
                return None, "display_sequence.at_ticks 的拍索引无法解析为有效整数"
        else:
            return None, f"display_sequence.at_ticks 的拍索引 {raw_k!r} 必须是非负整数"
        if t_idx < 0 or t_idx > 999_999:
            return None, f"display_sequence.at_ticks 的拍索引 {t_idx} 必须在 [0, 999999] 范围内"
        if t_idx in parsed:
            return None, f"display_sequence.at_ticks 存在重复的归一化拍索引 {t_idx}"
        if not isinstance(raw_v, str) or not raw_v.strip():
            return None, f"display_sequence.at_ticks[{raw_k!r}] 必须是非空字符串"
        parsed[t_idx] = raw_v
    return parsed, None


def _parse_display_counter_spec(
    raw_cs: Any,
    display_count: int | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and normalize a general mixed-radix positional counter display specification."""
    if not isinstance(raw_cs, dict):
        return None, "display_sequence 的 counter_spec 必须是对象"
    raw_fields = raw_cs.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields or len(raw_fields) > 16:
        return None, "display_sequence.counter_spec.fields 必须是非空数组（1~16 个字段，从高位到低位）"
    norm_fields: list[dict[str, int]] = []
    total_width = 0
    for idx_f, rf in enumerate(raw_fields):
        if not isinstance(rf, dict):
            return None, f"counter_spec.fields[{idx_f}] 必须是对象"
        base = rf.get("base", 10)
        if not _is_strict_int(base) or base not in (10, 16):
            return None, f"counter_spec.fields[{idx_f}].base 必须是 10 或 16"
        f_min = rf.get("min", 0)
        f_max = rf.get("max")
        if not _is_strict_int(f_min) or f_min < 0:
            return None, f"counter_spec.fields[{idx_f}].min 必须是非负整数"
        if not _is_strict_int(f_max) or f_max < f_min:
            return None, f"counter_spec.fields[{idx_f}].max 必须是 >= min({f_min}) 的整数"
        fmt_max = format(f_max, "X" if base == 16 else "d")
        width = rf.get("width", len(fmt_max))
        if not _is_strict_int(width) or width < len(fmt_max):
            return None, f"counter_spec.fields[{idx_f}].width({width}) 必须是 >= {len(fmt_max)} 的整数"
        start = rf.get("start", f_min)
        if not _is_strict_int(start) or start < f_min or start > f_max:
            return None, f"counter_spec.fields[{idx_f}].start({start}) 必须在 [{f_min}, {f_max}] 范围内"
        norm_fields.append({
            "min": f_min,
            "max": f_max,
            "width": width,
            "base": base,
            "start": start,
        })
        total_width += width
    if not any(f["max"] > f["min"] for f in norm_fields):
        return None, "counter_spec.fields 至少需要一个 max > min 的计数变化字段"
    if isinstance(display_count, int) and display_count > 0 and total_width != display_count:
        return None, f"counter_spec 字段总位数 ({total_width}) 与选中数码管数量 ({display_count}) 不一致"
    if "direction" in raw_cs and raw_cs.get("direction") is not None:
        raw_dir = raw_cs.get("direction")
        if not isinstance(raw_dir, str) or raw_dir.strip().lower() not in ("up", "down"):
            return None, "counter_spec.direction 必须是 'up' 或 'down'"
        direction = raw_dir.strip().lower()
    else:
        direction = "up"
    step = raw_cs.get("step", 1)
    if not _is_strict_int(step) or step < 1:
        return None, "counter_spec.step 必须是 >= 1 的整数"
    total_period = math.prod(f["max"] - f["min"] + 1 for f in norm_fields)
    if step % total_period == 0:
        return None, f"counter_spec.step ({step}) 是总周期 ({total_period}) 的整数倍，序列退化为恒定值"
    ticks = raw_cs.get("ticks")
    if ticks is not None and (not _is_strict_int(ticks) or ticks < 2):
        return None, "counter_spec.ticks 必须是 >= 2 的整数"
    return {
        "fields": norm_fields,
        "direction": direction,
        "step": step,
        "ticks": ticks,
        "total_width": total_width,
        "total_period": total_period,
        "effective_period": total_period // math.gcd(step, total_period),
    }, None


def _generate_counter_spec_sequence(norm_cs: dict[str, Any], count: int) -> list[str]:
    """Deterministically generate `count` ticks of a mixed-radix counter display string."""
    fields = norm_cs["fields"]
    direction = norm_cs["direction"]
    step = norm_cs["step"]
    delta = step if direction == "up" else -step
    sizes = [f["max"] - f["min"] + 1 for f in fields]
    vals = [f["start"] - f["min"] for f in fields]
    out: list[str] = []
    for _ in range(count):
        parts = [
            format(f["min"] + vals[i], f"0{f['width']}{'X' if f['base'] == 16 else 'd'}")
            for i, f in enumerate(fields)
        ]
        out.append("".join(parts))
        carry = delta
        for i in range(len(vals) - 1, -1, -1):
            q, r = divmod(vals[i] + carry, sizes[i])
            vals[i] = r
            carry = q
            if carry == 0:
                break
    return out


def normalize_condition_bit(value: Any) -> int:
    """Strictly normalize a binary condition bit (0/1/bool/'0'/'1') for when_inputs & obligation keys."""
    if isinstance(value, bool):
        return int(value)
    if type(value) is int and value in (0, 1):
        return value
    if isinstance(value, str) and value.strip() in ("0", "1"):
        return int(value.strip())
    raise ValueError(f"非法条件位值 {value!r}，仅允许 0 / 1 / true / false / '0' / '1'")


def canonicalize_when_inputs(when_inputs: dict[str, Any]) -> dict[str, int]:
    """Normalize a when_inputs dict to uppercase keys and strict 0/1 int values."""
    out: dict[str, int] = {}
    for k, v in when_inputs.items():
        ks = str(k).strip().upper()
        if not ks:
            raise ValueError("when_inputs 包含空输入端口名")
        bit = normalize_condition_bit(v)
        if ks in out and out[ks] != bit:
            raise ValueError(f"when_inputs 输入端口 {ks} 条件冲突")
        out[ks] = bit
    return out


def precheck_spec_assertions(
    netlist: dict[str, Any],
    assertions: list[dict[str, Any]] | None,
    *,
    scope: list[str] | None = None,
    boundary_inputs: dict[str, Any] | None = None,
    observe: list[str] | None = None,
) -> dict[str, Any]:
    """Fast static binding & strict-type pre-check of declarative assertions BEFORE simulation."""
    if not isinstance(assertions, list) or not assertions:
        return {"ok": True}

    scope_ci = {str(x).strip().upper() for x in (scope or []) if str(x).strip()}
    available_regs: dict[str, int] = {}
    available_displays: list[str] = []
    for c in (netlist.get("components") or []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        cname = _canonical_chip_name(c.get("chip"))
        if not cid:
            continue
        if cname in ("SEG7_CC", "SEG7_CA") and (not scope_ci or cid.upper() in scope_ci):
            available_displays.append(cid)
        if cname not in _SEQ_REG_WIDTHS:
            continue
        if scope_ci and cid.upper() not in scope_ci:
            continue
        available_regs[cid] = _SEQ_REG_WIDTHS[cname]

    total_reg_bits = sum(available_regs.values())

    available_inputs: list[str] = []
    seen_in: set[str] = set()
    for inp in (netlist.get("inputs") or []):
        if isinstance(inp, dict) and str(inp.get("name") or "").strip():
            nm = str(inp["name"]).strip()
            if nm.upper() not in seen_in:
                seen_in.add(nm.upper())
                available_inputs.append(nm)
    for k in (boundary_inputs or {}).keys():
        nm = str(k or "").strip()
        if nm and nm.upper() not in seen_in:
            seen_in.add(nm.upper())
            available_inputs.append(nm)

    available_outputs: list[str] = []
    seen_out: set[str] = set()
    for o in (netlist.get("outputs") or []):
        if isinstance(o, dict) and str(o.get("name") or "").strip():
            nm = str(o["name"]).strip()
            if nm.upper() not in seen_out:
                seen_out.add(nm.upper())
                available_outputs.append(nm)
    for nm_raw in (observe or []):
        nm = str(nm_raw or "").strip()
        if nm and nm.upper() not in seen_out:
            seen_out.add(nm.upper())
            available_outputs.append(nm)

    reg_ci = {k.upper(): (k, w) for k, w in available_regs.items()}
    disp_ci = {k.upper(): k for k in available_displays}
    in_ci = {k.upper(): k for k in available_inputs}
    out_ci = {k.upper(): k for k in available_outputs}
    valid_logic_vals = {0, 1, "0", "1", "X", "Z", "x", "z"}

    errors: list[dict[str, Any]] = []
    for idx, raw_a in enumerate(assertions, 1):
        aid = f"A{idx}"
        if not isinstance(raw_a, dict):
            errors.append({"id": aid, "error": "断言必须是 JSON 对象"})
            continue
        atype = str(raw_a.get("type") or "").strip().lower()
        if atype not in _SUPPORTED_ASSERTION_TYPES:
            errors.append({
                "id": aid,
                "type": atype,
                "error": f"未知断言类型 {atype!r}，支持的类型: {', '.join(_SUPPORTED_ASSERTION_TYPES)}",
            })
            continue

        if atype in ("reg_range", "reg_bounds"):
            reg_id = str(raw_a.get("reg") or "").strip()
            if not reg_id:
                errors.append({"id": aid, "type": atype, "error": f"{atype} 缺少 reg 字段"})
            elif reg_id.upper() not in reg_ci:
                errors.append({
                    "id": aid,
                    "type": atype,
                    "error": f"寄存器 {reg_id!r} 在当前网表中不存在；可用寄存器: {sorted(available_regs.keys()) or '无'}",
                })
            else:
                real_reg, width = reg_ci[reg_id.upper()]
                mn, mx = raw_a.get("min"), raw_a.get("max")
                if not _is_strict_int(mn) or not _is_strict_int(mx):
                    errors.append({"id": aid, "type": atype, "error": f"{atype} 的 min 与 max 必须是严格整数（不能为布尔值、小数或字符串）"})
                else:
                    max_val = (1 << width) - 1
                    if mn > mx:
                        errors.append({"id": aid, "type": atype, "error": f"{atype}({real_reg}) 的 min({mn}) 大于 max({mx})"})
                    elif mn < 0 or mx > max_val:
                        errors.append({
                            "id": aid,
                            "type": atype,
                            "error": f"{atype}({real_reg}) 范围 [{mn}, {mx}] 超出 {width} 位寄存器合法区间 [0, {max_val}]",
                        })

        elif atype == "reg_coverage":
            reg_id = str(raw_a.get("reg") or "").strip()
            if not reg_id or reg_id.upper() not in reg_ci:
                errors.append({
                    "id": aid,
                    "type": atype,
                    "error": f"reg_coverage 寄存器 {reg_id!r} 不存在；可用寄存器: {sorted(available_regs.keys()) or '无'}",
                })
            else:
                real_reg, width = reg_ci[reg_id.upper()]
                max_val = (1 << width) - 1
                vals_arg = raw_a.get("values")
                if vals_arg is not None:
                    if not isinstance(vals_arg, list) or not vals_arg or any(not _is_strict_int(x) or x < 0 or x > max_val for x in vals_arg):
                        errors.append({"id": aid, "type": atype, "error": f"reg_coverage({real_reg}) 的 values 必须是非空整数列表且在 [0, {max_val}] 内"})
                else:
                    mn, mx = raw_a.get("min"), raw_a.get("max")
                    if not _is_strict_int(mn) or not _is_strict_int(mx) or mn > mx or mn < 0 or mx > max_val:
                        errors.append({"id": aid, "type": atype, "error": f"reg_coverage({real_reg}) 需提供合法 values 或 [min, max] ⊂ [0, {max_val}]"})

        elif atype == "cross_transition":
            src_r = str(raw_a.get("source") or "").strip()
            tgt_r = str(raw_a.get("target") or "").strip()
            fr_v, to_v = raw_a.get("from"), raw_a.get("to")
            delta_v = raw_a.get("expect_delta", 1)
            mod_v = raw_a.get("mod")
            if not src_r or src_r.upper() not in reg_ci:
                errors.append({"id": aid, "type": atype, "error": f"cross_transition source {src_r!r} 不存在；可用寄存器: {sorted(available_regs.keys()) or '无'}"})
            elif not tgt_r or tgt_r.upper() not in reg_ci:
                errors.append({"id": aid, "type": atype, "error": f"cross_transition target {tgt_r!r} 不存在；可用寄存器: {sorted(available_regs.keys()) or '无'}"})
            elif not _is_strict_int(fr_v) or not _is_strict_int(to_v):
                errors.append({"id": aid, "type": atype, "error": "cross_transition 的 from 与 to 必须是严格整数"})
            elif not _is_strict_int(delta_v) or delta_v == 0:
                errors.append({"id": aid, "type": atype, "error": "cross_transition 的 expect_delta 必须是非零严格整数"})
            elif mod_v is not None and (not _is_strict_int(mod_v) or mod_v < 2):
                errors.append({"id": aid, "type": atype, "error": "cross_transition 的 mod 必须是 >= 2 的整数（mod=1 会使进位退化为恒保持）"})
            elif mod_v is not None and (delta_v % mod_v == 0):
                errors.append({"id": aid, "type": atype, "error": f"cross_transition 的 expect_delta({delta_v}) 是 mod({mod_v}) 的整数倍，进位退化为恒保持"})
            elif "require_only_on_trigger" in raw_a and not _is_strict_bool(raw_a.get("require_only_on_trigger")):
                errors.append({"id": aid, "type": atype, "error": "cross_transition 的 require_only_on_trigger 必须是布尔值"})

        elif atype == "display_sequence":
            if "output" in raw_a:
                errors.append(dict(id=aid, type=atype, error="display_sequence 请用 displays 数组指定显示器，不能用 output"))
            if not available_displays:
                errors.append({
                    "id": aid,
                    "type": atype,
                    "error": (
                        "当前网表未接入 SEG7_CC / SEG7_CA 数码管，无法执行 display_sequence 断言；"
                        "验证普通数字输出端口序列请改用 output_sequence（如 {'type':'output_sequence','output':'Y','expected':'01100011'}），"
                        "验证寄存器状态序列请改用 state_sequence。"
                    ),
                })
            else:
                req_disps = raw_a.get("displays")
                sel_disp_cnt = len(available_displays)
                if req_disps is not None:
                    if not isinstance(req_disps, list) or not req_disps or any(not isinstance(d, str) or str(d).strip().upper() not in disp_ci for d in req_disps):
                        errors.append({"id": aid, "type": atype, "error": f"display_sequence 的 displays 包含不存在数码管；可用数码管: {available_displays}"})
                    else:
                        norm_req_d = [str(d).strip().upper() for d in req_disps]
                        if len(norm_req_d) != len(set(norm_req_d)):
                            errors.append({"id": aid, "type": atype, "error": f"display_sequence 的 displays 包含重复数码管 ID: {req_disps}"})
                        else:
                            sel_disp_cnt = len(req_disps)
                exp_seq = raw_a.get("expected")
                at_ticks = raw_a.get("at_ticks")
                counter_spec = raw_a.get("counter_spec")
                dec_only = raw_a.get("decimal_only", False)
                if exp_seq is None and at_ticks is None and counter_spec is None and not dec_only:
                    errors.append({"id": aid, "type": atype, "error": "display_sequence 必须提供 expected、at_ticks、counter_spec 之一或设置 decimal_only=true"})
                if exp_seq is not None and (not isinstance(exp_seq, list) or not exp_seq or any(not isinstance(x, str) or not x.strip() for x in exp_seq)):
                    errors.append({"id": aid, "type": atype, "error": "display_sequence 的 expected 必须是非空字符串数组"})
                if at_ticks is not None:
                    _, at_err = _parse_display_at_ticks(at_ticks)
                    if at_err:
                        errors.append({"id": aid, "type": atype, "error": at_err})
                if counter_spec is not None:
                    _, cs_err = _parse_display_counter_spec(counter_spec, display_count=sel_disp_cnt)
                    if cs_err:
                        errors.append({"id": aid, "type": atype, "error": cs_err})
                if "offset" in raw_a:
                    if not _is_strict_int(raw_a.get("offset")) or raw_a["offset"] < 0:
                        errors.append({"id": aid, "type": atype, "error": "display_sequence 的 offset 必须是非负整数"})
                    elif raw_a["offset"] > 0 and at_ticks is not None and exp_seq is None and counter_spec is None:
                        errors.append({"id": aid, "type": atype, "error": "display_sequence 仅使用 at_ticks 时其键已是绝对拍索引，请勿同时设置非零 offset"})
                for bk in ("decimal_only", "allow_blank", "allow_non_decimal"):
                    if bk in raw_a and not _is_strict_bool(raw_a.get(bk)):
                        errors.append({"id": aid, "type": atype, "error": f"display_sequence 的 {bk} 必须是布尔值"})

        elif atype == "truth_table_expr":
            out_nm = str(raw_a.get("output") or "").strip()
            expr_s = str(raw_a.get("expr") or "").strip()
            if "when_inputs" in raw_a:
                errors.append({"id": aid, "type": atype, "error": "truth_table_expr 不支持 when_inputs 参数（when_inputs 仅适用于 output_sequence）"})
            elif "allow_partial" in raw_a and not _is_strict_bool(raw_a.get("allow_partial")):
                errors.append({"id": aid, "type": atype, "error": "truth_table_expr 的 allow_partial 必须是布尔值 (true/false)"})
            elif not out_nm or not expr_s:
                errors.append({"id": aid, "type": atype, "error": "truth_table_expr 必须提供非空 output 与 expr"})
            else:
                if out_nm.upper() not in out_ci:
                    errors.append({
                        "id": aid,
                        "type": atype,
                        "error": f"输出端口 {out_nm!r} 不存在；可用输出端口: {available_outputs or '无'}",
                    })
                try:
                    _, expr_vars = parse_bool_expr(expr_s)
                    missing_v = [v for v in sorted(expr_vars) if v.upper() not in in_ci]
                    if missing_v:
                        errors.append({
                            "id": aid,
                            "type": atype,
                            "error": f"表达式中的输入变量 {missing_v} 不在网表 inputs 中；可用输入: {available_inputs or '无'}",
                        })
                except Exception as exc:
                    errors.append({"id": aid, "type": atype, "error": f"布尔表达式语法错误: {exc}"})

        elif atype == "truth_table_rows":
            req_rows = raw_a.get("rows")
            if not isinstance(req_rows, list) or not req_rows:
                errors.append({"id": aid, "type": atype, "error": "truth_table_rows 必须提供非空 rows 数组"})
            else:
                for r_idx, rr in enumerate(req_rows):
                    if not isinstance(rr, dict):
                        errors.append({"id": aid, "type": atype, "error": f"rows[{r_idx}] 必须是对象"})
                        break
                    r_in = rr.get("in") if rr.get("in") is not None else rr.get("inputs")
                    r_out = rr.get("out") if rr.get("out") is not None else rr.get("outputs")
                    if not isinstance(r_in, dict) or not r_in or not isinstance(r_out, dict) or not r_out:
                        errors.append({"id": aid, "type": atype, "error": f"rows[{r_idx}] 必须包含非空 in 与 out"})
                        break
                    bad_in = [k for k in r_in if str(k).upper() not in in_ci]
                    bad_out = [k for k in r_out if str(k).upper() not in out_ci]
                    if bad_in:
                        errors.append({"id": aid, "type": atype, "error": f"rows[{r_idx}] 输入 {bad_in} 不存在；可用输入: {available_inputs or '无'}"})
                        break
                    if bad_out:
                        errors.append({"id": aid, "type": atype, "error": f"rows[{r_idx}] 输出 {bad_out} 不存在；可用输出: {available_outputs or '无'}"})
                        break
                    bad_in_val = [f"{k}={v!r}" for k, v in r_in.items() if isinstance(v, bool) or v not in (0, 1)]
                    bad_out_val = [f"{k}={v!r}" for k, v in r_out.items() if isinstance(v, bool) or v not in valid_logic_vals]
                    if bad_in_val:
                        errors.append({"id": aid, "type": atype, "error": f"rows[{r_idx}] 输入值非法 ({', '.join(bad_in_val)})，必须为 0 或 1"})
                        break
                    if bad_out_val:
                        errors.append({"id": aid, "type": atype, "error": f"rows[{r_idx}] 输出值非法 ({', '.join(bad_out_val)})，必须为 0/1/X/Z"})
                        break

        elif atype == "output_sequence":
            out_nm = str(raw_a.get("output") or "").strip()
            exp_raw = raw_a.get("expected")
            exp_seq = exp_raw.strip() if isinstance(exp_raw, str) else ""
            raw_sampling = raw_a.get("sampling")
            raw_res = raw_a.get("resolution")
            if "contains" in raw_a and not _is_strict_bool(raw_a.get("contains")):
                errors.append({"id": aid, "type": atype, "error": "output_sequence 的 contains 必须是布尔值 (true/false)"})
            elif "offset" in raw_a and (not _is_strict_int(raw_a.get("offset")) or int(raw_a["offset"]) < 0):
                errors.append({"id": aid, "type": atype, "error": "output_sequence 的 offset 必须是非负整数"})
            elif "sampling" in raw_a and (
                not isinstance(raw_sampling, str) or raw_sampling.strip().lower() not in ("contiguous", "filtered")
            ):
                errors.append({"id": aid, "type": atype, "error": "output_sequence 的 sampling 仅支持 'contiguous' 或 'filtered'"})
            elif "resolution" in raw_a and (
                not isinstance(raw_res, str) or raw_res.strip().lower() not in ("cycle", "half_cycle")
            ):
                errors.append({"id": aid, "type": atype, "error": "output_sequence 的 resolution 仅支持 'cycle' 或 'half_cycle'"})
            elif "when_inputs" in raw_a and (not isinstance(raw_a.get("when_inputs"), dict) or not raw_a["when_inputs"]):
                errors.append({"id": aid, "type": atype, "error": "output_sequence 的 when_inputs 必须是非空输入条件字典（如 {'x': 1}）"})
            elif not out_nm or not exp_seq:
                errors.append({"id": aid, "type": atype, "error": "output_sequence 必须提供非空 output 与字符串 expected"})
            elif not all(ch in "01XZxz" for ch in exp_seq):
                errors.append({"id": aid, "type": atype, "error": f"output_sequence 的 expected ({exp_seq!r}) 只能包含 0/1/X/Z 字符"})
            elif out_nm.upper() not in out_ci:
                errors.append({
                    "id": aid,
                    "type": atype,
                    "error": f"输出端口 {out_nm!r} 不存在；可用输出端口: {available_outputs or '无'}",
                })
            elif isinstance(raw_a.get("when_inputs"), dict):
                bad_wi = [k for k in raw_a["when_inputs"].keys() if str(k).upper() not in in_ci]
                if bad_wi:
                    errors.append({
                        "id": aid,
                        "type": atype,
                        "error": f"output_sequence 的 when_inputs 引用了未知输入端口 {bad_wi}；可用输入: {available_inputs or '无'}",
                    })
                else:
                    try:
                        canonicalize_when_inputs(raw_a["when_inputs"])
                    except ValueError as exc_wi:
                        errors.append({
                            "id": aid,
                            "type": atype,
                            "error": f"output_sequence 的 when_inputs 值非法: {exc_wi}",
                        })

        elif atype == "output_vector_sequence":
            raw_outs = raw_a.get("outputs")
            raw_exp = raw_a.get("expected")
            raw_sampling = raw_a.get("sampling")
            raw_res = raw_a.get("resolution")
            if "cycle" in raw_a and not _is_strict_bool(raw_a.get("cycle")):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 cycle 必须是布尔值 (true/false)"})
            elif "contains" in raw_a and not _is_strict_bool(raw_a.get("contains")):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 contains 必须是布尔值 (true/false)"})
            elif "offset" in raw_a and (not _is_strict_int(raw_a.get("offset")) or int(raw_a["offset"]) < 0):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 offset 必须是非负整数"})
            elif "sampling" in raw_a and (
                not isinstance(raw_sampling, str) or raw_sampling.strip().lower() not in ("contiguous", "filtered")
            ):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 sampling 仅支持 'contiguous' 或 'filtered'"})
            elif "resolution" in raw_a and (
                not isinstance(raw_res, str) or raw_res.strip().lower() not in ("cycle", "half_cycle")
            ):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 resolution 仅支持 'cycle' 或 'half_cycle'"})
            elif "when_inputs" in raw_a and (not isinstance(raw_a.get("when_inputs"), dict) or not raw_a["when_inputs"]):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 when_inputs 必须是非空输入条件字典"})
            elif "when_inputs" in raw_a and str(raw_res or "cycle").strip().lower() == "half_cycle":
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 使用 resolution='half_cycle' 时暂不支持 when_inputs"})
            elif not isinstance(raw_outs, list) or len(raw_outs) < 2 or len(raw_outs) > 32 or any(not isinstance(o, str) or not o.strip() for o in raw_outs):
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 的 outputs 必须是包含 2~32 个非空输出端口名的数组"})
            elif len({o.strip().upper() for o in raw_outs}) != len(raw_outs):
                errors.append({"id": aid, "type": atype, "error": f"output_vector_sequence 的 outputs 包含重复端口名: {raw_outs}"})
            elif any(o.strip().upper() not in out_ci for o in raw_outs):
                missing_o = [o for o in raw_outs if o.strip().upper() not in out_ci]
                errors.append({"id": aid, "type": atype, "error": f"output_vector_sequence 引用了不存在的输出端口 {missing_o}；可用输出端口: {available_outputs or '无'}"})
            elif not isinstance(raw_exp, list) or not raw_exp or len(raw_exp) > 256:
                errors.append({"id": aid, "type": atype, "error": "output_vector_sequence 必须提供 1~256 项非空 expected 向量字符串数组（每项长度等于 outputs 数量）"})
            else:
                vec_w = len(raw_outs)
                bad_vec = False
                for v_idx, v_item in enumerate(raw_exp):
                    if not isinstance(v_item, str) or len(v_item.strip()) != vec_w or not all(ch in "01XZxz" for ch in v_item.strip()):
                        errors.append({
                            "id": aid,
                            "type": atype,
                            "error": f"output_vector_sequence expected[{v_idx}] ({v_item!r}) 必须是长度为 {vec_w} 的 0/1/X/Z 字符串",
                        })
                        bad_vec = True
                        break
                if not bad_vec and isinstance(raw_a.get("when_inputs"), dict):
                    bad_wi = [k for k in raw_a["when_inputs"].keys() if str(k).upper() not in in_ci]
                    if bad_wi:
                        errors.append({
                            "id": aid,
                            "type": atype,
                            "error": f"output_vector_sequence 的 when_inputs 引用了未知输入端口 {bad_wi}；可用输入: {available_inputs or '无'}",
                        })
                    else:
                        try:
                            canonicalize_when_inputs(raw_a["when_inputs"])
                        except ValueError as exc_wi:
                            errors.append({"id": aid, "type": atype, "error": f"output_vector_sequence 的 when_inputs 值非法: {exc_wi}"})

        elif atype == "freq_div":
            out_nm = str(raw_a.get("output") or "").strip()
            raw_div = raw_a.get("divisor") if "divisor" in raw_a else raw_a.get("expected")
            if not out_nm:
                errors.append({"id": aid, "type": atype, "error": "freq_div 必须提供非空 output 端口名"})
            elif out_nm.upper() not in out_ci:
                errors.append({"id": aid, "type": atype, "error": f"freq_div 输出端口 {out_nm!r} 不存在；可用输出端口: {available_outputs or '无'}"})
            else:
                dv_frac, target_hc_pre, _ = _parse_exact_half_int_divisor(raw_div)
                if dv_frac is None or target_hc_pre is None:
                    errors.append({
                        "id": aid,
                        "type": atype,
                        "error": f"freq_div 的 divisor ({raw_div!r}) 须在 [1.5, {_MAX_FREQ_DIV}] 区间内且为精确整数或半整数（如 1.5、2、2.5、3.5、4，不允许近似小数或溢出值）",
                    })
                elif "min_periods" in raw_a and (
                    not _is_strict_int(raw_a.get("min_periods"))
                    or raw_a["min_periods"] < 2
                    or raw_a["min_periods"] > _MAX_FREQ_DIV_MIN_PERIODS
                ):
                    errors.append({"id": aid, "type": atype, "error": f"freq_div 的 min_periods 必须是 [2, {_MAX_FREQ_DIV_MIN_PERIODS}] 内的严格整数"})
                elif "require_uniform_edges" in raw_a and not _is_strict_bool(raw_a.get("require_uniform_edges")):
                    errors.append({"id": aid, "type": atype, "error": "freq_div 的 require_uniform_edges 必须是布尔值"})
                elif "require_single_pulse" in raw_a and not _is_strict_bool(raw_a.get("require_single_pulse")):
                    errors.append({"id": aid, "type": atype, "error": "freq_div 的 require_single_pulse 必须是布尔值"})
                else:
                    if "duty_cycle" in raw_a:
                        dc_f = _parse_bounded_rational(
                            raw_a.get("duty_cycle"),
                            low=Fraction(0),
                            high=Fraction(1),
                            low_inclusive=False,
                            high_inclusive=False,
                        )
                        if dc_f is None:
                            errors.append({"id": aid, "type": atype, "error": "freq_div 的 duty_cycle 必须是 (0, 1) 开区间内的有限数值"})
                    if "duty_tolerance" in raw_a:
                        dt_f = _parse_bounded_rational(
                            raw_a.get("duty_tolerance"),
                            low=Fraction(0),
                            high=Fraction(1, 2),
                            low_inclusive=True,
                            high_inclusive=True,
                        )
                        if dt_f is None:
                            errors.append({"id": aid, "type": atype, "error": "freq_div 的 duty_tolerance 必须是 [0, 0.5] 区间内的有限数值（不能为布尔值、负数、inf 或 >0.5）"})

        elif atype in ("period", "state_sequence", "self_start"):
            if not available_regs:
                errors.append({"id": aid, "type": atype, "error": f"当前网表没有时序寄存器，无法使用 {atype} 时序断言"})
            elif atype == "period":
                if "reg" in raw_a:
                    errors.append(dict(id=aid, type=atype, error="period 仅验证全局寄存器周期，不接受 reg。局部范围请用 reg_range"))
                raw_p = raw_a.get("expected")
                if isinstance(raw_p, float) and not raw_p.is_integer() and raw_p > 0:
                    errors.append({
                        "id": aid,
                        "type": atype,
                        "error": (
                            f"period 校验的是寄存器内部整数主循环周期，不能传小数 ({raw_p})；"
                            f"验证输出端的分数分频（如 {raw_p} 分频）请改用 "
                            f"{{'type':'freq_div','output':'<输出名>','divisor':{raw_p}}} 或 output_sequence(resolution='half_cycle')"
                        ),
                    })
                elif not _is_strict_int(raw_p) or raw_p <= 0:
                    errors.append({"id": aid, "type": atype, "error": "period 的 expected 必须是严格正整数（不能为小数、布尔值或字符串）"})
            elif atype == "self_start":
                if "expected" in raw_a and not _is_strict_bool(raw_a.get("expected")):
                    errors.append({"id": aid, "type": atype, "error": "self_start 的 expected 必须是 JSON 布尔值 true/false（不能为字符串）"})
            elif atype == "state_sequence":
                if "cycle" in raw_a and not _is_strict_bool(raw_a.get("cycle")):
                    errors.append({"id": aid, "type": atype, "error": "state_sequence 的 cycle 必须是布尔值 (true/false)"})
                exp_s = raw_a.get("expected")
                if not isinstance(exp_s, list) or not exp_s:
                    errors.append({"id": aid, "type": atype, "error": "state_sequence 必须提供非空 expected 状态数组"})
                else:
                    for s_idx, item in enumerate(exp_s):
                        if not isinstance(item, str) or not item or not all(ch in "01XZxz" for ch in item):
                            errors.append({"id": aid, "type": atype, "error": f"state_sequence expected[{s_idx}] ({item!r}) 必须是非空 0/1/X/Z 状态字符串"})
                            break
                        if total_reg_bits > 0 and len(item) != total_reg_bits:
                            errors.append({
                                "id": aid,
                                "type": atype,
                                "error": f"state_sequence expected[{s_idx}] 长度为 {len(item)}，但当前网表总寄存器位宽为 {total_reg_bits} 位",
                            })
                            break

        elif atype in ("reset_state", "initial_state"):
            req_outs = raw_a.get("outputs") if isinstance(raw_a.get("outputs"), dict) else {}
            req_regs = raw_a.get("regs") if isinstance(raw_a.get("regs"), dict) else {}
            req_exp = raw_a.get("expected") if isinstance(raw_a.get("expected"), dict) else {}
            if not req_outs and not req_regs and not req_exp:
                errors.append({"id": aid, "type": atype, "error": f"{atype} 必须提供非空 outputs、regs 或 expected"})
            else:
                for ok_k in req_outs:
                    if str(ok_k).upper() not in out_ci:
                        errors.append({"id": aid, "type": atype, "error": f"输出端口 {ok_k!r} 不存在；可用输出: {available_outputs or '无'}"})
                for rk in req_regs:
                    if str(rk).upper() not in reg_ci:
                        errors.append({"id": aid, "type": atype, "error": f"寄存器 {rk!r} 不存在；可用寄存器: {sorted(available_regs.keys()) or '无'}"})
                for ek in req_exp:
                    eku = str(ek).upper()
                    if eku not in reg_ci and eku not in out_ci:
                        errors.append({
                            "id": aid,
                            "type": atype,
                            "error": f"信号 {ek!r} 不存在；可用寄存器: {sorted(available_regs.keys()) or '无'}，可用输出: {available_outputs or '无'}",
                        })

    supported_assertions = _supported_assertions_for_observables(
        has_regs=bool(available_regs),
        has_displays=bool(available_displays),
        has_outputs=bool(available_outputs),
    )
    if errors:
        return {
            "ok": False,
            "code": "ASSERTION_BINDING_ERROR",
            "errors": errors,
            "available_regs": {k: f"{w}-bit (0..{(1 << w) - 1})" for k, w in sorted(available_regs.items())},
            "available_outputs": available_outputs,
            "available_inputs": available_inputs,
            "available_displays": available_displays,
            "available_observables": {
                "outputs": available_outputs,
                "registers": sorted(available_regs.keys()),
                "displays": available_displays,
                "inputs": available_inputs,
            },
            "supported_assertions": supported_assertions,
        }
    return {"ok": True}


def evaluate_spec_assertions(
    sim_res: dict[str, Any],
    assertions: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Independently evaluate declarative functional assertions against simulator output.

    Strict anti-false-pass guarantees:
      - Missing required assertion fields ALWAYS fail/inconclusive (never 0-check PASS).
      - Truncated truth tables (e.g. >6 inputs capped at 64 rows) return INCONCLUSIVE unless allow_partial=True.
      - reset_state requires a genuine reset phase (phase == 'reset'); use initial_state for run[0].
    """
    if not isinstance(assertions, list) or not assertions:
        return None

    results: list[dict[str, Any]] = []
    passed_n = 0
    failed_n = 0
    inconclusive_n = 0
    first_failure: dict[str, Any] | None = None

    tt = sim_res.get("truth_table") if isinstance(sim_res.get("truth_table"), list) else []
    sim_inputs = sim_res.get("inputs") if isinstance(sim_res.get("inputs"), list) else []
    states = sim_res.get("states") if isinstance(sim_res.get("states"), list) else []
    run_states = [s for s in states if isinstance(s, dict) and s.get("phase") == "run"]
    reset_states = [s for s in states if isinstance(s, dict) and s.get("phase") == "reset"]
    seqs = sim_res.get("sequences") if isinstance(sim_res.get("sequences"), dict) else {}
    ci = sim_res.get("cycle_info") if isinstance(sim_res.get("cycle_info"), dict) else {}
    ss = sim_res.get("self_start") if isinstance(sim_res.get("self_start"), dict) else None

    for idx, raw_a in enumerate(assertions, 1):
        aid = f"A{idx}"
        if not isinstance(raw_a, dict):
            inconclusive_n += 1
            results.append({"id": aid, "status": "INCONCLUSIVE", "error": "断言必须是 JSON 对象"})
            continue
        atype = str(raw_a.get("type") or "").strip().lower()
        entry: dict[str, Any] = {"id": aid, "type": atype}

        try:
            if atype == "truth_table_expr":
                out_nm = str(raw_a.get("output") or "").strip()
                expr_s = str(raw_a.get("expr") or "").strip()
                allow_partial = bool(raw_a.get("allow_partial", False))
                if not out_nm or not expr_s:
                    entry.update({"status": "FAIL", "reason": "truth_table_expr 必须提供非空 output 与 expr"})
                elif not tt:
                    entry.update({"status": "INCONCLUSIVE", "reason": "当前仿真未产出组合真值表"})
                else:
                    ast, expr_vars = parse_bool_expr(expr_s)
                    bad = None
                    checked_rows = 0
                    skipped_rows = 0
                    seen_combos: set[tuple[tuple[str, int], ...]] = set()
                    for r in tt:
                        in_map = r.get("inputs") or {}
                        out_map = r.get("outputs") or {}
                        found_o, act_v = _lookup_key_ci(out_map, out_nm)
                        if not found_o:
                            entry.update({"status": "FAIL", "reason": f"输出端口 {out_nm!r} 不存在"})
                            bad = {"output": out_nm, "error": "missing_output"}
                            break
                        if any(v not in (0, 1) for v in in_map.values()):
                            skipped_rows += 1
                            continue
                        clean_in = {k: int(v) for k, v in in_map.items()}
                        exp_v = eval_bool_ast(ast, clean_in)
                        checked_rows += 1
                        seen_combos.add(tuple(sorted((k.upper(), v) for k, v in clean_in.items())))
                        if act_v != exp_v:
                            bad = {"inputs": clean_in, "output": out_nm, "expected": exp_v, "actual": act_v}
                            break
                    if bad is not None:
                        if "status" not in entry:
                            entry.update({"status": "FAIL", "checked_rows": checked_rows, "skipped_rows": skipped_rows, "counterexample": bad})
                    elif checked_rows == 0:
                        entry.update({"status": "INCONCLUSIVE", "checked_rows": 0, "skipped_rows": skipped_rows, "reason": "没有可检验的确定二值输入行"})
                    else:
                        expected_full = (1 << len(sim_inputs)) if sim_inputs else checked_rows
                        coverage_complete = (skipped_rows == 0) and (len(seen_combos) >= expected_full)
                        if not coverage_complete and not allow_partial:
                            entry.update({
                                "status": "INCONCLUSIVE",
                                "checked_rows": checked_rows,
                                "skipped_rows": skipped_rows,
                                "expected_full_rows": expected_full,
                                "coverage_complete": False,
                                "reason": f"真值表仅覆盖 {len(seen_combos)}/{expected_full} 种组合（输入被截断或含未知值），无法宣称穷举 SPEC_PASS",
                            })
                        else:
                            entry.update({
                                "status": "PASS",
                                "checked_rows": checked_rows,
                                "skipped_rows": skipped_rows,
                                "coverage_complete": coverage_complete,
                            })

            elif atype == "truth_table_rows":
                req_rows = raw_a.get("rows")
                if not isinstance(req_rows, list) or not req_rows:
                    entry.update({"status": "FAIL", "reason": "truth_table_rows 必须提供非空 rows 数组"})
                elif not tt:
                    entry.update({"status": "INCONCLUSIVE", "reason": "当前仿真未产出组合真值表"})
                else:
                    bad = None
                    checked_checks = 0
                    for r_idx, rr in enumerate(req_rows):
                        if not isinstance(rr, dict):
                            bad = {"row_index": r_idx, "reason": "row 必须是对象"}
                            break
                        r_in = rr.get("in") if rr.get("in") is not None else rr.get("inputs")
                        r_out = rr.get("out") if rr.get("out") is not None else rr.get("outputs")
                        if not isinstance(r_in, dict) or not r_in or not isinstance(r_out, dict) or not r_out:
                            bad = {"row_index": r_idx, "reason": "truth_table_rows 每行必须包含非空 in 与 out"}
                            break
                        matched_rows = [
                            row for row in tt
                            if all(
                                (_lookup_key_ci(row.get("inputs") or {}, k)[0]
                                 and _lookup_key_ci(row.get("inputs") or {}, k)[1] == v)
                                for k, v in r_in.items()
                            )
                        ]
                        if not matched_rows:
                            bad = {"inputs": r_in, "reason": "真值表中未覆盖该输入向量"}
                            break
                        for mrow in matched_rows:
                            for ok_k, exp_v in r_out.items():
                                found_o, act_v = _lookup_key_ci(mrow.get("outputs") or {}, ok_k)
                                if not found_o:
                                    bad = {"inputs": mrow.get("inputs"), "output": ok_k, "reason": f"输出端口 {ok_k!r} 不存在"}
                                    break
                                checked_checks += 1
                                if act_v != exp_v:
                                    bad = {"inputs": mrow.get("inputs"), "output": ok_k, "expected": exp_v, "actual": act_v}
                                    break
                            if bad:
                                break
                        if bad:
                            break
                    if bad is not None:
                        entry.update({"status": "FAIL", "counterexample": bad})
                    elif checked_checks == 0:
                        entry.update({"status": "INCONCLUSIVE", "reason": "未执行任何有效行比对"})
                    else:
                        entry.update({"status": "PASS", "checked_rows": len(req_rows), "checked_assertions": checked_checks})

            elif atype == "period":
                raw_exp_p = raw_a.get("expected")
                if not _is_strict_int(raw_exp_p) or raw_exp_p <= 0:
                    entry.update({"status": "FAIL", "reason": "period 的 expected 必须是严格正整数"})
                else:
                    exp_p = raw_exp_p
                    act_p = ci.get("period")
                    act_mc = [str(x) for x in (ci.get("main_cycle") or [])]
                    if ci.get("inconclusive_reason") and act_p is not None:
                        entry.update({"status": "INCONCLUSIVE", "expected": exp_p, "actual": None,
                                      "reason": str(ci["inconclusive_reason"])})
                    elif sim_res.get("has_unknown_states") or any(("X" in s or "Z" in s) for s in act_mc):
                        entry.update({"status": "INCONCLUSIVE", "expected": exp_p, "actual": None, "reason": "检测到未知态 (X/Z) 循环，无法认定有效周期"})
                    elif act_p is None:
                        inc_why = ci.get("inconclusive_reason")
                        cyc_val = ci.get("cycles")
                        short_cyc = isinstance(cyc_val, int) and cyc_val <= exp_p
                        is_unobservable = bool(
                            inc_why
                            or short_cyc
                        )
                        st_k = "INCONCLUSIVE" if is_unobservable else "FAIL"
                        reason_msg = (
                            f"当前仿真存在 {inc_why}，无法在非自治/非均匀轨迹上判定主循环周期"
                            if inc_why
                            else (
                                f"仿真周期数 ({cyc_val}) 不足，至少需要 > {exp_p} 拍才能观察到周期 {exp_p} 的闭环"
                                if short_cyc
                                else "未能检测到有效确定主循环周期（可能含未知态 X/Z、cycles 不足或未形成循环）"
                            )
                        )
                        entry.update({"status": st_k, "expected": exp_p, "actual": None, "reason": reason_msg})
                    elif int(act_p) == exp_p:
                        entry.update({"status": "PASS", "period": int(act_p)})
                    else:
                        act_i = int(act_p)
                        frac_note = ""
                        opm = sim_res.get("output_period_metrics") if isinstance(sim_res.get("output_period_metrics"), dict) else {}
                        frac_outs = [
                            f"{k}={v.get('clock_cycle_period')}T({v.get('half_cycle_period')}半周期)"
                            for k, v in opm.items()
                            if isinstance(v, dict) and v.get("is_fractional")
                        ]
                        if frac_outs:
                            frac_note = f"；同时观测到输出端存在分数周期 {', '.join(frac_outs[:4])}（可用 freq_div 断言校验）"
                        entry.update({
                            "status": "FAIL",
                            "expected": exp_p,
                            "actual": act_i,
                            "reason": (
                                f"period 校验的是全部寄存器的内部主循环周期（实测 {act_i}，期望 {exp_p}），"
                                f"并非外部输出周期；请对照题意核对计数器反馈/清零接线或断言目标{frac_note}。"
                            ),
                        })

            elif atype in ("reg_range", "reg_bounds"):
                reg_id = str(raw_a.get("reg") or "").strip()
                raw_mn, raw_mx = raw_a.get("min"), raw_a.get("max")
                if not reg_id or not _is_strict_int(raw_mn) or not _is_strict_int(raw_mx):
                    entry.update({"status": "FAIL", "reason": f"{atype} 断言必须提供 reg 以及严格整数 min 与 max"})
                else:
                    exp_min = raw_mn
                    exp_max = raw_mx
                    vals: list[int] = []
                    unknown_cnt = 0
                    found_any = False
                    for st in run_states:
                        regs = st.get("regs") or {}
                        found_r, rv = _lookup_key_ci(regs, reg_id)
                        if found_r:
                            found_any = True
                            iv = _parse_bits_int(rv)
                            if iv is not None:
                                vals.append(iv)
                            else:
                                unknown_cnt += 1
                    if not found_any:
                        entry.update({"status": "INCONCLUSIVE", "reason": f"未在运行阶段时序状态中找到寄存器 {reg_id!r}"})
                    elif unknown_cnt > 0:
                        entry.update({
                            "status": "FAIL",
                            "reg": reg_id,
                            "unknown_ticks": unknown_cnt,
                            "reason": f"寄存器 {reg_id} 存在 {unknown_cnt} 拍未知态 (X/Z)，禁止跳过未知态判通过",
                        })
                    elif not vals:
                        entry.update({"status": "INCONCLUSIVE", "reason": f"寄存器 {reg_id!r} 无有效采样"})
                    else:
                        act_min, act_max = min(vals), max(vals)
                        ok_cond = (act_min == exp_min and act_max == exp_max) if atype == "reg_range" else (act_min >= exp_min and act_max <= exp_max)
                        if ok_cond:
                            entry.update({"status": "PASS", "reg": reg_id, "min": act_min, "max": act_max})
                        else:
                            entry.update({
                                "status": "FAIL",
                                "reg": reg_id,
                                "expected": [exp_min, exp_max],
                                "actual": [act_min, act_max],
                            })

            elif atype == "reg_coverage":
                reg_id = str(raw_a.get("reg") or "").strip()
                vals_arg = raw_a.get("values")
                if vals_arg is not None and isinstance(vals_arg, list) and vals_arg and all(_is_strict_int(x) for x in vals_arg):
                    req_set = set(vals_arg)
                elif _is_strict_int(raw_a.get("min")) and _is_strict_int(raw_a.get("max")) and raw_a["min"] <= raw_a["max"]:
                    req_set = set(range(raw_a["min"], raw_a["max"] + 1))
                else:
                    req_set = set()
                if not reg_id or not req_set:
                    entry.update({"status": "FAIL", "reason": "reg_coverage 需提供 reg 以及合法 values 或 [min, max]"})
                else:
                    seen_vals: set[int] = set()
                    unknown_cnt = 0
                    found_any = False
                    for st in run_states:
                        found_r, rv = _lookup_key_ci(st.get("regs") or {}, reg_id)
                        if found_r:
                            found_any = True
                            iv = _parse_bits_int(rv)
                            if iv is None:
                                unknown_cnt += 1
                            else:
                                seen_vals.add(iv)
                    if not found_any:
                        entry.update({"status": "INCONCLUSIVE", "reason": f"未在运行阶段找到寄存器 {reg_id!r}"})
                    elif unknown_cnt > 0:
                        entry.update({"status": "FAIL", "reg": reg_id, "unknown_ticks": unknown_cnt, "reason": f"寄存器 {reg_id} 存在 {unknown_cnt} 拍未知态 (X/Z)"})
                    else:
                        missing = sorted(req_set - seen_vals)
                        extra = sorted(seen_vals - req_set) if bool(raw_a.get("exact", False)) else []
                        if not missing and not extra:
                            entry.update({"status": "PASS", "reg": reg_id, "covered": len(req_set)})
                        else:
                            entry.update({"status": "FAIL", "reg": reg_id, "missing": missing[:16], "unexpected": extra[:16]})

            elif atype == "cross_transition":
                src_r = str(raw_a.get("source") or "").strip()
                tgt_r = str(raw_a.get("target") or "").strip()
                fr_v, to_v = raw_a.get("from"), raw_a.get("to")
                delta_v = raw_a.get("expect_delta", 1)
                mod_v = raw_a.get("mod")
                only_on_trig = bool(raw_a.get("require_only_on_trigger", True))
                closing_s = sim_res.get("closing_sample") if isinstance(sim_res.get("closing_sample"), dict) else None
                trans_states = list(run_states) + ([closing_s] if (run_states and closing_s is not None) else [])
                if not src_r or not tgt_r or not _is_strict_int(fr_v) or not _is_strict_int(to_v) or not _is_strict_int(delta_v) or delta_v == 0:
                    entry.update({"status": "FAIL", "reason": "cross_transition 参数不完整或 expect_delta 为 0"})
                elif mod_v is not None and (not _is_strict_int(mod_v) or mod_v < 2 or delta_v % mod_v == 0):
                    entry.update({"status": "FAIL", "reason": "cross_transition 的 mod 须 >=2 且 expect_delta 不能为 mod 整数倍"})
                elif len(trans_states) < 2:
                    entry.update({"status": "INCONCLUSIVE", "reason": "运行阶段采样少于 2 拍，无法验证跨寄存器转移"})
                else:
                    matched_triggers = 0
                    bad_ce: dict[str, Any] | None = None
                    missing_sample_tick: int | None = None
                    found_both = False
                    for t in range(1, len(trans_states)):
                        r_prev = trans_states[t - 1].get("regs") or {}
                        r_cur = trans_states[t].get("regs") or {}
                        fs0, sv0 = _lookup_key_ci(r_prev, src_r)
                        fs1, sv1 = _lookup_key_ci(r_cur, src_r)
                        ft0, tv0 = _lookup_key_ci(r_prev, tgt_r)
                        ft1, tv1 = _lookup_key_ci(r_cur, tgt_r)
                        if not (fs0 and fs1 and ft0 and ft1):
                            if missing_sample_tick is None:
                                missing_sample_tick = t
                            continue
                        found_both = True
                        si0, si1 = _parse_bits_int(sv0), _parse_bits_int(sv1)
                        ti0, ti1 = _parse_bits_int(tv0), _parse_bits_int(tv1)
                        if None in (si0, si1, ti0, ti1):
                            bad_ce = {"tick": t, "reason": "存在未知态 X/Z", "before": {src_r: sv0, tgt_r: tv0}, "after": {src_r: sv1, tgt_r: tv1}}
                            break
                        triggered = (si0 == fr_v and si1 == to_v)
                        if triggered:
                            matched_triggers += 1
                            exp_next = (ti0 + delta_v) % mod_v if _is_strict_int(mod_v) and mod_v >= 2 else (ti0 + delta_v)
                            if ti1 != exp_next:
                                bad_ce = {
                                    "tick": t,
                                    "reason": f"{src_r} 发生 {fr_v}→{to_v} 时，期望 {tgt_r} 从 {ti0} 变为 {exp_next}，实际为 {ti1}",
                                    "before": {src_r: si0, tgt_r: ti0},
                                    "after": {src_r: si1, tgt_r: ti1},
                                }
                                break
                        elif only_on_trig and ti1 != ti0:
                            bad_ce = {
                                "tick": t,
                                "reason": f"{src_r} 未发生 {fr_v}→{to_v}（实际 {si0}→{si1}），但 {tgt_r} 意外从 {ti0} 跳变为 {ti1}（疑似提前进位或未受控时钟）",
                                "before": {src_r: si0, tgt_r: ti0},
                                "after": {src_r: si1, tgt_r: ti1},
                            }
                            break
                    if not found_both:
                        entry.update({"status": "INCONCLUSIVE", "reason": f"未在状态序列中同时找到 {src_r!r} 与 {tgt_r!r}"})
                    elif bad_ce is not None:
                        entry.update({"status": "FAIL", "counterexample": bad_ce, "matched_triggers": matched_triggers})
                    elif missing_sample_tick is not None:
                        entry.update({"status": "INCONCLUSIVE", "reason": f"第 {missing_sample_tick} 拍缺少 {src_r}/{tgt_r} 寄存器采样，禁止跳过残缺采样判通过"})
                    elif matched_triggers == 0:
                        entry.update({"status": "INCONCLUSIVE", "reason": f"仿真周期内从未观察到 {src_r} 发生 {fr_v}→{to_v} 触发沿，请增加 cycles"})
                    else:
                        entry.update({"status": "PASS", "matched_triggers": matched_triggers})

            elif atype == "display_sequence":
                obs = sim_res.get("observables") if isinstance(sim_res.get("observables"), dict) else None
                if not obs or not obs.get("has_displays"):
                    entry.update({"status": "INCONCLUSIVE", "reason": "当前仿真未观测到 SEG7 数码管显示数据"})
                else:
                    disp_order = list(obs.get("display_order") or [])
                    req_disps = raw_a.get("displays")
                    dup_disp_err: str | None = None
                    if isinstance(req_disps, list) and req_disps:
                        d_lookup = {d.upper(): d for d in disp_order}
                        norm_rd = [str(d).strip().upper() for d in req_disps]
                        if len(norm_rd) != len(set(norm_rd)):
                            dup_disp_err = f"display_sequence 的 displays 包含重复数码管 ID: {req_disps}"
                        sel_disps = [d_lookup.get(nd, str(d).strip()) for d, nd in zip(req_disps, norm_rd)]
                    else:
                        sel_disps = disp_order
                    # P1-06: Unified observable sampling across BOTH sequential (run_states) and combinational (obs.display_samples)!
                    actual_seq: list[str] = []
                    if run_states:
                        for st in run_states:
                            st_obs = (st.get("observables") or {}).get("displays") or {}
                            actual_seq.append("".join(str(st_obs.get(d, "?")) for d in sel_disps))
                    elif isinstance(obs.get("display_samples"), list) and obs["display_samples"]:
                        for srow in obs["display_samples"]:
                            if isinstance(srow, dict):
                                actual_seq.append("".join(str(srow.get(d, "?")) for d in sel_disps))
                    elif isinstance(obs.get("display_sequence"), list) and sel_disps == disp_order:
                        actual_seq = [str(x) for x in obs["display_sequence"]]

                    dec_only = bool(raw_a.get("decimal_only", False))
                    allow_blank = bool(raw_a.get("allow_blank", False))
                    allow_non_dec = bool(raw_a.get("allow_non_decimal", False))
                    offset = int(raw_a.get("offset") or 0)
                    exp_seq_raw = raw_a.get("expected")
                    at_ticks_raw = raw_a.get("at_ticks")
                    counter_spec_raw = raw_a.get("counter_spec")
                    bad_d: dict[str, Any] | None = {"reason": dup_disp_err} if dup_disp_err else None
                    inc_reason: str | None = None
                    seq_checked_ticks = 0
                    seq_start_tick: int | None = None
                    seq_end_tick: int | None = None
                    seq_distinct_vals = 0
                    has_full_seq_check = False
                    at_ticks_checked = 0
                    at_min_tick: int | None = None
                    at_max_tick: int | None = None
                    at_distinct_vals = 0

                    if bad_d is not None:
                        pass
                    elif not actual_seq:
                        inc_reason = "未采集到有效数码管观测样本"
                    else:
                        # P1-08: When multiple checks (expected / counter_spec / at_ticks / decimal_only) are specified, evaluate ALL additively!
                        if isinstance(exp_seq_raw, list) and exp_seq_raw:
                            if offset + len(exp_seq_raw) > len(actual_seq):
                                inc_reason = f"显示观测长度 ({len(actual_seq)}) 短于断言要求 ({offset + len(exp_seq_raw)})"
                            else:
                                norm_exp_vals: set[str] = set()
                                for idx_e, raw_exp_str in enumerate(exp_seq_raw):
                                    t_idx = offset + idx_e
                                    norm_exp = str(raw_exp_str).strip().replace(":", "").replace(" ", "")
                                    norm_exp_vals.add(norm_exp)
                                    act_s = actual_seq[t_idx]
                                    if act_s != norm_exp:
                                        bad_d = {"tick": t_idx, "expected": str(raw_exp_str), "actual": act_s, "displays": sel_disps}
                                        break
                                if bad_d is None:
                                    has_full_seq_check = True
                                    seq_checked_ticks = max(seq_checked_ticks, len(exp_seq_raw))
                                    seq_start_tick = offset if seq_start_tick is None else min(seq_start_tick, offset)
                                    seq_end_tick = max(seq_end_tick or 0, offset + len(exp_seq_raw))
                                    seq_distinct_vals = max(seq_distinct_vals, len(norm_exp_vals))

                        if bad_d is None and inc_reason is None and counter_spec_raw is not None:
                            norm_cs, cs_err = _parse_display_counter_spec(counter_spec_raw, display_count=len(sel_disps))
                            if cs_err or norm_cs is None:
                                bad_d = {"reason": cs_err or "counter_spec 格式无效"}
                            else:
                                avail_after_off = len(actual_seq) - offset
                                req_ticks = norm_cs["ticks"] if norm_cs["ticks"] is not None else avail_after_off
                                if req_ticks < 2 or offset + req_ticks > len(actual_seq):
                                    inc_reason = f"显示观测长度 ({len(actual_seq)}) 短于 counter_spec 要求 ({offset + max(2, req_ticks)})"
                                else:
                                    gen_seq = _generate_counter_spec_sequence(norm_cs, req_ticks)
                                    for idx_g, exp_g in enumerate(gen_seq):
                                        t_idx = offset + idx_g
                                        act_s = actual_seq[t_idx]
                                        if act_s != exp_g:
                                            bad_d = {"tick": t_idx, "expected": exp_g, "actual": act_s, "displays": sel_disps}
                                            break
                                    if bad_d is None:
                                        has_full_seq_check = True
                                        seq_checked_ticks = max(seq_checked_ticks, req_ticks)
                                        seq_start_tick = offset if seq_start_tick is None else min(seq_start_tick, offset)
                                        seq_end_tick = max(seq_end_tick or 0, offset + req_ticks)
                                        seq_distinct_vals = max(seq_distinct_vals, len(set(gen_seq)))

                        if bad_d is None and inc_reason is None and at_ticks_raw is not None:
                            parsed_at, at_err = _parse_display_at_ticks(at_ticks_raw)
                            if at_err or not parsed_at:
                                bad_d = {"reason": at_err or "at_ticks 格式无效"}
                            else:
                                max_t = max(parsed_at.keys())
                                if max_t >= len(actual_seq):
                                    inc_reason = f"显示观测长度 ({len(actual_seq)}) 短于 at_ticks 最大拍索引 ({max_t + 1})"
                                else:
                                    norm_at_vals: set[str] = set()
                                    for t_idx in sorted(parsed_at.keys()):
                                        raw_exp_str = parsed_at[t_idx]
                                        norm_exp = raw_exp_str.strip().replace(":", "").replace(" ", "")
                                        norm_at_vals.add(norm_exp)
                                        act_s = actual_seq[t_idx]
                                        if act_s != norm_exp:
                                            bad_d = {"tick": t_idx, "expected": raw_exp_str, "actual": act_s, "displays": sel_disps}
                                            break
                                    if bad_d is None:
                                        at_ticks_checked = len(parsed_at)
                                        at_min_tick = min(parsed_at.keys())
                                        at_max_tick = max_t
                                        at_distinct_vals = len(norm_at_vals)

                        if bad_d is None and inc_reason is None and dec_only:
                            d_stats = obs.get("displays") or {}
                            for d_id in sel_disps:
                                ds = d_stats.get(d_id) or {}
                                if ds.get("unknown_ticks", 0) > 0:
                                    bad_d = {"display": d_id, "reason": "数码管出现未知电平 (X/Z)", "first": ds.get("first_unknown")}
                                    break
                                if ds.get("invalid_seg_ticks", 0) > 0:
                                    bad_d = {"display": d_id, "reason": "数码管出现未识别段码", "first": ds.get("first_invalid_seg")}
                                    break
                                if not allow_non_dec and ds.get("non_decimal_ticks", 0) > 0:
                                    bad_d = {"display": d_id, "reason": "数码管在有效显示阶段出现非十进制特殊段码 (BCD 10..14)", "first": ds.get("first_non_decimal")}
                                    break
                                if not allow_blank and ds.get("blank_ticks", 0) > 0:
                                    bad_d = {"display": d_id, "reason": "数码管出现意外消隐（若刻意使用消隐请传 allow_blank=true）", "blank_ticks": ds.get("blank_ticks")}
                                    break
                                # P1-08: Full-duration lamp_test (zero normal decimal ticks) must NOT pass decimal_only!
                                if ds.get("decimal_ticks", 0) == 0 and not (allow_blank and ds.get("blank_ticks", 0) > 0) and not (allow_non_dec and ds.get("non_decimal_ticks", 0) > 0):
                                    bad_d = {"display": d_id, "reason": "数码管全程未出现有效正常十进制显示（如全程处于灯测试 LT_N=0 或未选通）"}
                                    break
                        if not (isinstance(exp_seq_raw, list) and exp_seq_raw) and at_ticks_raw is None and counter_spec_raw is None and not dec_only:
                            bad_d = {"reason": "display_sequence 必须提供 expected、at_ticks、counter_spec 之一或 decimal_only=true"}

                    if inc_reason is not None:
                        entry.update({"status": "INCONCLUSIVE", "reason": inc_reason, "displays": sel_disps})
                    elif bad_d is not None:
                        entry.update({"status": "FAIL", "counterexample": bad_d, "displays": sel_disps})
                    else:
                        checked_ticks_out = (
                            seq_checked_ticks
                            if has_full_seq_check
                            else (at_ticks_checked if at_ticks_checked > 0 else len(actual_seq))
                        )
                        start_tick_out = (
                            int(seq_start_tick or 0)
                            if has_full_seq_check
                            else (int(at_min_tick or 0) if at_ticks_checked > 0 else 0)
                        )
                        end_tick_out = (
                            int(seq_end_tick or 0)
                            if has_full_seq_check
                            else ((int(at_max_tick or 0) + 1) if at_ticks_checked > 0 else len(actual_seq))
                        )
                        distinct_out = (
                            seq_distinct_vals
                            if has_full_seq_check
                            else (at_distinct_vals if at_ticks_checked > 0 else 0)
                        )
                        entry.update({
                            "status": "PASS",
                            "checked_ticks": checked_ticks_out,
                            "checked_start_tick": start_tick_out,
                            "checked_end_tick_exclusive": end_tick_out,
                            "distinct_expected_values": distinct_out,
                            "displays": sel_disps,
                            "covers_all_displays": (len(sel_disps) == len(disp_order) and set(sel_disps) == set(disp_order)),
                            "has_expected_sequence": has_full_seq_check,
                        })

            elif atype == "output_sequence":
                out_nm = str(raw_a.get("output") or "").strip()
                exp_seq = str(raw_a.get("expected") or "").strip().upper()
                contains = bool(raw_a.get("contains", True))
                raw_offset = raw_a.get("offset", 0)
                raw_sampling = raw_a.get("sampling", "contiguous")
                raw_res = raw_a.get("resolution", "cycle")
                raw_wi = raw_a.get("when_inputs")
                param_err: str | None = None
                offset = 0
                sampling_mode = "contiguous"
                resolution_mode = "cycle"
                norm_wi: dict[str, int] | None = None
                if not out_nm or not exp_seq:
                    param_err = "output_sequence 断言必须提供非空 output 与 expected"
                elif "contains" in raw_a and not _is_strict_bool(raw_a["contains"]):
                    param_err = "output_sequence 的 contains 必须是布尔值"
                elif "offset" in raw_a and (not _is_strict_int(raw_offset) or int(raw_offset) < 0):
                    param_err = "output_sequence 的 offset 必须是非负整数"
                elif "sampling" in raw_a and (
                    not isinstance(raw_sampling, str) or raw_sampling.strip().lower() not in ("contiguous", "filtered")
                ):
                    param_err = "output_sequence 的 sampling 仅支持 'contiguous' 或 'filtered'"
                elif "resolution" in raw_a and (
                    not isinstance(raw_res, str) or raw_res.strip().lower() not in ("cycle", "half_cycle")
                ):
                    param_err = "output_sequence 的 resolution 仅支持 'cycle' 或 'half_cycle'"
                elif "when_inputs" in raw_a:
                    if not isinstance(raw_wi, dict) or not raw_wi:
                        param_err = "output_sequence 的 when_inputs 必须是非空输入条件字典"
                    else:
                        try:
                            norm_wi = canonicalize_when_inputs(raw_wi)
                        except ValueError as exc_wi:
                            param_err = f"output_sequence 的 when_inputs 值非法: {exc_wi}"
                if param_err is None:
                    offset = int(raw_offset) if "offset" in raw_a else 0
                    sampling_mode = str(raw_sampling).strip().lower() if "sampling" in raw_a else "contiguous"
                    resolution_mode = str(raw_res).strip().lower() if "resolution" in raw_a else "cycle"

                if param_err is not None:
                    entry.update({"status": "FAIL", "param_error": True, "reason": param_err})
                else:
                    src_seqs = (
                        (sim_res.get("half_cycle_sequences") if isinstance(sim_res.get("half_cycle_sequences"), dict) else {})
                        if resolution_mode == "half_cycle"
                        else seqs
                    )
                    if resolution_mode == "half_cycle" and not src_seqs:
                        entry.update({
                            "status": "INCONCLUSIVE",
                            "output": out_nm,
                            "resolution": "half_cycle",
                            "reason": "当前仿真未生成半周期序列（仅自动时钟时序仿真支持 resolution='half_cycle'）",
                        })
                        results.append(entry)
                        continue
                    found_s, raw_s = _lookup_key_ci(src_seqs, out_nm)
                    if not found_s:
                        entry.update({"status": "FAIL", "param_error": True, "reason": f"输出 {out_nm!r} 不存在"})
                    else:
                        run_states_all = [
                            st for st in (sim_res.get("states") or [])
                            if isinstance(st, dict) and st.get("phase") == "run"
                        ]
                        if resolution_mode == "half_cycle":
                            # Expand each full-cycle run state into its 2 chronological half-cycles [CLK=0, CLK=1]
                            hc_states_all: list[dict[str, Any]] = []
                            raw_hc_u = str(raw_s or "").upper()
                            for c_idx, st_c in enumerate(run_states_all):
                                for ph in (0, 1):
                                    hc_i = c_idx * 2 + ph
                                    if hc_i >= len(raw_hc_u):
                                        break
                                    hc_states_all.append({
                                        "cycle": st_c.get("cycle"),
                                        "half_cycle": hc_i,
                                        "clk_phase": ph,
                                        "inputs": st_c.get("inputs") or {},
                                        "outputs": {out_nm: raw_hc_u[hc_i]},
                                        "regs": st_c.get("regs") or {},
                                    })
                            run_states_all = hc_states_all

                        def _build_fail_diag(
                            sub_items: list[tuple[int, dict[str, Any] | None, str]],
                            act_s: str,
                        ) -> dict[str, Any]:
                            fi: dict[str, Any] = {
                                "status": "FAIL",
                                "output": out_nm,
                                "expected": exp_seq,
                                "actual_prefix": act_s[:48],
                                "actual_len": len(act_s),
                                "sampling": sampling_mode,
                            }
                            if norm_wi:
                                fi["when_inputs"] = norm_wi
                            if offset > 0:
                                fi["offset"] = offset
                            mm_idx = next(
                                (k for k in range(min(len(exp_seq), len(act_s))) if exp_seq[k] != act_s[k]),
                                min(len(exp_seq), len(act_s)),
                            )
                            fi["first_mismatch_idx"] = mm_idx
                            if mm_idx < len(exp_seq):
                                fi["expected_bit"] = exp_seq[mm_idx]
                            if mm_idx < len(act_s):
                                fi["actual_bit"] = act_s[mm_idx]
                            if mm_idx < len(sub_items) and isinstance(sub_items[mm_idx][1], dict):
                                mm_st = sub_items[mm_idx][1]
                                fi["mismatch_cycle"] = mm_st.get("cycle")
                                fi["inputs_at_mismatch"] = mm_st.get("inputs")
                                fi["regs_at_mismatch"] = mm_st.get("regs")
                            return fi

                        def _eval_seg(
                            seg_items: list[tuple[int, dict[str, Any] | None, str]],
                        ) -> tuple[str, dict[str, Any]]:
                            if offset >= len(seg_items):
                                return (
                                    "INCONCLUSIVE",
                                    {
                                        "status": "INCONCLUSIVE",
                                        "output": out_nm,
                                        "expected": exp_seq,
                                        "actual_len": len(seg_items),
                                        "sampling": sampling_mode,
                                        **({"when_inputs": norm_wi} if norm_wi else {}),
                                        **({"offset": offset} if offset > 0 else {}),
                                        "reason": f"offset ({offset}) 超出可用采样长度 ({len(seg_items)})，无可用样本进行比较，请增加 cycles 或调整 offset",
                                    },
                                )
                            sub_items = seg_items[offset:]
                            act_s = "".join(ch for _, _, ch in sub_items)
                            if ("X" in act_s or "Z" in act_s) and ("X" not in exp_seq and "Z" not in exp_seq):
                                return (
                                    "FAIL",
                                    {
                                        **_build_fail_diag(sub_items, act_s),
                                        "reason": "输出序列包含未知态 X/Z",
                                    },
                                )
                            if contains:
                                if exp_seq in act_s:
                                    pos = act_s.index(exp_seq)
                                    m_ticks = [t for t, _, _ in sub_items[pos:pos + len(exp_seq)]]
                                    return (
                                        "PASS",
                                        {
                                            "status": "PASS",
                                            "output": out_nm,
                                            "matched_len": len(exp_seq),
                                            "sampling": sampling_mode,
                                            "matched_run_ticks": m_ticks,
                                            **({"when_inputs": norm_wi} if norm_wi else {}),
                                            **({"offset": offset} if offset > 0 else {}),
                                        },
                                    )
                                if len(act_s) < len(exp_seq):
                                    is_rar = str(sim_res.get("vector_layout_used") or "") == "reset_and_run"
                                    rc_used = (
                                        int(sim_res.get("reset_vectors_consumed") if sim_res.get("reset_vectors_consumed") is not None else (sim_res.get("run_vector_start") or 0))
                                        if is_rar
                                        else 0
                                    )
                                    short_by = len(exp_seq) - len(act_s)
                                    cond_lbl = f"条件 {norm_wi} " if norm_wi else ""
                                    inc_msg = (
                                        f"前 {rc_used} 个向量用于复位，{cond_lbl}有效运行采样仅剩 {len(act_s)}/{len(exp_seq)} 拍（还差 {short_by} 拍）；"
                                        "请多补前置复位向量、改用 vector_layout='run_only' 或增加 cycles"
                                        if rc_used > 0
                                        else f"{cond_lbl}可用采样长度 ({len(act_s)}) 短于期望序列长度 ({len(exp_seq)})（还差 {short_by} 拍），请增加 cycles 或连续保持输入条件"
                                    )
                                    return (
                                        "INCONCLUSIVE",
                                        {
                                            "status": "INCONCLUSIVE",
                                            "output": out_nm,
                                            "expected": exp_seq,
                                            "actual_prefix": act_s[:48],
                                            "actual_len": len(act_s),
                                            "sampling": sampling_mode,
                                            **({"when_inputs": norm_wi} if norm_wi else {}),
                                            **({"offset": offset} if offset > 0 else {}),
                                            "reason": inc_msg,
                                        },
                                    )
                                return ("FAIL", _build_fail_diag(sub_items, act_s))
                            else:
                                if act_s.startswith(exp_seq):
                                    m_ticks = [t for t, _, _ in sub_items[:len(exp_seq)]]
                                    return (
                                        "PASS",
                                        {
                                            "status": "PASS",
                                            "output": out_nm,
                                            "matched_len": len(exp_seq),
                                            "sampling": sampling_mode,
                                            "matched_run_ticks": m_ticks,
                                            **({"when_inputs": norm_wi} if norm_wi else {}),
                                            **({"offset": offset} if offset > 0 else {}),
                                        },
                                    )
                                if len(act_s) < len(exp_seq) and exp_seq.startswith(act_s):
                                    is_rar = str(sim_res.get("vector_layout_used") or "") == "reset_and_run"
                                    rc_used = (
                                        int(sim_res.get("reset_vectors_consumed") if sim_res.get("reset_vectors_consumed") is not None else (sim_res.get("run_vector_start") or 0))
                                        if is_rar
                                        else 0
                                    )
                                    short_by = len(exp_seq) - len(act_s)
                                    cond_lbl = f"条件 {norm_wi} " if norm_wi else ""
                                    inc_msg = (
                                        f"前 {rc_used} 个向量用于复位，{cond_lbl}有效运行采样仅剩 {len(act_s)}/{len(exp_seq)} 拍（还差 {short_by} 拍，已观察前缀与期望一致）；"
                                        "请多补前置复位向量、改用 vector_layout='run_only' 或增加 cycles"
                                        if rc_used > 0
                                        else f"{cond_lbl}可用采样长度 ({len(act_s)}) 短于期望序列长度 ({len(exp_seq)})（还差 {short_by} 拍），已观察前缀与期望一致，请增加 cycles 或连续保持输入条件"
                                    )
                                    return (
                                        "INCONCLUSIVE",
                                        {
                                            "status": "INCONCLUSIVE",
                                            "output": out_nm,
                                            "expected": exp_seq,
                                            "actual_prefix": act_s[:48],
                                            "actual_len": len(act_s),
                                            "sampling": sampling_mode,
                                            **({"when_inputs": norm_wi} if norm_wi else {}),
                                            **({"offset": offset} if offset > 0 else {}),
                                            "reason": inc_msg,
                                        },
                                    )
                                return ("FAIL", _build_fail_diag(sub_items, act_s))

                        if norm_wi is None:
                            raw_upper = str(raw_s or "").upper()
                            seg_all: list[tuple[int, dict[str, Any] | None, str]] = [
                                (idx_c, run_states_all[idx_c] if idx_c < len(run_states_all) else None, ch)
                                for idx_c, ch in enumerate(raw_upper)
                            ]
                            _, payload_os = _eval_seg(seg_all)
                            entry.update(payload_os)
                        else:
                            def _st_matches_wi(st_obj: dict[str, Any]) -> bool:
                                st_ins = st_obj.get("inputs") if isinstance(st_obj.get("inputs"), dict) else {}
                                st_ins_ci: dict[str, int] = {}
                                for k, v in st_ins.items():
                                    try:
                                        st_ins_ci[str(k).upper()] = normalize_condition_bit(v)
                                    except ValueError:
                                        continue
                                return all(st_ins_ci.get(wk) == wv for wk, wv in norm_wi.items())

                            def _st_out_ch(st_obj: dict[str, Any]) -> str:
                                st_outs = st_obj.get("outputs") if isinstance(st_obj.get("outputs"), dict) else {}
                                _, ov = _lookup_key_ci(st_outs, out_nm)
                                return str(ov if ov is not None else "X").strip().upper()

                            if sampling_mode == "filtered":
                                filt_items: list[tuple[int, dict[str, Any] | None, str]] = [
                                    (t_idx, st_obj, _st_out_ch(st_obj))
                                    for t_idx, st_obj in enumerate(run_states_all)
                                    if _st_matches_wi(st_obj)
                                ]
                                if not filt_items:
                                    entry.update({
                                        "status": "INCONCLUSIVE",
                                        "output": out_nm,
                                        "expected": exp_seq,
                                        "when_inputs": norm_wi,
                                        "sampling": sampling_mode,
                                        "reason": f"未在仿真运行拍中找到满足 when_inputs={norm_wi} 的采样点，请核查激励 vectors。",
                                    })
                                else:
                                    _, payload_os = _eval_seg(filt_items)
                                    entry.update(payload_os)
                            else:
                                # Default sampling="contiguous": split into maximal consecutive runs where when_inputs holds!
                                segments: list[list[tuple[int, dict[str, Any] | None, str]]] = []
                                cur_seg: list[tuple[int, dict[str, Any] | None, str]] = []
                                for t_idx, st_obj in enumerate(run_states_all):
                                    if _st_matches_wi(st_obj):
                                        cur_seg.append((t_idx, st_obj, _st_out_ch(st_obj)))
                                    elif cur_seg:
                                        segments.append(cur_seg)
                                        cur_seg = []
                                if cur_seg:
                                    segments.append(cur_seg)
                                if not segments:
                                    entry.update({
                                        "status": "INCONCLUSIVE",
                                        "output": out_nm,
                                        "expected": exp_seq,
                                        "when_inputs": norm_wi,
                                        "sampling": sampling_mode,
                                        "reason": f"未在仿真运行拍中找到满足 when_inputs={norm_wi} 的连续采样区段，请核查激励 vectors。",
                                    })
                                else:
                                    evals = [(seg, *_eval_seg(seg)) for seg in segments]
                                    pass_hit = next((pl for _, st_r, pl in evals if st_r == "PASS"), None)
                                    if pass_hit is not None:
                                        entry.update(pass_hit)
                                    else:
                                        full_fails = [
                                            (seg, pl) for seg, st_r, pl in evals
                                            if st_r == "FAIL" and (len(seg) - offset) >= len(exp_seq)
                                        ]
                                        if full_fails:
                                            full_fails.sort(key=lambda x: len(x[0]), reverse=True)
                                            entry.update(full_fails[0][1])
                                        else:
                                            inc_hits = [(seg, pl) for seg, st_r, pl in evals if st_r == "INCONCLUSIVE"]
                                            if inc_hits:
                                                inc_hits.sort(key=lambda x: len(x[0]), reverse=True)
                                                entry.update(inc_hits[0][1])
                                            else:
                                                evals.sort(key=lambda x: len(x[0]), reverse=True)
                                                entry.update(evals[0][2])

            elif atype == "output_vector_sequence":
                raw_outs = raw_a.get("outputs")
                raw_exp = raw_a.get("expected")
                as_cycle = raw_a.get("cycle", True)
                contains = raw_a.get("contains", True)
                raw_off = raw_a.get("offset", 0)
                raw_res = raw_a.get("resolution", "cycle")
                raw_sampling = raw_a.get("sampling", "contiguous")
                raw_wi = raw_a.get("when_inputs")
                if not _is_strict_bool(as_cycle) or not _is_strict_bool(contains):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 cycle/contains 必须是布尔值"})
                elif not _is_strict_int(raw_off) or raw_off < 0:
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 offset 必须是非负整数"})
                elif not isinstance(raw_res, str) or raw_res.strip().lower() not in ("cycle", "half_cycle"):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 resolution 仅支持 'cycle' 或 'half_cycle'"})
                elif not isinstance(raw_sampling, str) or raw_sampling.strip().lower() not in ("contiguous", "filtered"):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 sampling 仅支持 'contiguous' 或 'filtered'"})
                elif not isinstance(raw_outs, list) or len(raw_outs) < 2 or len(raw_outs) > 32 or any(not isinstance(o, str) or not o.strip() for o in raw_outs):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 必须提供 2~32 个输出端口"})
                elif len({o.strip().upper() for o in raw_outs}) != len(raw_outs):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 outputs 包含重复端口"})
                elif not isinstance(raw_exp, list) or not raw_exp or len(raw_exp) > 256 or any(
                    not isinstance(v, str) or len(v.strip()) != len(raw_outs) or not all(ch in "01XZxz" for ch in v.strip())
                    for v in raw_exp
                ):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 expected 必须是 1~256 项等宽 0/1/X/Z 向量数组"})
                elif raw_wi is not None and (not isinstance(raw_wi, dict) or not raw_wi or raw_res.strip().lower() == "half_cycle"):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "output_vector_sequence 的 when_inputs 非法（half_cycle 模式暂不支持 when_inputs）"})
                else:
                    outs_clean = [o.strip() for o in raw_outs]
                    exp_vecs = [v.strip().upper() for v in raw_exp]
                    exp_has_xz = any(("X" in v or "Z" in v) for v in exp_vecs)
                    res_mode_v = raw_res.strip().lower()
                    sampling_mode_v = raw_sampling.strip().lower()
                    offset_v = int(raw_off)
                    norm_wi_v: dict[str, int] | None = None
                    wi_err_v = ""
                    if raw_wi is not None:
                        try:
                            norm_wi_v = canonicalize_when_inputs(raw_wi)
                        except ValueError as exc_wi_v:
                            wi_err_v = str(exc_wi_v)
                    if wi_err_v:
                        entry.update({"status": "FAIL", "param_error": True, "reason": wi_err_v})
                    else:
                        def _eval_vec_seg(items_v: list[tuple[int, str]]) -> tuple[str, dict[str, Any]]:
                            sub_v = items_v[offset_v:]
                            act_vecs = [v for _, v in sub_v]
                            m_len = len(exp_vecs)
                            if len(act_vecs) < m_len:
                                return (
                                    "INCONCLUSIVE",
                                    {
                                        "status": "INCONCLUSIVE",
                                        "outputs": outs_clean,
                                        "expected": exp_vecs,
                                        "actual_prefix": act_vecs[:16],
                                        "actual_len": len(act_vecs),
                                        "reason": f"可用同步向量采样长度 ({len(act_vecs)}) 短于期望序列长度 ({m_len})",
                                    },
                                )
                            if as_cycle:
                                # P1-06: O(n + m) time & O(m) memory cyclic matching (zero O(m^2) rotation arrays!)
                                # 1) Find earliest steady index s0 where act_vecs[k] == act_vecs[k + m_len] for all k >= s0
                                n_act = len(act_vecs)
                                s0 = n_act - m_len
                                while s0 > 0 and act_vecs[s0 - 1] == act_vecs[s0 - 1 + m_len]:
                                    s0 -= 1
                                cand_start = s0 if contains else (0 if s0 == 0 else -1)
                                if cand_start >= 0:
                                    tail_v = act_vecs[cand_start:]
                                    if exp_has_xz or not any(("X" in x or "Z" in x) for x in tail_v):
                                        win_m = act_vecs[cand_start : cand_start + m_len]
                                        # KMP search for win_m inside doubled exp_vecs (length 2*m_len - 1) -> O(m)
                                        lps = [0] * m_len
                                        j_k = 0
                                        for i_k in range(1, m_len):
                                            while j_k > 0 and win_m[i_k] != win_m[j_k]:
                                                j_k = lps[j_k - 1]
                                            if win_m[i_k] == win_m[j_k]:
                                                j_k += 1
                                                lps[i_k] = j_k
                                        r_match = -1
                                        j_k = 0
                                        for i_t in range(2 * m_len - 1):
                                            cur_t = exp_vecs[i_t % m_len]
                                            while j_k > 0 and cur_t != win_m[j_k]:
                                                j_k = lps[j_k - 1]
                                            if cur_t == win_m[j_k]:
                                                j_k += 1
                                                if j_k == m_len:
                                                    r_match = i_t - m_len + 1
                                                    break
                                        if r_match >= 0:
                                            return (
                                                "PASS",
                                                {
                                                    "status": "PASS",
                                                    "outputs": outs_clean,
                                                    "expected": exp_vecs,
                                                    "cycle": True,
                                                    "resolution": res_mode_v,
                                                    "rotation_offset": r_match,
                                                    "steady_start_index": offset_v + cand_start,
                                                    "matched_run_ticks": [t for t, _ in sub_v[cand_start:]],
                                                    "matched_vectors": tail_v[:min(16, len(tail_v))],
                                                    **({"when_inputs": norm_wi_v} if norm_wi_v else {}),
                                                },
                                            )
                            else:
                                starts = range(0, len(act_vecs) - m_len + 1) if contains else (0,)
                                for s_idx in starts:
                                    win_v = act_vecs[s_idx : s_idx + m_len]
                                    if (not exp_has_xz) and any(("X" in x or "Z" in x) for x in win_v):
                                        continue
                                    if win_v == exp_vecs:
                                        return (
                                            "PASS",
                                            {
                                                "status": "PASS",
                                                "outputs": outs_clean,
                                                "expected": exp_vecs,
                                                "cycle": False,
                                                "resolution": res_mode_v,
                                                "matched_index": offset_v + s_idx,
                                                "matched_run_ticks": [t for t, _ in sub_v[s_idx : s_idx + m_len]],
                                                "matched_vectors": win_v,
                                                **({"when_inputs": norm_wi_v} if norm_wi_v else {}),
                                            },
                                        )
                            has_xz_act = any(("X" in x or "Z" in x) for x in act_vecs)
                            return (
                                "FAIL",
                                {
                                    "status": "FAIL",
                                    "outputs": outs_clean,
                                    "expected": exp_vecs,
                                    "cycle": bool(as_cycle),
                                    "resolution": res_mode_v,
                                    "actual_prefix": act_vecs[:16],
                                    "reason": (
                                        f"同步多输出向量 {outs_clean} 包含未知态 X/Z，实测前段: {act_vecs[:12]}"
                                        if (has_xz_act and not exp_has_xz)
                                        else (
                                            f"同步多输出向量 {outs_clean} 实测序列 {act_vecs[:12]} 未匹配期望"
                                            f"{'循环' if as_cycle else ''}向量序列 {exp_vecs}（禁止各输出独立错拍旋转匹配）"
                                        )
                                    ),
                                },
                            )

                        if res_mode_v == "half_cycle":
                            hc_map_v = sim_res.get("half_cycle_sequences") if isinstance(sim_res.get("half_cycle_sequences"), dict) else {}
                            if not hc_map_v:
                                entry.update({"status": "INCONCLUSIVE", "outputs": outs_clean, "reason": "当前仿真未生成半周期波形"})
                            else:
                                seqs_hc_v: list[str] = []
                                missing_hc_v: list[str] = []
                                for o_nm in outs_clean:
                                    f_o, val_o = _lookup_key_ci(hc_map_v, o_nm)
                                    if not f_o:
                                        missing_hc_v.append(o_nm)
                                    else:
                                        seqs_hc_v.append(str(val_o or "").upper())
                                if missing_hc_v:
                                    entry.update({"status": "FAIL", "param_error": True, "reason": f"输出端口 {missing_hc_v} 不存在"})
                                else:
                                    min_hc_l = min(len(s) for s in seqs_hc_v)
                                    items_hc = [
                                        (k, "".join(seqs_hc_v[j][k] for j in range(len(outs_clean))))
                                        for k in range(min_hc_l)
                                    ]
                                    _, pl_v = _eval_vec_seg(items_hc)
                                    entry.update(pl_v)
                        else:
                            # Cycle resolution: read synchronously from run_states
                            seqs_cyc_map = sim_res.get("sequences") if isinstance(sim_res.get("sequences"), dict) else {}
                            missing_cyc_v = [o_nm for o_nm in outs_clean if not _lookup_key_ci(seqs_cyc_map, o_nm)[0]]
                            if missing_cyc_v and not run_states:
                                entry.update({"status": "FAIL", "param_error": True, "reason": f"输出端口 {missing_cyc_v} 不存在"})
                            elif norm_wi_v is None:
                                if missing_cyc_v:
                                    entry.update({"status": "FAIL", "param_error": True, "reason": f"输出端口 {missing_cyc_v} 不存在"})
                                else:
                                    seq_list_c = [str(_lookup_key_ci(seqs_cyc_map, o_nm)[1] or "").upper() for o_nm in outs_clean]
                                    min_c_l = min(len(s) for s in seq_list_c)
                                    items_c = [
                                        (t, "".join(seq_list_c[j][t] for j in range(len(outs_clean))))
                                        for t in range(min_c_l)
                                    ]
                                    _, pl_v = _eval_vec_seg(items_c)
                                    entry.update(pl_v)
                            else:
                                def _st_matches_wi_v(st_obj: dict[str, Any]) -> bool:
                                    st_ins = st_obj.get("inputs") if isinstance(st_obj.get("inputs"), dict) else {}
                                    st_ins_ci: dict[str, int] = {}
                                    for k_i, v_i in st_ins.items():
                                        try:
                                            st_ins_ci[str(k_i).upper()] = normalize_condition_bit(v_i)
                                        except ValueError:
                                            continue
                                    return all(st_ins_ci.get(wk) == wv for wk, wv in norm_wi_v.items())

                                def _st_vec(st_obj: dict[str, Any]) -> str:
                                    st_outs = st_obj.get("outputs") if isinstance(st_obj.get("outputs"), dict) else {}
                                    chars_v: list[str] = []
                                    for o_nm in outs_clean:
                                        _, ov = _lookup_key_ci(st_outs, o_nm)
                                        chars_v.append(str(ov if ov is not None else "X").strip().upper())
                                    return "".join(chars_v)

                                if sampling_mode_v == "filtered":
                                    filt_v = [(t, _st_vec(st)) for t, st in enumerate(run_states) if _st_matches_wi_v(st)]
                                    if not filt_v:
                                        entry.update({"status": "INCONCLUSIVE", "outputs": outs_clean, "when_inputs": norm_wi_v, "reason": f"未找到满足 when_inputs={norm_wi_v} 的采样点"})
                                    else:
                                        _, pl_v = _eval_vec_seg(filt_v)
                                        entry.update(pl_v)
                                else:
                                    segs_v: list[list[tuple[int, str]]] = []
                                    cur_v: list[tuple[int, str]] = []
                                    for t, st in enumerate(run_states):
                                        if _st_matches_wi_v(st):
                                            cur_v.append((t, _st_vec(st)))
                                        elif cur_v:
                                            segs_v.append(cur_v)
                                            cur_v = []
                                    if cur_v:
                                        segs_v.append(cur_v)
                                    if not segs_v:
                                        entry.update({"status": "INCONCLUSIVE", "outputs": outs_clean, "when_inputs": norm_wi_v, "reason": f"未找到满足 when_inputs={norm_wi_v} 的连续采样区段"})
                                    else:
                                        evals_v = [(sg, *_eval_vec_seg(sg)) for sg in segs_v]
                                        pass_v = next((pl for _, sr, pl in evals_v if sr == "PASS"), None)
                                        if pass_v is not None:
                                            entry.update(pass_v)
                                        else:
                                            full_f_v = [(sg, pl) for sg, sr, pl in evals_v if sr == "FAIL" and (len(sg) - offset_v) >= len(exp_vecs)]
                                            if full_f_v:
                                                full_f_v.sort(key=lambda x: len(x[0]), reverse=True)
                                                entry.update(full_f_v[0][1])
                                            else:
                                                inc_v = [(sg, pl) for sg, sr, pl in evals_v if sr == "INCONCLUSIVE"]
                                                if inc_v:
                                                    inc_v.sort(key=lambda x: len(x[0]), reverse=True)
                                                    entry.update(inc_v[0][1])
                                                else:
                                                    evals_v.sort(key=lambda x: len(x[0]), reverse=True)
                                                    entry.update(evals_v[0][2])

            elif atype == "freq_div":
                out_nm = str(raw_a.get("output") or "").strip()
                raw_div = raw_a.get("divisor") if "divisor" in raw_a else raw_a.get("expected")
                raw_min_p = raw_a.get("min_periods", 2)
                raw_unif = raw_a.get("require_uniform_edges", True)
                raw_single = raw_a.get("require_single_pulse", True)
                req_duty = raw_a.get("duty_cycle")
                raw_dtol = raw_a.get("duty_tolerance", 0.05) if "duty_tolerance" in raw_a else 0.05
                hc_map = sim_res.get("half_cycle_sequences") if isinstance(sim_res.get("half_cycle_sequences"), dict) else {}
                dv_frac, target_hc, div_clean = _parse_exact_half_int_divisor(raw_div)
                req_duty_exact = (
                    _parse_bounded_rational(req_duty, low=Fraction(0), high=Fraction(1), low_inclusive=False, high_inclusive=False)
                    if "duty_cycle" in raw_a else None
                )
                tol_exact = (
                    _parse_bounded_rational(raw_dtol, low=Fraction(0), high=Fraction(1, 2), low_inclusive=True, high_inclusive=True)
                    if "duty_tolerance" in raw_a else Fraction(1, 20)
                )
                if not out_nm or dv_frac is None or target_hc is None or div_clean is None:
                    entry.update({"status": "FAIL", "param_error": True, "reason": f"freq_div 参数非法：divisor ({raw_div!r}) 须在 [1.5, {_MAX_FREQ_DIV}] 内且为精确整数或半整数"})
                elif "min_periods" in raw_a and (
                    not _is_strict_int(raw_min_p)
                    or raw_min_p < 2
                    or raw_min_p > _MAX_FREQ_DIV_MIN_PERIODS
                ):
                    entry.update({"status": "FAIL", "param_error": True, "reason": f"freq_div 的 min_periods 必须是 [2, {_MAX_FREQ_DIV_MIN_PERIODS}] 内的严格整数"})
                elif "require_uniform_edges" in raw_a and not _is_strict_bool(raw_unif):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "freq_div 的 require_uniform_edges 必须是布尔值"})
                elif "require_single_pulse" in raw_a and not _is_strict_bool(raw_single):
                    entry.update({"status": "FAIL", "param_error": True, "reason": "freq_div 的 require_single_pulse 必须是布尔值"})
                elif "duty_cycle" in raw_a and req_duty_exact is None:
                    entry.update({"status": "FAIL", "param_error": True, "reason": "freq_div 的 duty_cycle 必须是 (0, 1) 开区间内的有限数值"})
                elif "duty_tolerance" in raw_a and tol_exact is None:
                    entry.update({"status": "FAIL", "param_error": True, "reason": "freq_div 的 duty_tolerance 必须是 [0, 0.5] 区间内的有限数值"})
                elif ci.get("inconclusive_reason"):
                    entry.update({"status": "INCONCLUSIVE", "output": out_nm, "divisor": div_clean, "reason": f"非自治或非均匀时钟仿真 ({ci.get('inconclusive_reason')})，无法校验分频比"})
                elif not hc_map:
                    entry.update({"status": "INCONCLUSIVE", "output": out_nm, "divisor": div_clean, "reason": "当前仿真未生成半周期波形（请使用自动时钟时序仿真）"})
                else:
                    min_p = int(raw_min_p)
                    req_unif = bool(raw_unif)
                    req_single = bool(raw_single)
                    duty_tol = float(tol_exact)
                    found_h, raw_hc = _lookup_key_ci(hc_map, out_nm)
                    if not found_h:
                        entry.update({"status": "FAIL", "param_error": True, "reason": f"输出端口 {out_nm!r} 不存在"})
                    else:
                        hc_s = str(raw_hc or "").upper()
                        need_hc = max(2, min_p) * target_hc
                        # For non-uniform average fractional division (e.g. 2.5 avg repeats every 10 half-cycles), need at least 2 full super-periods
                        if len(hc_s) < need_hc + 2:
                            need_cyc = math.ceil((need_hc + 2) / 2.0)
                            entry.update({
                                "status": "INCONCLUSIVE",
                                "output": out_nm,
                                "divisor": div_clean,
                                "reason": f"半周期采样长度 ({len(hc_s)}) 不足以观察 {min_p} 个完整 {div_clean} 分频周期（至少需要 cycles >= {need_cyc}）",
                            })
                        else:
                            # Conservatively reject ANY X/Z in run-phase half-cycle waveform, then use O(N) KMP period finder!
                            import simulator as _sim_mod_kmp
                            has_any_xz = any(ch not in "01" for ch in hc_s)
                            if has_any_xz:
                                found_p, found_start = None, 0
                            else:
                                found_p, found_start = _sim_mod_kmp.find_steady_minimal_period(
                                    hc_s,
                                    min_periods=max(2, min_p),
                                    reject_any_unknown=True,
                                )
                            if found_p is None:
                                entry.update({
                                    "status": "FAIL",
                                    "output": out_nm,
                                    "divisor": div_clean,
                                    "expected_half_cycles": target_hc,
                                    "half_cycle_prefix": hc_s[:40],
                                    "reason": (
                                        "输出波形包含未知态 X/Z，保守拒收（禁止忽略前半段未知态判通过）"
                                        if has_any_xz
                                        else f"输出 '{out_nm}' 未形成稳定的周期性翻转波形（恒定或周期超出采样窗口，半周期前段: {hc_s[:32]}）"
                                    ),
                                })
                            else:
                                steady = hc_s[found_start:]
                                seg = steady[:found_p]
                                hi_hc = seg.count("1")
                                act_duty = round(hi_hc / found_p, 4)
                                # P1-01: Compare exact Fraction ratios (zero rounding false-pass on 1/3 vs 0.3333±0, zero float-boundary false-fail on 0.4 vs 0.35±0.05!)
                                duty_out_of_range = False
                                if req_duty_exact is not None and tol_exact is not None:
                                    act_duty_exact = Fraction(hi_hc, found_p)
                                    duty_out_of_range = abs(act_duty_exact - req_duty_exact) > tol_exact
                                re_per_p = sum(1 for j in range(found_p) if seg[j - 1] == "0" and seg[j] == "1")
                                rising_pos = [idx for idx in range(1, len(steady)) if steady[idx - 1] == "0" and steady[idx] == "1"]
                                ivs_hc = [rising_pos[i + 1] - rising_pos[i] for i in range(len(rising_pos) - 1)]
                                uniq_ivs = sorted(set(ivs_hc))
                                is_unif = bool(len(ivs_hc) >= 1 and len(uniq_ivs) == 1)
                                act_avg_frac = Fraction(found_p, 2 * re_per_p) if re_per_p >= 1 else None
                                act_avg_div = round(float(act_avg_frac), 6) if act_avg_frac is not None else None
                                act_clk_p = (found_p // 2) if (found_p % 2 == 0) else (found_p / 2.0)
                                ivs_cyc = [(iv // 2) if (iv % 2 == 0) else (iv / 2.0) for iv in ivs_hc[:10]]
                                base_diag = {
                                    "output": out_nm,
                                    "divisor": div_clean,
                                    "expected_half_cycles": target_hc,
                                    "steady_start_half_cycle": found_start,
                                    "startup_transient_half_cycles": found_start,
                                    "steady_state_only": bool(found_start > 0),
                                    "actual_half_cycle_period": found_p,
                                    "actual_clock_cycle_period": act_clk_p,
                                    "actual_average_divisor": act_avg_div,
                                    "rising_edges_per_period": re_per_p,
                                    "rising_edge_intervals_hc": ivs_hc[:10],
                                    "rising_edge_intervals_cycles": ivs_cyc,
                                    "uniform_edges": is_unif,
                                    "duty_cycle": act_duty,
                                    "require_uniform_edges": req_unif,
                                }
                                if req_unif:
                                    # STRICT uniform same-edge spacing: minimal half-cycle period MUST equal target_hc AND uniform single rising edge per period!
                                    if found_p != target_hc or not is_unif or uniq_ivs[0] != target_hc:
                                        if act_avg_frac is not None and act_avg_frac == dv_frac and not is_unif:
                                            why = (
                                                f"输出 '{out_nm}' 仅满足平均 {div_clean} 分频（{found_p} 半周期内 {re_per_p} 个上升沿），"
                                                f"但相邻同名上升沿间隔不均匀（实测 {ivs_hc[:6]} 半周期 = {ivs_cyc[:6]}T，非等间隔 {div_clean}T）；"
                                                "等间隔分数分频须引入半周期/双沿机制使每次同名沿精确间隔 "
                                                f"{target_hc} 半周期（若题意明确允许非等间隔平均分频，请显式传 require_uniform_edges=false）"
                                            )
                                        else:
                                            why = (
                                                f"输出 '{out_nm}' 半周期实测主周期为 {act_clk_p}T（{found_p} 半周期，上升沿间隔 {ivs_cyc[:6]}T），"
                                                f"不等于期望的等间隔 {div_clean} 分频（{target_hc} 半周期）"
                                            )
                                        entry.update({"status": "FAIL", **base_diag, "reason": why})
                                    elif req_single and re_per_p != 1:
                                        entry.update({
                                            "status": "FAIL",
                                            **base_diag,
                                            "reason": f"输出 '{out_nm}' 每个 {div_clean}T 周期包含 {re_per_p} 个上升沿（非单脉冲分频波形）",
                                        })
                                    elif duty_out_of_range:
                                        entry.update({
                                            "status": "FAIL",
                                            **base_diag,
                                            "reason": f"输出 '{out_nm}' 占空比实测 {hi_hc}/{found_p} ({act_duty})，超出期望 {req_duty} ± {duty_tol}",
                                        })
                                    else:
                                        entry.update({"status": "PASS", **base_diag})
                                else:
                                    # Explicit average-division mode (records uniform_edges honestly!)
                                    if act_avg_frac is None or act_avg_frac != dv_frac:
                                        entry.update({
                                            "status": "FAIL",
                                            **base_diag,
                                            "reason": f"输出 '{out_nm}' 平均分频比实测为 {act_avg_div}（{found_p} 半周期内 {re_per_p} 个上升沿），不等于期望 {div_clean}",
                                        })
                                    elif duty_out_of_range:
                                        entry.update({
                                            "status": "FAIL",
                                            **base_diag,
                                            "reason": f"输出 '{out_nm}' 占空比实测 {hi_hc}/{found_p} ({act_duty})，超出期望 {req_duty} ± {duty_tol}",
                                        })
                                    else:
                                        entry.update({"status": "PASS", **base_diag})

            elif atype == "state_sequence":
                raw_exp = raw_a.get("expected")
                if not isinstance(raw_exp, list) or not raw_exp:
                    entry.update({"status": "FAIL", "reason": "state_sequence 断言必须提供非空 expected 状态数组"})
                else:
                    exp_list = [str(x) for x in raw_exp]
                    as_cycle = bool(raw_a.get("cycle", True))
                    if as_cycle:
                        act_mc = [str(x) for x in (ci.get("main_cycle") or [])]
                        if any(("X" in s or "Z" in s) for s in act_mc):
                            entry.update({"status": "INCONCLUSIVE", "reason": "主循环包含未知态 X/Z"})
                        elif _is_cyclic_equal(act_mc, exp_list):
                            entry.update({"status": "PASS", "main_cycle": act_mc})
                        else:
                            entry.update({"status": "FAIL", "expected_cycle": exp_list, "actual_cycle": act_mc[:24]})
                    else:
                        act_seq = [str(x) for x in (sim_res.get("state_sequence") or [])]
                        if len(act_seq) < len(exp_list):
                            entry.update({
                                "status": "INCONCLUSIVE",
                                "reason": f"仿真状态序列长度 ({len(act_seq)}) 短于断言长度 ({len(exp_list)})",
                            })
                        elif any(("X" in s or "Z" in s) for s in act_seq[:len(exp_list)]):
                            entry.update({"status": "FAIL", "reason": "状态序列包含未知态 X/Z", "actual_prefix": act_seq[:min(12, len(exp_list))]})
                        elif act_seq[:len(exp_list)] == exp_list:
                            entry.update({"status": "PASS", "matched_len": len(exp_list)})
                        else:
                            first_idx = next((k for k in range(len(exp_list)) if act_seq[k] != exp_list[k]), 0)
                            entry.update({
                                "status": "FAIL",
                                "first_diff_cycle": first_idx,
                                "expected": exp_list[first_idx],
                                "actual": act_seq[first_idx],
                            })

            elif atype == "self_start":
                raw_exp_ss = raw_a.get("expected", True)
                if not _is_strict_bool(raw_exp_ss):
                    entry.update({"status": "FAIL", "reason": "self_start 的 expected 必须是 JSON 布尔值 true/false"})
                elif (not ss or not ss.get("checked") or ss.get("reset_active")
                      or ss.get("is_self_starting") is None or ci.get("inconclusive_reason") or sim_res.get("has_unknown_states")
                      or (ss.get("is_self_starting") is True and ss.get("exhaustive") is not True)):
                    entry.update({"status": "INCONCLUSIVE", "reason": "未开启 check_self_start 或无法完成自启动检测"})
                elif ss.get("is_self_starting") is raw_exp_ss:
                    entry.update({"status": "PASS", "is_self_starting": raw_exp_ss})
                else:
                    entry.update({
                        "status": "FAIL",
                        "expected": raw_exp_ss,
                        "actual": ss.get("is_self_starting"),
                        "trapped_states": list((ss.get("trapped_states") or {}).keys())[:8],
                    })

            elif atype in ("reset_state", "initial_state"):
                req_outs = raw_a.get("outputs") if isinstance(raw_a.get("outputs"), dict) else {}
                req_regs = raw_a.get("regs") if isinstance(raw_a.get("regs"), dict) else {}
                req_exp = raw_a.get("expected") if isinstance(raw_a.get("expected"), dict) else {}
                if not req_outs and not req_regs and not req_exp:
                    entry.update({"status": "FAIL", "reason": f"{atype} 断言必须提供非空 outputs、regs 或 expected"})
                else:
                    if atype == "reset_state":
                        if not reset_states:
                            entry.update({"status": "INCONCLUSIVE", "reason": "仿真未包含复位阶段 (reset_cycles=0)，无法验证 reset_state；若想验初态请改用 initial_state"})
                            ref_st = None
                        else:
                            ref_st = reset_states[-1]
                    else:
                        init_s = sim_res.get("initial_sample") if isinstance(sim_res.get("initial_sample"), dict) else None
                        ref_st = init_s if init_s is not None else (run_states[0] if run_states else None)
                        if ref_st is None:
                            entry.update({"status": "INCONCLUSIVE", "reason": "无运行阶段初始状态采样"})
                    if ref_st is not None:
                        bad = None
                        for ok_k, exp_v in req_outs.items():
                            found_o, act_v = _lookup_key_ci(ref_st.get("outputs") or {}, ok_k)
                            if not found_o:
                                bad = {"output": ok_k, "reason": f"输出端口 {ok_k!r} 不存在"}
                                break
                            if act_v != exp_v:
                                bad = {"output": ok_k, "expected": exp_v, "actual": act_v}
                                break
                        if bad is None:
                            for rk, exp_v in req_regs.items():
                                found_r, act_v = _lookup_key_ci(ref_st.get("regs") or {}, rk)
                                if not found_r:
                                    bad = {"reg": rk, "reason": f"寄存器 {rk!r} 不存在"}
                                    break
                                if str(act_v) != str(exp_v):
                                    bad = {"reg": rk, "expected": str(exp_v), "actual": str(act_v)}
                                    break
                        if bad is None:
                            for ek, exp_v in req_exp.items():
                                found_r, act_r = _lookup_key_ci(ref_st.get("regs") or {}, ek)
                                if found_r:
                                    if str(act_r) != str(exp_v):
                                        bad = {"reg": ek, "expected": str(exp_v), "actual": str(act_r)}
                                        break
                                    continue
                                found_o, act_o = _lookup_key_ci(ref_st.get("outputs") or {}, ek)
                                if found_o:
                                    if act_o != exp_v and str(act_o) != str(exp_v):
                                        bad = {"output": ek, "expected": exp_v, "actual": act_o}
                                        break
                                    continue
                                bad = {"signal": ek, "reason": f"未找到寄存器或输出端口 {ek!r}"}
                                break
                        if bad is None:
                            entry.update({"status": "PASS"})
                        else:
                            entry.update({"status": "FAIL", "counterexample": bad})
            else:
                entry.update({"status": "INCONCLUSIVE", "reason": f"未知断言类型: {atype!r}"})
        except Exception as exc:
            entry.update({"status": "FAIL", "error": str(exc)})

        if entry["status"] == "PASS":
            passed_n += 1
        elif entry["status"] == "FAIL":
            failed_n += 1
            if first_failure is None:
                first_failure = entry
        else:
            inconclusive_n += 1
        results.append(entry)

    overall = "SPEC_FAIL" if failed_n > 0 else ("INCONCLUSIVE" if inconclusive_n > 0 else "SPEC_PASS")
    return {
        "status": overall,
        "passed": passed_n,
        "failed": failed_n,
        "inconclusive": inconclusive_n,
        "total": len(assertions),
        "first_failure": first_failure,
        "results": results,
    }
