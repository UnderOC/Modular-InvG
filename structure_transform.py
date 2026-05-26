#!/usr/bin/env python3
from __future__ import annotations

import copy
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from pycparser import c_ast, c_generator, c_parser
import z3


THIS_DIR = Path(__file__).resolve().parent
REPO_ROOT = THIS_DIR
BENCHMARK_DIRS = [
    REPO_ROOT / "benchmark" / "SVComp_benchmark",
    REPO_ROOT / "benchmark" / "modular_benchmarks",
]
OUTPUT_ROOT = REPO_ROOT / "BranchStructureTransforms"
NORMALIZED_ROOT = OUTPUT_ROOT / "parallel_exclusive_structure"
REPORT_JSON = OUTPUT_ROOT / "verification_report.json"
REPORT_MD = OUTPUT_ROOT / "verification_report.md"

GENERATOR = c_generator.CGenerator()


@dataclass
class ParsedProgram:
    path: Path
    includes: List[str]
    extra_output_decls: List[str]
    ast: c_ast.FileAST
    main: c_ast.FuncDef
    repairs: List[str]
    global_constants: Dict[str, int]
    local_variables: List[str]


@dataclass
class SymbolicPath:
    guards: List[c_ast.Node] = field(default_factory=list)
    body: List[c_ast.Node] = field(default_factory=list)
    env: Dict[str, c_ast.Node] = field(default_factory=dict)
    terminated: bool = False


@dataclass
class ExecResult:
    status: str
    message: str
    trace: List[Dict[str, int]]
    final_state: Dict[str, int]


class ReturnSignal(Exception):
    def __init__(self, value: int) -> None:
        self.value = value


class AssertSignal(Exception):
    def __init__(self, message: str) -> None:
        self.message = message


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//.*", "", text)
    return text


def extract_main_candidates(text: str) -> List[str]:
    candidates: List[str] = []
    for match in re.finditer(r"\b(?:int|void)\s+main\s*\([^)]*\)\s*\{", text):
        start = match.start()
        brace_pos = text.find("{", match.end() - 1)
        depth = 0
        end = None
        for idx in range(brace_pos, len(text)):
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        if end is not None:
            candidates.append(text[start:end])
    return candidates


def repair_source_fragment(source: str) -> Tuple[str, List[str]]:
    repairs: List[str] = []
    fixed = source

    new_fixed = re.sub(
        r"(?m)^(\s*[A-Za-z_][A-Za-z0-9_]*\s*=\s*[^;{}\n]+)\s*$",
        r"\1;",
        fixed,
    )
    if new_fixed != fixed:
        repairs.append("inserted missing semicolons on simple assignment lines")
        fixed = new_fixed

    if "SIZE" in fixed:
        repairs.append("injected fallback constant SIZE=2147483647 for malformed benchmark input")

    return fixed, repairs


def parse_candidate(
    path: Path,
    includes: List[str],
    candidate: str,
) -> Optional[ParsedProgram]:
    repaired_candidate, repairs = repair_source_fragment(candidate)
    extra_parse_decls = [
        "void __VERIFIER_assert(int);",
        "int printf(const char*, ...);",
        "void assert(int);",
    ]
    extra_output_decls: List[str] = []
    global_constants: Dict[str, int] = {}
    prefix_lines = list(extra_parse_decls)
    if "SIZE" in repaired_candidate:
        prefix_lines.append("const int SIZE = 2147483647;")
        extra_output_decls.append("const int SIZE = 2147483647;")
        global_constants["SIZE"] = 2147483647
    if "__VERIFIER_assert" in repaired_candidate:
        extra_output_decls.append("void __VERIFIER_assert(int);")

    source = "\n".join(prefix_lines) + "\n" + repaired_candidate
    parser = c_parser.CParser()
    try:
        ast = parser.parse(source, filename=str(path))
    except Exception:
        return None

    main = None
    for ext in ast.ext:
        if isinstance(ext, c_ast.FuncDef) and ext.decl.name == "main":
            main = ext
            break
    if main is None:
        return None

    local_variables = collect_local_variable_names(main)
    return ParsedProgram(
        path=path,
        includes=includes,
        extra_output_decls=extra_output_decls,
        ast=ast,
        main=main,
        repairs=repairs,
        global_constants=global_constants,
        local_variables=local_variables,
    )


