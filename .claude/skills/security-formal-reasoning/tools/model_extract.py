"""model_extract: generate a verifiable model of a Python web codebase, then check it with Z3.

Stage 1  extract(root) -> model (plain dict / JSON)
    functions   every def (module:qualname, name, file, line) with the names it calls
    routes      every HTTP/websocket route (FastAPI/Starlette/Flask-style decorators) with the
                guard names that run before the handler: Depends(...) in the signature,
                decorator `dependencies=[...]`, router-level `dependencies=[...]`, and
                `include_router(..., dependencies=[...])`
    mounted     whether each router is passed to some include_router/register_blueprint call

Stage 2  check_guarded(model, guards=..., sinks=...)
    Property: every route whose handler can reach a sink is protected by at least one of `guards`.
    Solved as Datalog over the call graph with z3.Fixedpoint (sat/unsat), cross-checked against an
    independent BFS. A violation comes with a concrete call path.

SOUNDNESS (read before trusting a verdict)
  * The call graph is an OVER-approximation: a call to `x.foo()` is linked to EVERY function named
    `foo`; functions passed as arguments (callbacks, background tasks) and Celery-style `.delay()`
    are linked too. So "no violation" is meaningful (modulo the assumptions below), while a reported
    path is only a LEAD: confirm feasibility by reading the code before calling it REFUTED.
  * Not modelled (register as assumptions A-###): dynamic dispatch via getattr/strings, calls made
    by frameworks outside the AST (middleware, signals, ORM events), decorators that change
    behaviour, code outside `root`, and whether the framework runs dependencies before the handler.
  * `Unsupported`/skipped files are listed in model["warnings"]; a non-empty list weakens the verdict.

No network. Reads source files only. Writes only what you pass to the CLI (--out).
Requires the standard library and z3-solver.

CLI
  python model_extract.py extract <root> --out model.json
  python model_extract.py check   model.json --guards require_operator,get_current_user --sinks delete,execute
  python model_extract.py matrix  model.json
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import pathlib
import sys

SKIP_DIRS = {".git", ".venv", "venv", "env", "node_modules", "__pycache__", "site-packages", ".tox",
             "build", "dist", ".mypy_cache", ".pytest_cache", "migrations", "alembic"}
HTTP = {"get", "post", "put", "patch", "delete", "head", "options", "websocket", "api_route", "route"}
TASK_CALLS = {"delay", "apply_async", "apply", "s", "si", "send_task"}
ROUTER_CTORS = {"APIRouter", "FastAPI", "Blueprint", "Router"}
INCLUDERS = {"include_router", "register_blueprint", "mount"}


def _simple(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _const_str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _depends_names(node):
    """Names inside Depends(x) / Security(x) anywhere under `node`."""
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Call) and _simple(n.func) in ("Depends", "Security") and n.args:
            nm = _simple(n.args[0])
            if nm:
                out.append(nm)
    return out


def _module_name(root: pathlib.Path, path: pathlib.Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class _FileVisitor(ast.NodeVisitor):
    def __init__(self, module: str, rel: str, model: dict):
        self.module, self.rel, self.m = module, rel, model
        self.stack: list[str] = []
        self.func_stack: list[dict] = []
        self.imports: dict[str, tuple[str, str]] = {}  # alias -> (module, original name)
        self.routers: dict[str, dict] = {}              # var -> {prefix, deps}

    # imports ---------------------------------------------------------------
    def visit_ImportFrom(self, n):
        mod = ("." * n.level) + (n.module or "")
        for a in n.names:
            self.imports[a.asname or a.name] = (mod, a.name)

    # definitions -----------------------------------------------------------
    def visit_ClassDef(self, n):
        self.stack.append(n.name)
        self.generic_visit(n)
        self.stack.pop()

    def visit_FunctionDef(self, n):
        qual = ".".join(self.stack + [n.name])
        fid = f"{self.module}:{qual}"
        f = {"id": fid, "name": n.name, "file": self.rel, "line": n.lineno, "calls": set()}
        self.m["functions"].append(f)
        sig_deps = []
        for d in list(n.args.defaults) + [d for d in n.args.kw_defaults if d]:
            sig_deps += _depends_names(d)
        for dec in n.decorator_list:
            self._maybe_route(dec, f, sig_deps)
        self.stack.append(n.name)
        self.func_stack.append(f)
        self.generic_visit(n)
        self.func_stack.pop()
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def _maybe_route(self, dec, f, sig_deps):
        if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.func.attr in HTTP):
            return
        var = _simple(dec.func.value)
        path = _const_str(dec.args[0]) if dec.args else None
        for kw in dec.keywords:
            if kw.arg == "path":
                path = _const_str(kw.value)
        deco_deps = []
        for kw in dec.keywords:
            if kw.arg == "dependencies":
                deco_deps += _depends_names(kw.value)
        self.m["routes"].append({
            "handler": f["id"], "method": dec.func.attr.upper(), "path": path, "file": self.rel,
            "line": dec.lineno, "router": [self.module, var], "guards": sorted(set(sig_deps + deco_deps)),
        })

    # router objects and includes ------------------------------------------
    def visit_Assign(self, n):
        if isinstance(n.value, ast.Call) and _simple(n.value.func) in ROUTER_CTORS:
            prefix, deps = None, []
            for kw in n.value.keywords:
                if kw.arg == "prefix":
                    prefix = _const_str(kw.value)
                if kw.arg == "dependencies":
                    deps += _depends_names(kw.value)
            for t in n.targets:
                if isinstance(t, ast.Name):
                    self.m["routers"].append({"module": self.module, "var": t.id, "prefix": prefix,
                                              "guards": sorted(set(deps)), "file": self.rel,
                                              "root_app": _simple(n.value.func) in ("FastAPI", "Flask")})
        self.generic_visit(n)

    # calls -----------------------------------------------------------------
    def visit_Call(self, n):
        name = _simple(n.func)
        if name in INCLUDERS and n.args:
            alias = _simple(n.args[0])
            deps = []
            for kw in n.keywords:
                if kw.arg == "dependencies":
                    deps += _depends_names(kw.value)
            self.m["includes"].append({"module": self.module, "alias": alias, "guards": sorted(set(deps)),
                                       "imports": dict(self.imports), "file": self.rel, "line": n.lineno})
        if self.func_stack:
            cur = self.func_stack[-1]["calls"]
            if name:
                cur.add(name)
            if name in TASK_CALLS and isinstance(n.func, ast.Attribute):
                inner = _simple(n.func.value)
                if inner:
                    cur.add(inner)
            for a in list(n.args) + [k.value for k in n.keywords]:   # callbacks / background tasks
                if isinstance(a, (ast.Name, ast.Attribute)):
                    nm = _simple(a)
                    if nm:
                        cur.add(nm)
        self.generic_visit(n)


def extract(root: str | pathlib.Path) -> dict:
    root = pathlib.Path(root).resolve()
    model = {"root_name": root.name, "functions": [], "routes": [], "routers": [], "includes": [], "warnings": []}
    for p in sorted(root.rglob("*.py")):
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        rel = p.relative_to(root).as_posix()
        try:
            tree = ast.parse(p.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError, ValueError) as e:
            model["warnings"].append(f"skipped {rel}: {type(e).__name__}")
            continue
        _FileVisitor(_module_name(root, p), rel, model).visit(tree)
    for f in model["functions"]:
        f["calls"] = sorted(f["calls"])
    _resolve_routers(model)
    return model


def _match_module(a: str, b: str) -> bool:
    a, b = a.lstrip("."), b.lstrip(".")
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def _resolve_routers(model: dict) -> None:
    """Attach router-level and include-level guards to routes; mark mounted routers."""
    routers = {(r["module"], r["var"]): r for r in model["routers"]}
    for r in model["routers"]:
        r["mounted"] = bool(r.get("root_app"))   # a FastAPI/Flask app object serves its own routes
        r["include_guards"] = []
    for inc in model["includes"]:
        target = None
        if inc["alias"] in inc["imports"]:
            mod, orig = inc["imports"][inc["alias"]]
            cands = [r for r in model["routers"] if r["var"] == orig and _match_module(r["module"], mod)]
            if not cands:   # `from pkg import routes` then include_router(routes.router)
                cands = [r for r in model["routers"] if r["var"] == inc["alias"] and _match_module(r["module"], mod)]
            target = cands[0] if cands else None
        else:
            target = routers.get((inc["module"], inc["alias"]))
        if target:
            target["mounted"] = True
            target["include_guards"] += inc["guards"]
        else:
            model["warnings"].append(f"include_router({inc['alias']}) at {inc['file']}:{inc['line']} not resolved to a router")
    for rt in model["routes"]:
        r = routers.get(tuple(rt["router"]))
        rt["mounted"] = bool(r and r["mounted"])
        if r:
            rt["guards"] = sorted(set(rt["guards"]) | set(r["guards"]) | set(r["include_guards"]))
            if r["prefix"] and rt["path"] is not None:
                rt["path"] = r["prefix"].rstrip("/") + rt["path"]
        else:
            model["warnings"].append(f"route {rt['file']}:{rt['line']} uses a router object not created in its module")


# ---------------------------------------------------------------------------------- stage 2
def _graph(model: dict, sinks: list[str]):
    ids = [f["id"] for f in model["functions"]]
    idx = {fid: i for i, fid in enumerate(ids)}
    by_name = collections.defaultdict(list)
    for f in model["functions"]:
        by_name[f["name"]].append(idx[f["id"]])
    sink_nodes = {}
    for s in sinks:                              # one virtual node per sink name (covers external calls)
        sink_nodes[s] = len(ids) + len(sink_nodes)
    edges = set()
    for f in model["functions"]:
        i = idx[f["id"]]
        for c in f["calls"]:
            for j in by_name.get(c, []):
                edges.add((i, j))
            if c in sink_nodes:
                edges.add((i, sink_nodes[c]))
    for s, node in sink_nodes.items():           # a defined function named like a sink also counts
        for j in by_name.get(s, []):
            edges.add((j, node))
    labels = ids + [f"<sink:{s}>" for s in sink_nodes]
    return idx, labels, edges, set(sink_nodes.values())


def _bfs_path(edges, start, targets):
    adj = collections.defaultdict(list)
    for a, b in edges:
        adj[a].append(b)
    prev, q = {start: None}, collections.deque([start])
    while q:
        u = q.popleft()
        if u in targets:
            path = []
            while u is not None:
                path.append(u)
                u = prev[u]
            return path[::-1]
        for v in adj[u]:
            if v not in prev:
                prev[v] = u
                q.append(v)
    return None


def _datalog_violation(n_nodes, edges, starts, targets) -> str:
    """'sat' if some start can reach some target, else 'unsat' (z3 Datalog engine)."""
    import z3
    k = max(1, (n_nodes + 1).bit_length())
    S = z3.BitVecSort(k)
    fp = z3.Fixedpoint()
    fp.set(engine="datalog")
    edge = z3.Function("edge", S, S, z3.BoolSort())
    reach = z3.Function("reach", S, S, z3.BoolSort())
    start = z3.Function("start", S, z3.BoolSort())
    target = z3.Function("target", S, z3.BoolSort())
    bad = z3.Function("bad", z3.BoolSort())
    for rel in (edge, reach, start, target, bad):
        fp.register_relation(rel)
    a, b, c = z3.BitVecs("a b c", k)
    fp.declare_var(a, b, c)
    fp.rule(reach(a, a), start(a))
    fp.rule(reach(a, c), [reach(a, b), edge(b, c)])
    fp.rule(bad(), [start(a), reach(a, b), target(b)])
    V = lambda i: z3.BitVecVal(i, k)
    for x, y in edges:
        fp.fact(edge(V(x), V(y)))
    for s in starts:
        fp.fact(start(V(s)))
    for t in targets:
        fp.fact(target(V(t)))
    return str(fp.query(bad()))


def check_guarded(model: dict, *, guards: list[str], sinks: list[str], verbose: bool = True) -> dict:
    """Prove: every route that can reach a sink is guarded by one of `guards`."""
    idx, labels, edges, sink_nodes = _graph(model, sinks)
    handlers = {rt["handler"]: rt for rt in model["routes"] if rt["handler"] in idx}
    reaching, unguarded = [], []
    for h, rt in handlers.items():
        if _bfs_path(edges, idx[h], sink_nodes):
            reaching.append(h)
            if not (set(rt["guards"]) & set(guards)):
                unguarded.append(h)
    # solver verdict (independent of the BFS above)
    starts = {idx[h] for h, rt in handlers.items() if not (set(rt["guards"]) & set(guards))}
    solver = _datalog_violation(len(labels), edges, starts, sink_nodes)
    consistent = (solver == "sat") == bool(unguarded)
    witnesses = []
    for h in unguarded:
        path = _bfs_path(edges, idx[h], sink_nodes)
        witnesses.append({"route": f"{handlers[h]['method']} {handlers[h]['path']}",
                          "at": f"{handlers[h]['file']}:{handlers[h]['line']}",
                          "guards": handlers[h]["guards"], "path": [labels[i] for i in path]})
    res = {
        "guards": guards, "sinks": sinks, "routes_total": len(model["routes"]),
        "routes_reaching_sink": len(reaching), "solver": solver, "bfs_agrees": consistent,
        "violations": witnesses, "unmounted_routes": [f"{r['file']}:{r['line']}" for r in model["routes"] if not r["mounted"]],
        "warnings": model["warnings"], "non_vacuous": len(reaching) > 0,
    }
    # positive control: dropping the guards of each guarded route that reaches a sink must create a violation
    killed, survived = 0, []
    for h in reaching:
        rt = handlers[h]
        if not (set(rt["guards"]) & set(guards)):
            continue
        m2 = json.loads(json.dumps(model))
        for r2 in m2["routes"]:
            if r2["handler"] == h:
                r2["guards"] = []
        out = check_guarded_quiet(m2, guards, sinks)
        if out:
            killed += 1
        else:
            survived.append(h)
    res["controls"] = {"mutants_killed": killed, "mutants_survived": survived}
    # By construction every guarded route that reaches a sink is "killed" when its guards are removed;
    # the control shows the checker really keys on guards (a checker that ignored them would not flag it).
    res["proved"] = solver == "unsat" and consistent and res["non_vacuous"] and not survived
    if verbose:
        print_report(res)
    return res


def check_guarded_quiet(model, guards, sinks) -> bool:
    """True if the model has a violation (used for mutation controls)."""
    idx, labels, edges, sink_nodes = _graph(model, sinks)
    for rt in model["routes"]:
        if rt["handler"] in idx and not (set(rt["guards"]) & set(guards)):
            if _bfs_path(edges, idx[rt["handler"]], sink_nodes):
                return True
    return False


def print_report(r: dict) -> None:
    print(f"routes: {r['routes_total']}  reaching a sink: {r['routes_reaching_sink']}  guards: {r['guards']}  sinks: {r['sinks']}")
    print(f"z3 Datalog: {r['solver']} ({'violation derivable' if r['solver']=='sat' else 'no violation derivable'});"
          f" BFS cross-check agrees: {r['bfs_agrees']}")
    print(f"non-vacuous (some route reaches a sink): {r['non_vacuous']}")
    c = r["controls"]
    print(f"positive control: dropping each guarded route's guards -> {c['mutants_killed']} violations created, "
          f"survived: {c['mutants_survived']}")
    for v in r["violations"]:
        print(f"VIOLATION {v['route']} at {v['at']} guards={v['guards']}\n    path: " + " -> ".join(v["path"]))
    if r["unmounted_routes"]:
        print("note: routes whose router is never included (still checked, over-approximation):", r["unmounted_routes"])
    for w in r["warnings"]:
        print("warning:", w)
    print("RESULT:", "PROVED (of model)" if r["proved"] else ("VIOLATIONS FOUND" if r["violations"] else "NOT PROVED (see above)"))


def matrix(model: dict) -> None:
    gs = sorted({g for r in model["routes"] for g in r["guards"]})
    print("route".ljust(50), "mounted", *gs)
    for r in sorted(model["routes"], key=lambda r: (r["path"] or "", r["method"])):
        print(f"{r['method']} {r['path']}".ljust(50), str(r["mounted"]).ljust(7), *["x" if g in r["guards"] else "." for g in gs])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract"); e.add_argument("root"); e.add_argument("--out", required=True)
    c = sub.add_parser("check"); c.add_argument("model"); c.add_argument("--guards", required=True); c.add_argument("--sinks", required=True)
    m = sub.add_parser("matrix"); m.add_argument("model")
    a = ap.parse_args(argv)
    if a.cmd == "extract":
        mod = extract(a.root)
        pathlib.Path(a.out).write_text(json.dumps(mod, indent=1), encoding="utf-8")
        print(f"{len(mod['functions'])} functions, {len(mod['routes'])} routes, {len(mod['routers'])} routers, "
              f"{len(mod['warnings'])} warnings -> {a.out}")
    elif a.cmd == "check":
        mod = json.loads(pathlib.Path(a.model).read_text(encoding="utf-8"))
        r = check_guarded(mod, guards=a.guards.split(","), sinks=a.sinks.split(","))
        sys.exit(0 if r["proved"] else 1)
    else:
        matrix(json.loads(pathlib.Path(a.model).read_text(encoding="utf-8")))


if __name__ == "__main__":
    main()
