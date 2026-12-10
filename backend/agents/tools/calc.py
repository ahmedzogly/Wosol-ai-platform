"""
backend/agents/tools/calc.py  ·  Agent 04
=========================================
أداة الحساب الحتمي: Decimal + AST allowlist. لا `eval` خام، لا imports، لا سمات.

قواعد الأمان:
  • الأرقام فقط تُقبل كـ int/float literals → تُحوّل إلى Decimal.
  • العمليات: + - * / // % **  والمقارنات، والقوسين.
  • الدوال: round, abs, min, max, sum (بعدد وسائط محدود).
  • `**` مقيّد: الأس ≤ 64، والأساس ≤ 1e12 (منع DoS مثل 9**9**9).
  • العمق/عدد العُقد محدود، والمهلة الزمنية مضمونة من طرف الـ API.
  • النتيجة Decimal مُقرّبة لعدد المنازل المطلوب (ROUND_HALF_UP — المعتاد مالياً).
"""
from __future__ import annotations

import ast
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Any

MAX_AST_NODES = 120
MAX_POWER_EXPONENT = 64
MAX_MAGNITUDE = Decimal("1e12")
MAX_DIGITS = 60

ALLOWED_BINOPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
}
ALLOWED_CMPOPS = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}
ALLOWED_FUNCS = {"round", "abs", "min", "max", "sum"}


class CalcError(ValueError):
    code = "CALC_REJECTED"


@dataclass(frozen=True)
class CalcResult:
    expression: str
    value: str
    precision: int
    engine: str
    elapsed_ms: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "expression": self.expression,
            "value": self.value,
            "precision": self.precision,
            "engine": self.engine,
            "elapsed_ms": self.elapsed_ms,
        }


def _to_decimal(node: ast.AST) -> Decimal:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        text = repr(node.value)
        if "e" in text.lower():           # رفض الصيغة الأسّية في الأدبيات
            raise CalcError("scientific literal not allowed")
        d = Decimal(text)
        if abs(d) > MAX_MAGNITUDE:
            raise CalcError("number magnitude too large")
        return d
    raise CalcError(f"unsupported literal: {ast.dump(node)[:40]}")


def _eval(node: ast.AST) -> Decimal | bool:
    if isinstance(node, ast.Expression):
        return _eval(node.body)

    if isinstance(node, ast.Constant):
        return _to_decimal(node)

    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        val = _eval(node.operand)
        if not isinstance(val, Decimal):
            raise CalcError("unary op on non-number")
        return -val if isinstance(node.op, ast.USub) else val

    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left), _eval(node.right)
        if not isinstance(left, Decimal) or not isinstance(right, Decimal):
            raise CalcError("binary op requires numbers")
        if isinstance(node.op, ast.Pow):
            if not isinstance(right, Decimal) or right != right.to_integral_value():
                raise CalcError("exponent must be an integer")
            if abs(right) > MAX_POWER_EXPONENT:
                raise CalcError(f"exponent exceeds {MAX_POWER_EXPONENT}")
            if abs(left) > MAX_MAGNITUDE:
                raise CalcError("base too large")
            with localcontext() as ctx:
                ctx.prec = MAX_DIGITS
                return left ** int(right)
        op = ALLOWED_BINOPS.get(type(node.op))
        if op is None:
            raise CalcError(f"operator not allowed: {type(node.op).__name__}")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise CalcError("division by zero")
        with localcontext() as ctx:
            ctx.prec = MAX_DIGITS
            return op(left, right)

    if isinstance(node, ast.Compare):
        left = _eval(node.left)
        for op, comparator in zip(node.ops, node.comparators):
            right = _eval(comparator)
            fn = ALLOWED_CMPOPS.get(type(op))
            if fn is None or not isinstance(left, Decimal) or not isinstance(right, Decimal):
                raise CalcError("comparison not allowed")
            if not fn(left, right):
                return False
            left = right
        return True

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCS:
            raise CalcError("function not allowed")
        if node.keywords:
            raise CalcError("keyword arguments not allowed")
        args = [_eval(a) for a in node.args]
        if not all(isinstance(a, Decimal) for a in args):
            raise CalcError("function arguments must be numbers")
        name = node.func.id
        if name == "abs":
            return abs(args[0]) if len(args) == 1 else _raise("abs takes 1 argument")
        if name == "round":
            if len(args) != 2:
                raise CalcError("round takes 2 arguments (value, digits)")
            digits = int(args[1])
            if not 0 <= digits <= 10:
                raise CalcError("round digits out of range")
            return args[0].quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
        if name == "sum":
            with localcontext() as ctx:
                ctx.prec = MAX_DIGITS
                return sum(args, Decimal(0))
        return min(args) if name == "min" else max(args)

    raise CalcError(f"node not allowed: {type(node).__name__}")


def _raise(msg: str):
    raise CalcError(msg)


def calculate(expression: str, precision: int = 2) -> CalcResult:
    started = time.perf_counter()
    if not expression or len(expression) > 2000:
        raise CalcError("expression empty or too long")
    if not 0 <= precision <= 10:
        raise CalcError("precision out of range")

    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"syntax error: {exc.msg}") from exc

    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > MAX_AST_NODES:
        raise CalcError("expression too complex")

    with localcontext() as ctx:
        ctx.prec = MAX_DIGITS
        raw = _eval(tree)

    if isinstance(raw, bool):
        value = "true" if raw else "false"
    else:
        quant = Decimal(1).scaleb(-precision)
        value = str(raw.quantize(quant, rounding=ROUND_HALF_UP))

    return CalcResult(
        expression=expression,
        value=value,
        precision=precision,
        engine="python-decimal-ast-sandbox",
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )


# --------------------------- أدوات مالية جاهزة ---------------------------
def vat(amount: str | float, rate: str | float = "0.14", precision: int = 2) -> CalcResult:
    """ضريبة القيمة المضافة المصرية (14% افتراضياً)."""
    return calculate(f"({amount})*({rate})", precision)


def with_vat(amount: str | float, rate: str | float = "0.14", precision: int = 2) -> CalcResult:
    return calculate(f"({amount})*(1+({rate}))", precision)


def amortization(principal: str | float, annual_rate: str | float, months: int) -> dict[str, str]:
    """قسط ثابت (Fixed installment) — Decimal بالكامل، لا math.pow العائم."""
    p = Decimal(str(principal))
    r = Decimal(str(annual_rate)) / Decimal(12)
    n = int(months)
    if n <= 0:
        raise CalcError("months must be positive")
    if r == 0:
        inst = p / n
    else:
        with localcontext() as ctx:
            ctx.prec = MAX_DIGITS
            factor = (1 + r) ** n
            inst = p * r * factor / (factor - 1)
    inst_q = inst.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total = inst_q * n
    return {
        "installment": str(inst_q),
        "total": str(total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
        "interest": str((total - p).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
    }