def parse_program(path: Path) -> ParsedProgram:
    raw = path.read_text()
    includes = [line for line in raw.splitlines() if line.strip().startswith("#include")]
    stripped = strip_comments(raw)
    candidates = extract_main_candidates(stripped)
    if not candidates:
        raise ValueError(f"no main function found in {path}")
    for candidate in candidates:
        parsed = parse_candidate(path, includes, candidate)
        if parsed is not None:
            return parsed
    raise ValueError(f"failed to parse any main function candidate from {path}")


def collect_local_variable_names(main: c_ast.FuncDef) -> List[str]:
    names: List[str] = []

    class Visitor(c_ast.NodeVisitor):
        def visit_Decl(self, node: c_ast.Decl) -> None:
            if isinstance(node.type, c_ast.FuncDecl):
                return
            names.append(node.name)

    Visitor().visit(main.body)
    deduped: List[str] = []
    seen = set()
    for name in names:
        if name not in seen:
            deduped.append(name)
            seen.add(name)
    return deduped


def clone(node: Optional[c_ast.Node]) -> Optional[c_ast.Node]:
    return copy.deepcopy(node)


def const_int(value: int) -> c_ast.Constant:
    return c_ast.Constant(type="int", value=str(value))


def id_expr(name: str) -> c_ast.ID:
    return c_ast.ID(name=name)


def unary_not(expr: c_ast.Node) -> c_ast.UnaryOp:
    return c_ast.UnaryOp(op="!", expr=clone(expr))


def and_expr(exprs: Sequence[c_ast.Node]) -> Optional[c_ast.Node]:
    if not exprs:
        return None
    result = clone(exprs[0])
    for expr in exprs[1:]:
        result = c_ast.BinaryOp(op="&&", left=result, right=clone(expr))
    return result


def expr_key(expr: c_ast.Node) -> str:
    return GENERATOR.visit(expr)


def simplify_guard_list(guards: Sequence[c_ast.Node]) -> List[c_ast.Node]:
    simplified: List[c_ast.Node] = []
    seen = set()
    for guard in guards:
        key = expr_key(guard)
        if key not in seen:
            simplified.append(guard)
            seen.add(key)
    return simplified


def substitute_expr(expr: c_ast.Node, env: Dict[str, c_ast.Node]) -> c_ast.Node:
    if isinstance(expr, c_ast.ID):
        return clone(env.get(expr.name, expr))
    if isinstance(expr, c_ast.Constant):
        return clone(expr)
    if isinstance(expr, c_ast.BinaryOp):
        return c_ast.BinaryOp(
            op=expr.op,
            left=substitute_expr(expr.left, env),
            right=substitute_expr(expr.right, env),
        )
    if isinstance(expr, c_ast.UnaryOp):
        return c_ast.UnaryOp(op=expr.op, expr=substitute_expr(expr.expr, env))
    if isinstance(expr, c_ast.FuncCall):
        args = None
        if expr.args is not None:
            args = c_ast.ExprList(exprs=[substitute_expr(arg, env) for arg in expr.args.exprs])
        return c_ast.FuncCall(name=clone(expr.name), args=args)
    if isinstance(expr, c_ast.Cast):
        return c_ast.Cast(to_type=clone(expr.to_type), expr=substitute_expr(expr.expr, env))
    if isinstance(expr, c_ast.TernaryOp):
        return c_ast.TernaryOp(
            cond=substitute_expr(expr.cond, env),
            iftrue=substitute_expr(expr.iftrue, env),
            iffalse=substitute_expr(expr.iffalse, env),
        )
    raise NotImplementedError(f"unsupported expression for substitution: {type(expr).__name__}")


