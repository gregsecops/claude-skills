"""Self-test for model_extract.py on a SYNTHETIC project written to a temp dir (no real app code).

Run:  python -I -B selftest_model_extract.py        (needs z3-solver)
Expected last line: SELFTEST OK
"""
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import model_extract as M  # noqa: E402

FILES = {
    "pkg/__init__.py": "",
    "pkg/auth.py": "def require_operator():\n    pass\n\ndef current_user():\n    pass\n",
    "pkg/db.py": "def remove(i):\n    session.execute('x')\n",
    "pkg/routes.py": '''
from fastapi import APIRouter, Depends
from pkg.auth import require_operator
from pkg.db import remove

router = APIRouter(prefix="/api")
admin = APIRouter(prefix="/admin")
orphan = APIRouter(prefix="/orphan")

@router.get("/items")
def list_items():
    return load()

@router.post("/items/{i}/delete")
def delete_item(i, _=Depends(require_operator)):
    remove(i)

@router.post("/danger")
def danger():
    helper()

def helper():
    background.add_task(remove, 1)

@admin.post("/purge")
def purge():
    remove(1)

@router.get("/slow", dependencies=[Depends(require_operator)])
def slow():
    task.delay()

@orphan.get("/never")
def never():
    remove(2)
''',
    "pkg/app.py": '''
from fastapi import FastAPI, Depends
from pkg.routes import router as r1, admin as r2
from pkg.auth import require_operator

app = FastAPI()
app.include_router(r1)
app.include_router(r2, dependencies=[Depends(require_operator)])

@app.get("/health")
def health():
    return 1
''',
    "pkg/bad.py": "def broken(:\n",
}

failures = []


def expect(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


with tempfile.TemporaryDirectory() as d:
    root = pathlib.Path(d)
    for rel, text in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    model = M.extract(root)
    routes = {r["path"]: r for r in model["routes"]}

    print("1. extraction")
    expect(len(model["routes"]) == 7, f"7 routes found (got {len(model['routes'])})")
    expect(routes["/api/items/{i}/delete"]["guards"] == ["require_operator"], "signature Depends() captured")
    expect(routes["/admin/purge"]["guards"] == ["require_operator"], "include_router(dependencies=...) captured and resolved through the import alias")
    expect(routes["/api/slow"]["guards"] == ["require_operator"], "decorator dependencies=[...] captured")
    expect(routes["/api/danger"]["guards"] == [], "unguarded route has no guards")
    expect(routes["/orphan/never"]["mounted"] is False and routes["/api/items"]["mounted"] is True, "mounted/unmounted routers detected")
    expect(routes["/health"]["mounted"] is True, "routes defined directly on the app object count as mounted")
    expect(any("bad.py" in w for w in model["warnings"]), "unparseable file reported as a warning, not silently skipped")

    print("2. check: unguarded route reaching a sink (via a callback argument) is found")
    r = M.check_guarded(model, guards=["require_operator"], sinks=["execute"], verbose=False)
    got = sorted(v["route"] for v in r["violations"])
    print("     violations:", got)
    expect(r["solver"] == "sat" and r["bfs_agrees"], "z3 Datalog says sat and BFS agrees")
    expect(got == ["GET /orphan/never", "POST /api/danger"], "exactly the unguarded routes that reach `execute` are flagged "
           "(danger via helper->add_task(remove); never via remove; unmounted router still checked)")
    expect(not r["proved"], "not proved while violations exist")

    print("3. fix the violations -> proved, non-vacuous, controls run")
    fixed = json.loads(json.dumps(model))
    for rt in fixed["routes"]:
        if rt["path"] in ("/api/danger", "/orphan/never"):
            rt["guards"] = ["require_operator"]
    r = M.check_guarded(fixed, guards=["require_operator"], sinks=["execute"], verbose=False)
    print("     result:", {k: r[k] for k in ("solver", "bfs_agrees", "non_vacuous", "controls", "proved")})
    expect(r["solver"] == "unsat" and r["proved"], "z3 Datalog unsat and PROVED (of model)")
    expect(r["controls"]["mutants_killed"] >= 3 and not r["controls"]["mutants_survived"],
           "dropping any guard of a sink-reaching route is detected (positive control)")

    print("4. vacuity: a sink nobody reaches is NOT reported as proved")
    r = M.check_guarded(model, guards=["require_operator"], sinks=["no_such_sink"], verbose=False)
    expect(r["solver"] == "unsat" and not r["non_vacuous"] and not r["proved"], "non_vacuous False => proved False")

    print("5. matrix prints")
    M.matrix(model)

print("\nSELFTEST", "OK" if not failures else f"FAILED {failures}")
sys.exit(1 if failures else 0)
