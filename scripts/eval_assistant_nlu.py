"""Live/replay eval for assistant v6 extraction + deterministic resolution.

Live (real model, server-side key):  python scripts/eval_assistant_nlu.py --live [--out results.json]
Replay (no network, from fixtures):  python scripts/eval_assistant_nlu.py --replay tests/fixtures/assistant_v6_model.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.services import assistant_nlu as nlu  # noqa: E402
from app.services.task_batch import people_index  # noqa: E402
from app.services.voice_commands import norm  # noqa: E402
import assistant_eval_cases as C  # noqa: E402

TODAY = date.fromisoformat(C.TODAY)
ROSTER = people_index([{"id": f"u{i}", "name": n, "department": d, "active": True} for i, (n, d) in enumerate(C.ROSTER)])
ACTOR = SimpleNamespace(id="u0", full_name=C.ACTOR, role="super_admin")
BAD_TITLE = re.compile(r"(?:ایجاد\s*کن|بساز|(?<!\S)بزن(?!\S)|(?<!\S)تسک(?!\S)|(?<!\S)وظیفه(?!\S)|(?<!\S)بگو(?!\S)|(?:کنه|بده|بگیره|بره|بفرسته|بنویسه|کنن|بدن|دارن)$)")


def check(case: dict, parsed: dict) -> list[str]:
    errs = []
    if not parsed or (not parsed.get("intents") and case.get("mode") != "report"):
        return ["no model output"]
    parsed = dict(parsed, intents=parsed.get("intents") or [])
    intents = json.loads(json.dumps(parsed["intents"]))
    for it in intents:
        nlu._normalize_intent(it, TODAY, case["text"])
    if case.get("mode") == "report":
        intents = nlu.report_route(intents, case["text"], ROSTER, TODAY)
    types = [i.get("type") for i in intents]
    if case["kind"] == "task":
        for want in case["intents"]:
            if want not in types:
                errs.append(f"missing intent {want} (got {types})")
        tasks = [t for i in intents if i.get("type") == "create_tasks" for t in (i.get("tasks") or [])]
        rows, _w = nlu.resolve_tasks(ACTOR, tasks, ROSTER, TODAY)
        exp = case["tasks"]
        if len(rows) != len(exp):
            errs.append(f"expected {len(exp)} tasks, got {len(rows)}: " + "; ".join(f"{r['assignee_name'] or r['spoken_name']}→{r['title']}" for r in rows))
            return errs
        amb = sum(1 for r in rows if r["status"] == "ambiguous")
        mis = sum(1 for r in rows if r["status"] == "missing")
        if amb != case["ambiguous"]:
            errs.append(f"ambiguous {amb} != {case['ambiguous']}")
        if mis != case["missing"]:
            errs.append(f"missing {mis} != {case['missing']}")
        pool = list(rows)
        for who, kws, due, tm, pri in exp:
            match = None
            for r in pool:
                if who is not None and r["assignee_name"] != who:
                    continue
                if all(norm(k) in norm(r["title"] + " " + (r.get("customer_name") or "")) for k in kws):
                    match = r
                    break
            if not match:
                errs.append(f"no row for {who} with {kws}; rows: " + "; ".join(f"{r['assignee_name'] or r['spoken_name']}→{r['title']}" for r in pool))
                continue
            pool.remove(match)
            t = match["title"]
            if not t or BAD_TITLE.search(norm(t)) or (who and norm(who.split()[0]) in norm(t).split()):
                errs.append(f"bad title «{t}»")
            if due is not None and match["due_iso"] != due:
                errs.append(f"{who} due {match['due_iso'] or '-'} != {due}")
            if tm is not None and match.get("due_time") != tm:
                errs.append(f"{who} time {match.get('due_time') or '-'} != {tm}")
            if pri is not None and match["priority"] != pri:
                errs.append(f"{who} priority {match['priority']} != {pri}")
        return errs
    want = case["intent"] if isinstance(case["intent"], tuple) else (case["intent"],)
    hit = next((i for i in intents if i.get("type") in want), None)
    if not hit:
        return [f"intent {types} not in {want}"]
    if case["people"] is not None:
        people, warns, label = nlu._scope(hit, ROSTER, ACTOR)
        if case["people"] == "ALL":
            if len(people) != len(ROSTER) or hit.get("department"):
                errs.append(f"expected everyone, got {label} {warns}")
        elif isinstance(case["people"], str) and case["people"].startswith("DEPT:"):
            if hit.get("department") != case["people"][5:]:
                errs.append(f"dept {hit.get('department')!r} != {case['people'][5:]}")
        else:
            got = sorted(p["name"] for p in people)
            warns = [w for w in warns if "در نظر گرفتم" not in w]
            if got != sorted(case["people"]) or warns:
                errs.append(f"people {got} {warns} != {case['people']}")
    if case["period"] is not None:
        s, e = nlu.resolve_period(hit.get("period") or "", TODAY, (TODAY, TODAY)) if hit.get("type") != "orders_count" else nlu.resolve_period(hit.get("period") or "", TODAY, (date(2026, 9, 23), TODAY))
        if hit.get("type") == "hours_worked" and not hit.get("period"):
            s, e = date(2026, 10, 10), TODAY
        if hit.get("type") == "team_ranking" and not hit.get("period"):
            s, e = date(2026, 10, 8), TODAY
        if (s.isoformat(), e.isoformat()) != tuple(case["period"]):
            errs.append(f"period «{hit.get('period')}» → {s}..{e} != {case['period']}")
    if case["customer"] and norm(case["customer"]) not in norm(hit.get("customer") or ""):
        errs.append(f"customer {hit.get('customer')!r}")
    if case["brand"] and hit.get("brand") != case["brand"]:
        errs.append(f"brand {hit.get('brand')!r} != {case['brand']}")
    if case["status"] and hit.get("status_filter") != case["status"]:
        errs.append(f"status {hit.get('status_filter')!r}")
    for fld in ("metric", "order", "breakdown"):
        want_v = case.get(fld)
        if want_v is not None:
            ok = (hit.get(fld) or "") in (want_v if isinstance(want_v, tuple) else (want_v,))
            if fld == "metric" and not ok and want_v == "activity" and not hit.get(fld):
                ok = True
            if not ok:
                errs.append(f"{fld} {hit.get(fld)!r} != {want_v}")
    return errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--replay")
    ap.add_argument("--out", default="/tmp/assistant_v6_eval.json")
    ap.add_argument("--only", default="")
    ap.add_argument("--rerun-failed", default="", help="previous results json: re-ask the model only for its failed cases")
    args = ap.parse_args()
    cases = [c for c in C.CASES if not args.only or args.only in c["text"]]
    ctx = nlu.model_context(ROSTER, ACTOR, TODAY)
    outputs = {}
    if args.replay:
        outputs = json.load(open(args.replay, encoding="utf-8"))
    live_cases = cases
    if args.rerun_failed:
        prev = json.load(open(args.rerun_failed, encoding="utf-8"))
        outputs = dict(prev.get("outputs") or {})
        bad = {c["text"] for c in prev["cases"] if not c["ok"]}
        live_cases = [c for c in cases if c["text"] in bad or c["text"] not in outputs]
        args.live = True
    if args.live:
        def run(c):
            try:
                return c["text"], nlu._call_model(c["text"], ctx)
            except Exception as exc:  # noqa: BLE001
                return c["text"], {"_error": str(exc)[:200]}
        with ThreadPoolExecutor(6) as pool:
            for text, out in pool.map(run, live_cases):
                outputs[text] = out
    tin = tout = 0
    fails = 0
    report = []
    live_texts = {c["text"] for c in live_cases} if args.live else set()
    for c in cases:
        out = outputs.get(c["text"]) or {}
        u = (out.get("_usage") or {}) if c["text"] in live_texts else {}
        tin += u.get("prompt_tokens", 0)
        tout += u.get("completion_tokens", 0)
        errs = check(c, out)
        report.append({"text": c["text"], "ok": not errs, "errors": errs, "model": {k: v for k, v in out.items() if k != "_usage"}})
        if errs:
            fails += 1
            print("FAIL", c["text"], "|", " / ".join(errs))
    cost = tin / 1e6 * 0.40 + tout / 1e6 * 1.60
    print(f"\n{len(cases) - fails}/{len(cases)} passed · tokens in {tin} out {tout} · ≈ ${cost:.4f}")
    json.dump({"summary": {"passed": len(cases) - fails, "total": len(cases), "usd": round(cost, 4)}, "cases": report,
               "outputs": outputs}, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