def block_items(stmt: Optional[c_ast.Node]) -> List[c_ast.Node]:
    if stmt is None:
        return []
    if isinstance(stmt, c_ast.Compound):
        return [clone(item) for item in (stmt.block_items or [])]
    return [clone(stmt)]


def identity_env(variable_names: Iterable[str]) -> Dict[str, c_ast.Node]:
    return {name: id_expr(name) for name in variable_names}


def is_empty_compound(items: Sequence[c_ast.Node]) -> bool:
    return len(items) == 0


def to_compound(items: Sequence[c_ast.Node]) -> c_ast.Compound:
    return c_ast.Compound(block_items=[clone(item) for item in items])


def update_symbolic_env_from_stmt(env: Dict[str, c_ast.Node], stmt: c_ast.Node) -> Dict[str, c_ast.Node]:
    next_env = {name: clone(expr) for name, expr in env.items()}
    if isinstance(stmt, c_ast.Assignment):
        if not isinstance(stmt.lvalue, c_ast.ID):
            raise NotImplementedError("only simple lvalue assignments are supported")
        name = stmt.lvalue.name
        rhs = substitute_expr(stmt.rvalue, next_env)
        if stmt.op == "=":
            next_env[name] = rhs
        else:
            op = stmt.op[:-1]
            next_env[name] = c_ast.BinaryOp(op=op, left=clone(next_env[name]), right=rhs)
        return next_env
    if isinstance(stmt, c_ast.UnaryOp) and isinstance(stmt.expr, c_ast.ID):
        name = stmt.expr.name
        one = const_int(1)
        if stmt.op in {"p++", "++"}:
            next_env[name] = c_ast.BinaryOp(op="+", left=clone(next_env[name]), right=one)
            return next_env
        if stmt.op in {"p--", "--"}:
            next_env[name] = c_ast.BinaryOp(op="-", left=clone(next_env[name]), right=one)
            return next_env
    if isinstance(stmt, c_ast.Decl):
        if stmt.init is not None:
            next_env[stmt.name] = substitute_expr(stmt.init, next_env)
        return next_env
    return next_env


def path_feasible(path: SymbolicPath, variable_names: Sequence[str]) -> bool:
    if not path.guards:
        return True
    solver = z3.Solver()
    z3_vars = {name: z3.Int(name) for name in variable_names}
    for guard in path.guards:
        solver.add(as_bool_z3(expr_to_z3(guard, z3_vars)))
    return solver.check() == z3.sat


def as_bool_z3(expr: z3.ExprRef) -> z3.BoolRef:
    if z3.is_bool(expr):
        return expr
    return expr != 0


def expr_to_z3(expr: c_ast.Node, z3_vars: Dict[str, z3.ArithRef]) -> z3.ExprRef:
    if isinstance(expr, c_ast.Constant):
        return z3.IntVal(int(expr.value))
    if isinstance(expr, c_ast.ID):
        return z3_vars[expr.name]
    if isinstance(expr, c_ast.BinaryOp):
        left = expr_to_z3(expr.left, z3_vars)
        right = expr_to_z3(expr.right, z3_vars)
        op = expr.op
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            return left / right
        if op == "%":
            return left % right
        if op == "&&":
            return z3.And(as_bool_z3(left), as_bool_z3(right))
        if op == "||":
            return z3.Or(as_bool_z3(left), as_bool_z3(right))
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        if op == ">=":
            return left >= right
        raise NotImplementedError(f"unsupported z3 binary op: {op}")
    if isinstance(expr, c_ast.UnaryOp):
        inner = expr_to_z3(expr.expr, z3_vars)
        if expr.op == "!":
            return z3.Not(as_bool_z3(inner))
        if expr.op == "-":
            return -inner
        if expr.op == "+":
            return inner
    raise NotImplementedError(f"unsupported z3 expression: {type(expr).__name__}")


