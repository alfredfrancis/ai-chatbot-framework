"""Eval runner: `make evals` (offline, fake model) or `make evals-real` (the model in ACF_LLM_*, with the judge).

  python -m evals [--suite NAME] [--real] [--judge] [--list]

Each suite in evals/<suite>/ has suite.json (description, threshold, output, env), cases.jsonl and rubric.md.
A case passes when every check passes and, with --judge, the judge passes it. Cases marked requiresModel are
skipped with the fake model. Exits 1 when a suite's pass rate is under its threshold or a case is malformed.
Results go to evals/results/ (git-ignored: they hold model output).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent


def load_suites(only: str | None = None) -> list[dict]:
    suites = []
    for d in sorted(p for p in HERE.iterdir() if (p / "suite.json").is_file()):
        if only and d.name != only:
            continue
        suite = json.loads((d / "suite.json").read_text())
        suite["name"] = d.name
        suite["rubric"] = (d / "rubric.md").read_text() if (d / "rubric.md").is_file() else ""
        suite["cases"] = [json.loads(line) for line in (d / "cases.jsonl").read_text().splitlines() if line.strip()]
        suites.append(suite)
    if only and not suites:
        raise SystemExit(f"no suite named {only!r} in {HERE}")
    return suites


def validate(suite: dict) -> list[str]:
    """Problems with a suite's cases; a malformed suite fails instead of passing silently."""
    from evals import checks

    problems, seen = [], set()
    if not 0 < suite.get("threshold", 0) <= 1:
        problems.append(f"{suite['name']}: threshold must be in (0, 1]")
    for case in suite["cases"]:
        cid = case.get("id")
        if not cid or cid in seen:
            problems.append(f"{suite['name']}: case id {cid!r} missing or repeated")
        seen.add(cid)
        if not case.get("messages") and not case.get("home"):
            problems.append(f"{suite['name']}/{cid}: no messages")
        if not case.get("checks") and not case.get("judge"):
            problems.append(f"{suite['name']}/{cid}: neither checks nor judge")
        for check in case.get("checks", []):
            try:
                checks.validate(check)
            except checks.CheckError as e:
                problems.append(f"{suite['name']}/{cid}: {e}")
    return problems


async def run_suite(suite: dict, real: bool, judge: bool) -> dict:
    from evals import checks, harness
    from evals import judge as judging

    harness.apply_env(suite.get("env", {}))
    results = []
    for case in suite["cases"]:
        res: dict = {"id": case["id"]}
        if case.get("requiresModel") and not real:
            res.update(status="skip", reason="requiresModel: needs a real model (make evals-real)")
            results.append(res)
            continue
        if case.get("offlineOnly") and real:
            res.update(status="skip", reason="offlineOnly: drives the fake model's scripted rules")
            results.append(res)
            continue
        started = time.monotonic()
        try:
            out = await harness.run_case(case)
        except Exception as e:  # noqa: BLE001 - a crash is a failed case, reported with its error
            res.update(status="fail", reason=f"harness error: {type(e).__name__}: {e}")
            results.append(res)
            continue
        failed = []
        for check in case.get("checks", []):
            on = check.get("on", suite.get("output", "reply"))
            value = out.get_output(on)
            if not checks.run(check, value):
                failed.append({"check": check, "on": on, "got": (value or "")[:400] if value is not None else None})
        res.update(seconds=round(time.monotonic() - started, 1), failed=failed)
        res["outputs"] = {k: (v or "")[:1000] for k, v in out.items()}
        if case.get("judge") and judge and real:
            from acf.db import User, session_scope
            from acf.llm import LLMConfig

            with session_scope() as db:
                user = db.get(User, out.user_id)
                cfg = LLMConfig.for_user(user)
            kind = case.get("judgeOn", suite.get("output", "reply"))
            try:
                ok, reason = await judging.grade(cfg, suite["rubric"], case, kind, out.get_output(kind))
            except Exception as e:  # noqa: BLE001 - a judge that can't answer fails the case, visibly
                ok, reason = False, f"judge error: {type(e).__name__}: {str(e)[:200]}"
            res["judge"] = {"pass": ok, "reason": reason}
            if not ok:
                failed.append({"judge": reason})
        res["status"] = "fail" if failed else "pass"
        results.append(res)
        print(f"  {res['status']:4} {case['id']}" + (f"  ← {failed}" if failed else ""), flush=True)
    ran = [r for r in results if r["status"] != "skip"]
    passed = sum(r["status"] == "pass" for r in ran)
    rate = passed / len(ran) if ran else 1.0
    return {
        "suite": suite["name"],
        "threshold": suite["threshold"],
        "passed": passed,
        "ran": len(ran),
        "skipped": len(results) - len(ran),
        "rate": round(rate, 3),
        "ok": rate >= suite["threshold"],
        "cases": results,
    }


async def preflight() -> str | None:
    """One tiny call, so a bad key or model is one clear message, not every case failing."""
    from langchain_core.messages import HumanMessage

    from acf import config
    from acf.llm import LLMConfig, _safety_identifier, friendly_error, make_model

    s = config.settings
    cfg = LLMConfig(s.llm_provider, s.llm_model, s.llm_api_key, s.llm_base_url)
    if s.llm_provider == "kado":  # Kado refuses calls without one, as LLMConfig.for_user sets for the app's calls
        cfg.safety_identifier = _safety_identifier(SimpleNamespace(id=0))
    try:
        await make_model(cfg).ainvoke([HumanMessage("Reply with OK.")])
    except Exception as e:  # noqa: BLE001
        return friendly_error(e)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals")
    ap.add_argument("--suite")
    ap.add_argument("--real", action="store_true", help="use the model in ACF_LLM_* instead of the fake")
    ap.add_argument("--judge", action="store_true", help="also grade judge cases with the LLM judge (with --real)")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    suites = load_suites(args.suite)
    problems = [p for s in suites for p in validate(s)]
    if args.list or problems:
        for s in suites:
            print(f"{s['name']}: {len(s['cases'])} cases, threshold {s['threshold']} — {s.get('description', '')}")
        for p in problems:
            print(f"MALFORMED {p}")
        return 1 if problems else 0

    from evals import harness

    harness.setup(args.real)
    model = "fake model" if not args.real else "real model"
    from acf import config

    if args.real:
        model = f"{config.settings.llm_provider}:{config.settings.llm_model}"
    print(f"evals with the {model}{' + judge' if args.judge and args.real else ''}")

    async def run_all() -> list[dict] | None:  # one event loop: the app's clients and the bus outlive a suite
        if args.real and (problem := await preflight()):
            print(f"The model in ACF_LLM_* can't be reached, so nothing was measured: {problem}")
            return None
        reports = []
        for suite in suites:
            print(f"{suite['name']} ({len(suite['cases'])} cases)")
            reports.append(await run_suite(suite, args.real, args.judge))
        return reports

    reports = asyncio.run(run_all())
    if reports is None:
        return 2
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    path = out / f"{time.strftime('%Y%m%d-%H%M%S')}-{'real' if args.real else 'fake'}.json"
    path.write_text(json.dumps({"model": model, "suites": reports}, indent=1, ensure_ascii=False))
    print("\nsuite        pass/ran  skipped  rate   threshold")
    for r in reports:
        flag = "ok" if r["ok"] else "BELOW THRESHOLD"
        counts = f"{r['passed']:>3}/{r['ran']:<4}  {r['skipped']:>5}"
        print(f"{r['suite']:<12} {counts}    {r['rate']:<5}  {r['threshold']}  {flag}")
    print(f"results: {path.relative_to(HERE.parent)}")
    return 0 if all(r["ok"] for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
