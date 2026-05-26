#!/usr/bin/env python3
from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from pycparser import c_ast, c_generator

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

import structure_transform as st
import stingx_backend as sb


REPO_ROOT = THIS_DIR
INPUT_ROOT = REPO_ROOT / "BranchStructureTransforms" / "parallel_exclusive_structure"
OUTPUT_ROOT = REPO_ROOT / "BranchStructureTransforms" / "stingx_no_mod_inputs"
GEN_REPORT_JSON = OUTPUT_ROOT / "generation_report.json"
GEN_REPORT_MD = OUTPUT_ROOT / "generation_report.md"
STINGX_REPORT_JSON = OUTPUT_ROOT / "stingx_report.json"
STINGX_REPORT_MD = OUTPUT_ROOT / "stingx_report.md"
GENERATOR = c_generator.CGenerator()


@dataclass
class Branch:
    guard: Optional[c_ast.Node]
    body: List[c_ast.Node]


@dataclass
class LoopInfo:
    loop_kind: str
    cond: Optional[c_ast.Node]
    body_items: List[c_ast.Node]
    next_stmt: Optional[c_ast.Node]


@dataclass
class Transition:
    src: str
    dst: str
    constraints: List[str]
    updates: List[str]


def clone(node):
    return st.clone(node)


def const_int(value: int) -> c_ast.Constant:
    return c_ast.Constant(type="int", value=str(value))


def bool_const(value: bool) -> c_ast.Constant:
    return const_int(1 if value else 0)


def id_expr(name: str) -> c_ast.ID:
    return c_ast.ID(name=name)


def parse_normalized_program(path: Path) -> st.ParsedProgram:
    return st.parse_program(path)


def extract_loop(main: c_ast.FuncDef) -> Tuple[List[c_ast.Node], LoopInfo]:
    pre_items: List[c_ast.Node] = []
    loop_node = None
    for item in main.body.block_items or []:
        if isinstance(item, (c_ast.While, c_ast.For)):
            loop_node = item
            break
        pre_items.append(clone(item))
    if loop_node is None:
        raise ValueError("no loop found")
    if isinstance(loop_node, c_ast.While):
        body_items = st.block_items(loop_node.stmt)
        return pre_items, LoopInfo("while", clone(loop_node.cond), body_items, None)
    body_items = st.block_items(loop_node.stmt)
    return pre_items, LoopInfo("for", clone(loop_node.cond), body_items, clone(loop_node.next))


def execute_prefix(stmts: Sequence[c_ast.Node], global_constants: Dict[str, int], observed_vars: Sequence[str]) -> Dict[str, int]:
    state = dict(global_constants)
    trace: List[Dict[str, int]] = []
    for stmt in stmts:
        st.exec_stmt(stmt, state, trace, observed_vars)
    return state


def is_ignored_call(stmt: c_ast.Node) -> bool:
    if not isinstance(stmt, c_ast.FuncCall):
        return False
    if isinstance(stmt.name, c_ast.ID) and stmt.name.name in {"assert", "__VERIFIER_assert", "printf"}:
        return True
    return False


def filter_state_statements(stmts: Iterable[c_ast.Node]) -> List[c_ast.Node]:
    result: List[c_ast.Node] = []
    for stmt in stmts:
        if isinstance(stmt, (c_ast.Assignment, c_ast.Decl, c_ast.UnaryOp)):
            result.append(clone(stmt))
        elif isinstance(stmt, c_ast.FuncCall):
            if not is_ignored_call(stmt):
                raise NotImplementedError(f"unsupported function call in loop body: {GENERATOR.visit(stmt)}")
        elif isinstance(stmt, c_ast.If):
            raise NotImplementedError("nested if should not appear after normalization")
        elif isinstance(stmt, c_ast.Return):
            continue
        else:
            raise NotImplementedError(f"unsupported statement in loop body: {type(stmt).__name__}")
    return result


def extract_branches(loop_info: LoopInfo) -> List[Branch]:
    items = loop_info.body_items
    if not items:
        return [Branch(None, [])]
    if len(items) == 1 and isinstance(items[0], c_ast.If):
        return extract_if_chain(items[0])
    return [Branch(None, filter_state_statements(items))]