def enumerate_paths(
    stmts: Sequence[c_ast.Node],
    variable_names: Sequence[str],
    env: Optional[Dict[str, c_ast.Node]] = None,
) -> List[SymbolicPath]:
    paths = [SymbolicPath(env=identity_env(variable_names) if env is None else {k: clone(v) for k, v in env.items()})]
    for stmt in stmts:
        next_paths: List[SymbolicPath] = []
        for path in paths:
            next_paths.extend(step_path_with_stmt(path, stmt, variable_names))
        paths = [path for path in next_paths if path_feasible(path, variable_names)]
    for path in paths:
        path.guards = simplify_guard_list(path.guards)
    return paths


def step_path_with_stmt(path: SymbolicPath, stmt: c_ast.Node, variable_names: Sequence[str]) -> List[SymbolicPath]:
    if path.terminated:
        return [path]
    if isinstance(stmt, c_ast.If):
        cond_sym = substitute_expr(stmt.cond, path.env)
        then_paths = enumerate_paths(block_items(stmt.iftrue), variable_names, path.env)
        else_paths = enumerate_paths(block_items(stmt.iffalse), variable_names, path.env) if stmt.iffalse is not None else [SymbolicPath(env={k: clone(v) for k, v in path.env.items()})]
        combined: List[SymbolicPath] = []
        for child in then_paths:
            combined.append(
                SymbolicPath(
                    guards=path.guards + [clone(cond_sym)] + child.guards,
                    body=path.body + child.body,
                    env=child.env,
                    terminated=child.terminated,
                )
            )
        for child in else_paths:
            combined.append(
                SymbolicPath(
                    guards=path.guards + [unary_not(cond_sym)] + child.guards,
                    body=path.body + child.body,
                    env=child.env,
                    terminated=child.terminated,
                )
            )
        return combined
    if isinstance(stmt, c_ast.Compound):
        return enumerate_paths(stmt.block_items or [], variable_names, path.env)
    new_path = SymbolicPath(
        guards=list(path.guards),
        body=path.body + [clone(stmt)],
        env=update_symbolic_env_from_stmt(path.env, stmt),
        terminated=isinstance(stmt, c_ast.Return),
    )
    return [new_path]


def flatten_if_to_parallel(if_stmt: c_ast.If, variable_names: Sequence[str]) -> List[c_ast.Node]:
    paths = enumerate_paths([if_stmt], variable_names, identity_env(variable_names))
    return paths_to_exclusive_items(paths)


def transform_loop_body_to_parallel(body: c_ast.Compound, variable_names: Sequence[str]) -> c_ast.Compound:
    items = body.block_items or []
    new_items: List[c_ast.Node] = []
    for item in items:
        if isinstance(item, c_ast.If):
            new_items.extend(flatten_if_to_parallel(item, variable_names))
        else:
            new_items.append(clone(item))
    return c_ast.Compound(block_items=new_items)


def paths_to_exclusive_items(paths: Sequence[SymbolicPath]) -> List[c_ast.Node]:
    feasible_paths = [path for path in paths if not is_empty_compound(path.body)]
    if not feasible_paths:
        return []
    if len(feasible_paths) == 1 and not feasible_paths[0].guards:
        return [clone(stmt) for stmt in feasible_paths[0].body]
    first = feasible_paths[0]
    root = c_ast.If(cond=and_expr(first.guards) or const_int(1), iftrue=to_compound(first.body), iffalse=None)
    current = root
    for path in feasible_paths[1:]:
        node = c_ast.If(cond=and_expr(path.guards) or const_int(1), iftrue=to_compound(path.body), iffalse=None)
        current.iffalse = node
        current = node
    return [root]


def transform_loop_body_to_exclusive(body: c_ast.Compound, variable_names: Sequence[str]) -> c_ast.Compound:
    paths = enumerate_paths(body.block_items or [], variable_names, identity_env(variable_names))
    return c_ast.Compound(block_items=paths_to_exclusive_items(paths))


def transform_program(parsed: ParsedProgram) -> c_ast.FuncDef:
    transformed_main = clone(parsed.main)

    class LoopTransformer(c_ast.NodeVisitor):
        def visit_While(self, node: c_ast.While) -> None:
            if not isinstance(node.stmt, c_ast.Compound):
                node.stmt = c_ast.Compound(block_items=[clone(node.stmt)])
            node.stmt = transform_loop_body_to_exclusive(node.stmt, parsed.local_variables)
            self.generic_visit(node.stmt)

        def visit_For(self, node: c_ast.For) -> None:
            if not isinstance(node.stmt, c_ast.Compound):
                node.stmt = c_ast.Compound(block_items=[clone(node.stmt)])
            node.stmt = transform_loop_body_to_exclusive(node.stmt, parsed.local_variables)
            self.generic_visit(node.stmt)

    LoopTransformer().visit(transformed_main)
    return transformed_main


def emit_program(parsed: ParsedProgram, main: c_ast.FuncDef) -> str:
    parts: List[str] = []
    if parsed.includes:
        parts.extend(parsed.includes)
    else:
        parts.extend(["#include <assert.h>", "#include <stdlib.h>", "#include <stdio.h>"])
    for decl in parsed.extra_output_decls:
        parts.append(decl)
    parts.append("")
    parts.append(GENERATOR.visit(main))
    parts.append("")
    return "\n".join(parts)


def eval_expr(expr: c_ast.Node, state: Dict[str, int]) -> int:
    if isinstance(expr, c_ast.Constant):
        return int(expr.value)
    if isinstance(expr, c_ast.ID):
        return state[expr.name]
    if isinstance(expr, c_ast.BinaryOp):
        left = eval_expr(expr.left, state)
        right = eval_expr(expr.right, state)
        op = expr.op
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            return left // right
        if op == "%":
            return left % right
        if op == "==":
            return int(left == right)
        if op == "!=":
            return int(left != right)
        if op == "<":
            return int(left < right)
        if op == "<=":
            return int(left <= right)
        if op == ">":
            return int(left > right)
        if op == ">=":
            return int(left >= right)
        if op == "&&":
            return int(bool(left) and bool(right))
        if op == "||":
            return int(bool(left) or bool(right))
        raise NotImplementedError(f"unsupported eval binary op: {op}")
    if isinstance(expr, c_ast.UnaryOp):
        value = eval_expr(expr.expr, state)
        if expr.op == "!":
            return int(not bool(value))
        if expr.op == "-":
            return -value
        if expr.op == "+":
            return value
        if expr.op in {"p++", "++"}:
            if not isinstance(expr.expr, c_ast.ID):
                raise NotImplementedError("unsupported increment expression")
            state[expr.expr.name] += 1
            return state[expr.expr.name]
        if expr.op in {"p--", "--"}:
            if not isinstance(expr.expr, c_ast.ID):
                raise NotImplementedError("unsupported decrement expression")
            state[expr.expr.name] -= 1
            return state[expr.expr.name]
    if isinstance(expr, c_ast.FuncCall):
        name = expr.name.name if isinstance(expr.name, c_ast.ID) else GENERATOR.visit(expr.name)
        if name in {"assert", "__VERIFIER_assert"}:
            arg = expr.args.exprs[0]
            cond = eval_expr(arg, state)
            if not cond:
                raise AssertSignal(f"{name} failed")
            return 0
        if name == "printf":
            return 0
        raise NotImplementedError(f"unsupported function call: {name}")
    if isinstance(expr, c_ast.Assignment):
        if not isinstance(expr.lvalue, c_ast.ID):
            raise NotImplementedError("only simple assignment expressions are supported")
        name = expr.lvalue.name
        rhs = eval_expr(expr.rvalue, state)
        if expr.op == "=":
            state[name] = rhs
        elif expr.op == "+=":
            state[name] += rhs
        elif expr.op == "-=":
            state[name] -= rhs
        else:
            raise NotImplementedError(f"unsupported assignment expression op: {expr.op}")
        return state[name]
    if isinstance(expr, c_ast.Cast):
        return eval_expr(expr.expr, state)
    raise NotImplementedError(f"unsupported eval expr: {type(expr).__name__}")