def extract_if_chain(node: c_ast.If) -> List[Branch]:
    branches = [Branch(clone(node.cond), filter_state_statements(st.block_items(node.iftrue)))]
    current_else = node.iffalse
    while isinstance(current_else, c_ast.If):
        branches.append(Branch(clone(current_else.cond), filter_state_statements(st.block_items(current_else.iftrue))))
        current_else = current_else.iffalse
    if current_else is not None:
        branches.append(Branch(None, filter_state_statements(st.block_items(current_else))))
    return branches


def collect_ids(expr: c_ast.Node) -> Set[str]:
    names: Set[str] = set()

    class Visitor(c_ast.NodeVisitor):
        def visit_ID(self, node: c_ast.ID) -> None:
            names.add(node.name)

    Visitor().visit(expr)
    return names


def collect_direct_mod_sets(loop_info: LoopInfo) -> Dict[int, Set[str]]:
    direct: Dict[int, Set[str]] = {}

    class Visitor(c_ast.NodeVisitor):
        def visit_BinaryOp(self, node: c_ast.BinaryOp) -> None:
            if node.op == "%" and isinstance(node.right, c_ast.Constant):
                mod = int(node.right.value)
                direct.setdefault(mod, set()).update(collect_mod_base_vars(node.left))
            self.generic_visit(node)

    visitor = Visitor()
    if loop_info.cond is not None:
        visitor.visit(loop_info.cond)
    for item in loop_info.body_items:
        visitor.visit(item)
    if loop_info.next_stmt is not None:
        visitor.visit(loop_info.next_stmt)
    return direct


def collect_mod_base_vars(expr: c_ast.Node) -> Set[str]:
    if isinstance(expr, c_ast.ID):
        return {expr.name}
    if isinstance(expr, c_ast.Constant):
        return set()
    if isinstance(expr, c_ast.BinaryOp):
        if expr.op == "%":
            return set()
        return collect_mod_base_vars(expr.left) | collect_mod_base_vars(expr.right)
    if isinstance(expr, c_ast.UnaryOp):
        return collect_mod_base_vars(expr.expr)
    if isinstance(expr, c_ast.Cast):
        return collect_mod_base_vars(expr.expr)
    return set()


def collect_assignments(loop_info: LoopInfo, variable_names: Sequence[str]) -> Dict[str, List[c_ast.Node]]:
    assignments: Dict[str, List[c_ast.Node]] = {name: [] for name in variable_names}
    for branch in extract_branches(loop_info):
        for stmt in branch.body + ([loop_info.next_stmt] if loop_info.next_stmt is not None else []):
            if stmt is None:
                continue
            update_assignment_map(assignments, stmt)
    return assignments


def update_assignment_map(assignments: Dict[str, List[c_ast.Node]], stmt: c_ast.Node) -> None:
    if isinstance(stmt, c_ast.Assignment):
        if isinstance(stmt.lvalue, c_ast.ID):
            assignments.setdefault(stmt.lvalue.name, []).append(clone(stmt.rvalue))
        return
    if isinstance(stmt, c_ast.UnaryOp) and isinstance(stmt.expr, c_ast.ID):
        name = stmt.expr.name
        if stmt.op in {"p++", "++", "p--", "--"}:
            assignments.setdefault(name, []).append(clone(stmt))
        return
    if isinstance(stmt, c_ast.Decl) and stmt.init is not None:
        assignments.setdefault(stmt.name, []).append(clone(stmt.init))


def variables_outside_mod(expr: c_ast.Node) -> Set[str]:
    if isinstance(expr, c_ast.ID):
        return {expr.name}
    if isinstance(expr, c_ast.Constant):
        return set()
    if isinstance(expr, c_ast.BinaryOp):
        if expr.op == "%":
            return set()
        return variables_outside_mod(expr.left) | variables_outside_mod(expr.right)
    if isinstance(expr, c_ast.UnaryOp):
        return variables_outside_mod(expr.expr)
    if isinstance(expr, c_ast.Cast):
        return variables_outside_mod(expr.expr)
    if isinstance(expr, c_ast.Assignment):
        return variables_outside_mod(expr.rvalue)
    return set()


def derive_modular_sets(loop_info: LoopInfo, variable_names: Sequence[str]) -> Dict[int, Set[str]]:
    direct = collect_direct_mod_sets(loop_info)
    assignments = collect_assignments(loop_info, variable_names)
    result: Dict[int, Set[str]] = {mod: set(vars_) for mod, vars_ in direct.items()}
    changed = True
    while changed:
        changed = False
        for mod, vars_ in list(result.items()):
            queue = list(vars_)
            seen = set(vars_)
            while queue:
                target = queue.pop()
                for rhs in assignments.get(target, []):
                    for dep in variables_outside_mod(rhs):
                        if dep not in seen:
                            seen.add(dep)
                            queue.append(dep)
                            changed = True
            result[mod] = seen
    return result


def lcm_list(values: Sequence[int]) -> int:
    result = 1
    for value in values:
        result = math.lcm(result, value)
    return result


def derive_var_moduli(mod_sets: Dict[int, Set[str]]) -> Dict[str, List[int]]:
    mapping: Dict[str, List[int]] = {}
    for mod, vars_ in mod_sets.items():
        for var in vars_:
            mapping.setdefault(var, []).append(mod)
    for var in mapping:
        mapping[var] = sorted(set(mapping[var]))
    return mapping


def assigned_in_loop(loop_info: LoopInfo) -> Set[str]:
    assigned: Set[str] = set()
    for branch in extract_branches(loop_info):
        for stmt in branch.body:
            assigned |= assigned_by_stmt(stmt)
    if loop_info.next_stmt is not None:
        assigned |= assigned_by_stmt(loop_info.next_stmt)
    return assigned


def assigned_by_stmt(stmt: c_ast.Node) -> Set[str]:
    if isinstance(stmt, c_ast.Assignment) and isinstance(stmt.lvalue, c_ast.ID):
        return {stmt.lvalue.name}
    if isinstance(stmt, c_ast.UnaryOp) and isinstance(stmt.expr, c_ast.ID):
        if stmt.op in {"p++", "++", "p--", "--"}:
            return {stmt.expr.name}
    if isinstance(stmt, c_ast.Decl):
        return {stmt.name}
    return set()


def derive_exact_constants(initial_state: Dict[str, int], loop_info: LoopInfo) -> Dict[str, int]:
    updated = assigned_in_loop(loop_info)
    return {name: value for name, value in initial_state.items() if name not in updated}


def eval_mod_expr(
    expr: c_ast.Node,
    modulus: int,
    residues: Dict[str, int],
    var_lcms: Dict[str, int],
    exact_constants: Dict[str, int],
) -> int:
    if isinstance(expr, c_ast.Constant):
        return int(expr.value) % modulus
    if isinstance(expr, c_ast.ID):
        if expr.name in exact_constants:
            return exact_constants[expr.name] % modulus
        if expr.name in residues:
            return residues[expr.name] % modulus
        raise KeyError(f"missing residue/exact value for {expr.name}")
    if isinstance(expr, c_ast.BinaryOp):
        if expr.op == "%":
            if not isinstance(expr.right, c_ast.Constant):
                raise NotImplementedError("non-constant modulus is unsupported")
            inner_mod = int(expr.right.value)
            value = eval_mod_expr(expr.left, inner_mod, residues, var_lcms, exact_constants)
            return value % modulus
        left = eval_mod_expr(expr.left, modulus, residues, var_lcms, exact_constants)
        right = eval_mod_expr(expr.right, modulus, residues, var_lcms, exact_constants)
        if expr.op == "+":
            return (left + right) % modulus
        if expr.op == "-":
            return (left - right) % modulus
        if expr.op == "*":
            return (left * right) % modulus
        raise NotImplementedError(f"unsupported modular operator {expr.op}")
    if isinstance(expr, c_ast.UnaryOp):
        value = eval_mod_expr(expr.expr, modulus, residues, var_lcms, exact_constants)
        if expr.op == "-":
            return (-value) % modulus
        if expr.op == "+":
            return value
    if isinstance(expr, c_ast.Cast):
        return eval_mod_expr(expr.expr, modulus, residues, var_lcms, exact_constants)
    raise NotImplementedError(f"unsupported modular expression: {type(expr).__name__}")