def exec_stmt(stmt: c_ast.Node, state: Dict[str, int], trace: List[Dict[str, int]], observed_vars: Sequence[str]) -> None:
    if isinstance(stmt, c_ast.Compound):
        for item in stmt.block_items or []:
            exec_stmt(item, state, trace, observed_vars)
        return
    if isinstance(stmt, c_ast.Decl):
        state[stmt.name] = eval_expr(stmt.init, state) if stmt.init is not None else 0
        return
    if isinstance(stmt, c_ast.DeclList):
        for decl in stmt.decls:
            exec_stmt(decl, state, trace, observed_vars)
        return
    if isinstance(stmt, c_ast.Assignment):
        if not isinstance(stmt.lvalue, c_ast.ID):
            raise NotImplementedError("only simple assignments are supported")
        name = stmt.lvalue.name
        rhs = eval_expr(stmt.rvalue, state)
        if stmt.op == "=":
            state[name] = rhs
        elif stmt.op == "+=":
            state[name] += rhs
        elif stmt.op == "-=":
            state[name] -= rhs
        else:
            raise NotImplementedError(f"unsupported assignment op: {stmt.op}")
        return
    if isinstance(stmt, c_ast.UnaryOp):
        eval_expr(stmt, state)
        return
    if isinstance(stmt, c_ast.FuncCall):
        eval_expr(stmt, state)
        return
    if isinstance(stmt, c_ast.If):
        cond = eval_expr(stmt.cond, state)
        branch = stmt.iftrue if cond else stmt.iffalse
        if branch is not None:
            exec_stmt(branch, state, trace, observed_vars)
        return
    if isinstance(stmt, c_ast.While):
        while eval_expr(stmt.cond, state):
            exec_stmt(stmt.stmt, state, trace, observed_vars)
            trace.append(snapshot(state, observed_vars))
        return
    if isinstance(stmt, c_ast.For):
        if stmt.init is not None:
            exec_stmt(stmt.init, state, trace, observed_vars)
        while True:
            if stmt.cond is not None and not eval_expr(stmt.cond, state):
                break
            exec_stmt(stmt.stmt, state, trace, observed_vars)
            if stmt.next is not None:
                exec_stmt(stmt.next, state, trace, observed_vars)
            trace.append(snapshot(state, observed_vars))
        return
    if isinstance(stmt, c_ast.Return):
        value = eval_expr(stmt.expr, state) if stmt.expr is not None else 0
        raise ReturnSignal(value)
    raise NotImplementedError(f"unsupported statement: {type(stmt).__name__}")


def snapshot(state: Dict[str, int], observed_vars: Sequence[str]) -> Dict[str, int]:
    return {name: state[name] for name in observed_vars if name in state}


def execute_main(main: c_ast.FuncDef, global_constants: Dict[str, int], observed_vars: Sequence[str]) -> ExecResult:
    state = dict(global_constants)
    trace: List[Dict[str, int]] = []
    try:
        exec_stmt(main.body, state, trace, observed_vars)
        return ExecResult(
            status="ok",
            message="terminated normally",
            trace=trace,
            final_state=snapshot(state, observed_vars),
        )
    except ReturnSignal as ret:
        return ExecResult(
            status="ok",
            message=f"returned {ret.value}",
            trace=trace,
            final_state=snapshot(state, observed_vars),
        )
    except AssertSignal as err:
        return ExecResult(
            status="assert",
            message=err.message,
            trace=trace,
            final_state=snapshot(state, observed_vars),
        )