def eliminate_mod_expr(
    expr: c_ast.Node,
    residues: Dict[str, int],
    var_lcms: Dict[str, int],
    exact_constants: Dict[str, int],
) -> c_ast.Node:
    if isinstance(expr, c_ast.ID):
        if expr.name in exact_constants:
            return const_int(exact_constants[expr.name])
        return clone(expr)
    if isinstance(expr, c_ast.Constant):
        return clone(expr)
    if isinstance(expr, c_ast.BinaryOp):
        if expr.op == "%" and isinstance(expr.right, c_ast.Constant):
            mod = int(expr.right.value)
            value = eval_mod_expr(expr.left, mod, residues, var_lcms, exact_constants)
            return const_int(value)
        left = eliminate_mod_expr(expr.left, residues, var_lcms, exact_constants)
        right = eliminate_mod_expr(expr.right, residues, var_lcms, exact_constants)
        return constant_fold_binary(expr.op, left, right)
    if isinstance(expr, c_ast.UnaryOp):
        inner = eliminate_mod_expr(expr.expr, residues, var_lcms, exact_constants)
        return constant_fold_unary(expr.op, inner)
    if isinstance(expr, c_ast.Cast):
        return eliminate_mod_expr(expr.expr, residues, var_lcms, exact_constants)
    return clone(expr)


def is_const(node: c_ast.Node) -> bool:
    return isinstance(node, c_ast.Constant)


def const_value(node: c_ast.Node) -> int:
    return int(node.value)


def constant_fold_binary(op: str, left: c_ast.Node, right: c_ast.Node) -> c_ast.Node:
    if is_const(left) and is_const(right):
        l = const_value(left)
        r = const_value(right)
        if op == "+":
            return const_int(l + r)
        if op == "-":
            return const_int(l - r)
        if op == "*":
            return const_int(l * r)
        if op == "/":
            return const_int(l // r)
        if op == "==":
            return bool_const(l == r)
        if op == "!=":
            return bool_const(l != r)
        if op == "<":
            return bool_const(l < r)
        if op == "<=":
            return bool_const(l <= r)
        if op == ">":
            return bool_const(l > r)
        if op == ">=":
            return bool_const(l >= r)
        if op == "&&":
            return bool_const(bool(l) and bool(r))
        if op == "||":
            return bool_const(bool(l) or bool(r))
    if op == "&&":
        if is_const(left):
            return right if const_value(left) != 0 else const_int(0)
        if is_const(right):
            return left if const_value(right) != 0 else const_int(0)
    if op == "||":
        if is_const(left):
            return const_int(1) if const_value(left) != 0 else right
        if is_const(right):
            return const_int(1) if const_value(right) != 0 else left
    return c_ast.BinaryOp(op=op, left=left, right=right)


def constant_fold_unary(op: str, inner: c_ast.Node) -> c_ast.Node:
    if is_const(inner):
        value = const_value(inner)
        if op == "!":
            return bool_const(not bool(value))
        if op == "-":
            return const_int(-value)
        if op == "+":
            return const_int(value)
    return c_ast.UnaryOp(op=op, expr=inner)


def expr_is_true(expr: Optional[c_ast.Node]) -> bool:
    return expr is None or (is_const(expr) and const_value(expr) != 0)


def expr_is_false(expr: Optional[c_ast.Node]) -> bool:
    return expr is not None and is_const(expr) and const_value(expr) == 0


def guard_to_constraints(expr: Optional[c_ast.Node]) -> List[str]:
    if expr is None or expr_is_true(expr):
        return []
    if expr_is_false(expr):
        return ["0 = 1"]
    constraints: List[str] = []
    flatten_guard(expr, constraints)
    return constraints


def flatten_guard(expr: c_ast.Node, out: List[str]) -> None:
    if isinstance(expr, c_ast.BinaryOp) and expr.op == "&&":
        flatten_guard(expr.left, out)
        flatten_guard(expr.right, out)
        return
    if isinstance(expr, c_ast.UnaryOp) and expr.op == "!":
        neg = negate_constraint(expr.expr)
        out.append(neg)
        return
    out.append(expr_to_string(normalize_integer_constraint(expr)))


def negate_constraint(expr: c_ast.Node) -> str:
    if isinstance(expr, c_ast.BinaryOp):
        mapping = {"==": "!=", "!=": "==", "<": ">=", "<=": ">", ">": "<=", ">=": "<"}
        if expr.op in mapping:
            return expr_to_string(normalize_integer_constraint(c_ast.BinaryOp(op=mapping[expr.op], left=clone(expr.left), right=clone(expr.right))))
    raise NotImplementedError(f"unsupported negated guard: {GENERATOR.visit(expr)}")


def normalize_integer_constraint(expr: c_ast.Node) -> c_ast.Node:
    if isinstance(expr, c_ast.BinaryOp):
        if expr.op == "<":
            return c_ast.BinaryOp(
                op="<=",
                left=clone(expr.left),
                right=c_ast.BinaryOp(op="-", left=clone(expr.right), right=const_int(1)),
            )
        if expr.op == ">":
            return c_ast.BinaryOp(
                op=">=",
                left=clone(expr.left),
                right=c_ast.BinaryOp(op="+", left=clone(expr.right), right=const_int(1)),
            )
    return expr


def expr_to_string(expr: c_ast.Node) -> str:
    return GENERATOR.visit(expr)


def branch_symbolic_env(variable_names: Sequence[str], body: Sequence[c_ast.Node], next_stmt: Optional[c_ast.Node]) -> Tuple[Dict[str, c_ast.Node], Set[str]]:
    env = st.identity_env(variable_names)
    updated: Set[str] = set()
    stmts = list(body)
    if next_stmt is not None:
        stmts.append(clone(next_stmt))
    for stmt in stmts:
        updated |= assigned_by_stmt(stmt)
        env = st.update_symbolic_env_from_stmt(env, stmt)
    return env, updated


def simplify_linear_expr(expr: c_ast.Node, residues: Dict[str, int], var_lcms: Dict[str, int], exact_constants: Dict[str, int]) -> c_ast.Node:
    return eliminate_mod_expr(expr, residues, var_lcms, exact_constants)


def location_name(order: Sequence[str], residues: Dict[str, int]) -> str:
    if not order:
        return "l0"
    return "l_" + "_".join(str(residues[var]) for var in order)


def display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def build_stingx_for_program(
    path: Path,
    output_root: Path = OUTPUT_ROOT,
    output_group: Optional[str] = None,
) -> Dict[str, object]:
    parsed = parse_normalized_program(path)
    pre_items, loop_info = extract_loop(parsed.main)
    observed = parsed.local_variables
    initial_prefix = list(pre_items)
    if loop_info.loop_kind == "for":
        init_state = dict(parsed.global_constants)
        trace: List[Dict[str, int]] = []
        for stmt in pre_items:
            st.exec_stmt(stmt, init_state, trace, observed)
        if isinstance(parsed.main.body.block_items[len(pre_items)], c_ast.For):
            for_init = parsed.main.body.block_items[len(pre_items)].init
            if for_init is not None:
                st.exec_stmt(for_init, init_state, trace, observed)
    else:
        init_state = execute_prefix(pre_items, parsed.global_constants, observed)

    exact_constants = derive_exact_constants(init_state, loop_info)
    mod_sets = derive_modular_sets(loop_info, observed)
    var_moduli = derive_var_moduli(mod_sets)
    var_lcms = {var: lcm_list(mods) for var, mods in var_moduli.items()}
    residue_order = sorted(var_lcms)

    branches = extract_branches(loop_info)
    init_residues = {var: init_state[var] % var_lcms[var] for var in residue_order}
    init_loc = location_name(residue_order, init_residues)

    queue = [init_residues]
    visited: Dict[str, Dict[str, int]] = {init_loc: init_residues}
    transitions: List[Transition] = []
    tid = 0

    while queue:
        residues = queue.pop(0)
        src = location_name(residue_order, residues)
        for branch in branches:
            guard = branch.guard
            simp_guard = simplify_linear_expr(guard, residues, var_lcms, exact_constants) if guard is not None else None
            if expr_is_false(simp_guard):
                continue

            env, updated_vars = branch_symbolic_env(observed, branch.body, loop_info.next_stmt)
            constraints: List[str] = []
            loop_cond = simplify_linear_expr(loop_info.cond, residues, var_lcms, exact_constants) if loop_info.cond is not None else None
            if expr_is_false(loop_cond):
                continue
            constraints.extend(guard_to_constraints(loop_cond))
            constraints.extend(guard_to_constraints(simp_guard))

            next_residues = dict(residues)
            updates: List[str] = []
            for var in observed:
                final_expr = env[var]
                simp_expr = simplify_linear_expr(final_expr, residues, var_lcms, exact_constants)
                updates.append(f"'{var} = {expr_to_string(simp_expr)}")
                if var in var_lcms:
                    next_residues[var] = eval_mod_expr(final_expr, var_lcms[var], residues, var_lcms, exact_constants)

            dst = location_name(residue_order, next_residues)
            transitions.append(Transition(src, dst, constraints, updates))
            if dst not in visited:
                visited[dst] = next_residues
                queue.append(next_residues)
            tid += 1

    group = path.parent.name if output_group is None else output_group
    out_dir = output_root if not group else output_root / group
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{path.stem}.in"
    out_path.write_text(render_stingx_input(parsed.local_variables, init_state, init_loc, list(visited), transitions))

    return {
        "source": display_path(path),
        "output": display_path(out_path),
        "mod_sets": {str(mod): sorted(vars_) for mod, vars_ in sorted(mod_sets.items())},
        "var_moduli": {var: mods for var, mods in sorted(var_moduli.items())},
        "reachable_locations": sorted(visited),
        "transition_count": len(transitions),
        "repairs": parsed.repairs,
    }


def render_stingx_input(
    variables: Sequence[str],
    init_state: Dict[str, int],
    init_loc: str,
    locations: Sequence[str],
    transitions: Sequence[Transition],
) -> str:
    lines: List[str] = []
    lines.append("variable [" + " ".join(variables) + "]")
    lines.append("")
    lines.append(f"Location {init_loc}")
    for var in variables:
        if var in init_state:
            lines.append(f"{var} = {init_state[var]}")
    for loc in locations:
        if loc == init_loc:
            continue
        lines.append(f"Location {loc}")
    lines.append("")
    for idx, trans in enumerate(transitions):
        lines.append(f"Transition t{idx}: {trans.src}, {trans.dst},")
        for cons in trans.constraints:
            lines.append(cons)
        for upd in trans.updates:
            lines.append(upd)
        lines.append("")
    lines.append("end")
    lines.append("")
    return "\n".join(lines)


def render_generation_report(report: Dict[str, object]) -> str:
    lines = [
        "# Stingx Input Generation Report",
        "",
        "| Source | Output | Locations | Transitions |",
        "| --- | --- | --- | --- |",
    ]
    for source, info in sorted(report.items()):
        lines.append(
            f"| `{source}` | `{info['output']}` | {len(info['reachable_locations'])} | {info['transition_count']} |"
        )
    lines.append("")
    return "\n".join(lines)


def run_stingx_on_outputs(report: Dict[str, object]) -> Dict[str, object]:
    files = [REPO_ROOT / info["output"] for _, info in sorted(report.items())]
    if not files:
        return {}
    results: Dict[str, object] = {}
    for path in files:
        result = sb.run_stingx_once(path, timeout_seconds=40)
        results[sb.display_path(path)] = {
            "return_code": result["return_code"],
            "has_invariant_output": result["has_invariant_output"],
        }
    STINGX_REPORT_JSON.write_text(json.dumps(results, indent=2))
    STINGX_REPORT_MD.write_text(render_stingx_report(results))
    return results


def render_stingx_report(results: Dict[str, object]) -> str:
    lines = [
        "# Stingx Execution Report",
        "",
        "| Input | Invariant Output |",
        "| --- | --- |",
    ]
    for path, info in sorted(results.items()):
        lines.append(f"| `{path}` | {'YES' if info['has_invariant_output'] else 'NO'} |")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    report: Dict[str, object] = {}
    for path in sorted(INPUT_ROOT.rglob("*.c")):
        info = build_stingx_for_program(path)
        report[info["source"]] = info
    GEN_REPORT_JSON.write_text(json.dumps(report, indent=2))
    GEN_REPORT_MD.write_text(render_generation_report(report))
    print(f"Generated {len(report)} .in files under {OUTPUT_ROOT}")
    if "--run-stingx" in sys.argv[1:]:
        results = run_stingx_on_outputs(report)
        ok = sum(1 for info in results.values() if info["has_invariant_output"])
        print(f"Stingx produced invariant output for {ok}/{len(results)} inputs")


if __name__ == "__main__":
    main()