def verify_equivalence(parsed: ParsedProgram, normalized_main: c_ast.FuncDef) -> Dict[str, object]:
    original = execute_main(parsed.main, parsed.global_constants, parsed.local_variables)
    normalized = execute_main(normalized_main, parsed.global_constants, parsed.local_variables)

    return {
        "repairs": parsed.repairs,
        "original": result_to_dict(original),
        "parallel_exclusive": result_to_dict(normalized),
        "parallel_exclusive_matches_original": results_match(original, normalized),
    }


def result_to_dict(result: ExecResult) -> Dict[str, object]:
    return {
        "status": result.status,
        "message": result.message,
        "trace": result.trace,
        "final_state": result.final_state,
    }


def results_match(a: ExecResult, b: ExecResult) -> bool:
    return (
        a.status == b.status
        and a.message == b.message
        and a.trace == b.trace
        and a.final_state == b.final_state
    )


def batch_transform() -> Dict[str, object]:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    if NORMALIZED_ROOT.exists():
        shutil.rmtree(NORMALIZED_ROOT)
    NORMALIZED_ROOT.mkdir(parents=True, exist_ok=True)

    report: Dict[str, object] = {}

    for benchmark_dir in BENCHMARK_DIRS:
        for source_path in sorted(benchmark_dir.glob("*.c")):
            parsed = parse_program(source_path)
            normalized_main = transform_program(parsed)

            rel_dir = benchmark_dir.name
            (NORMALIZED_ROOT / rel_dir).mkdir(parents=True, exist_ok=True)

            normalized_output = NORMALIZED_ROOT / rel_dir / source_path.name
            normalized_output.write_text(emit_program(parsed, normalized_main))

            report[str(source_path.relative_to(REPO_ROOT))] = verify_equivalence(
                parsed, normalized_main
            )

    REPORT_JSON.write_text(json.dumps(report, indent=2))
    REPORT_MD.write_text(render_report(report))
    return report


def render_report(report: Dict[str, object]) -> str:
    lines = [
        "# Branch Structure Verification Report",
        "",
        "This report compares the repaired original benchmark semantics with the",
        "generated `parallel_exclusive_structure` version.",
        "",
        "| Benchmark | Repairs | Parallel Exclusive |",
        "| --- | --- | --- |",
    ]
    for benchmark, result in sorted(report.items()):
        repairs = "; ".join(result["repairs"]) if result["repairs"] else "none"
        normalized = "PASS" if result["parallel_exclusive_matches_original"] else "FAIL"
        lines.append(f"| `{benchmark}` | {repairs} | {normalized} |")
    lines.append("")
    for benchmark, result in sorted(report.items()):
        lines.append(f"## `{benchmark}`")
        if result["repairs"]:
            lines.append("")
            lines.append("Repairs:")
            for repair in result["repairs"]:
                lines.append(f"- {repair}")
        lines.append("")
        lines.append(
            f"- Parallel exclusive equivalence: {'PASS' if result['parallel_exclusive_matches_original'] else 'FAIL'}"
        )
        lines.append(f"- Original status: `{result['original']['status']}` ({result['original']['message']})")
        lines.append(f"- Final state: `{result['original']['final_state']}`")
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    report = batch_transform()
    failures = [
        benchmark
        for benchmark, result in report.items()
        if not result["parallel_exclusive_matches_original"]
    ]
    if failures:
        print("Transformation finished with verification failures:")
        for failure in failures:
            print(f"  - {failure}")
    else:
        print("Transformation finished successfully. All generated programs matched the repaired original semantics.")
        print(f"Outputs: {NORMALIZED_ROOT}")


if __name__ == "__main__":
    main()
