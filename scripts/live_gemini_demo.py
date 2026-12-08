"""Run the presentation scenarios against the REAL Gemini model.

Requires GOOGLE_API_KEY in .env. Uses a separate throw-away database
(data/live_demo.db) so your own tasks are not changed, and writes the actual
outputs to docs/live_demo_latest.md.

Run:  python -m scripts.live_gemini_demo
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from backend import config, database, repository
from backend.agent.llm import LLMNotConfiguredError, create_fallback_llms, create_gemini_llm
from backend.agent.service import StudyAgent, create_checkpointer

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = [
    ("What should I work on today?", None),
    ("Which assignment is most urgent, and why?", None),
    ("Create a study plan for this week.", True),               # True = approve when asked
    ("I couldn't finish my Machine Learning assignment today. I need another three hours.", True),
    ("My presentation deadline has moved to next Monday.", True),
    ("I have a new assignment on cloud security due next Friday.", None),
    ("How much of my workload have I completed?", None),
]


def main():
    try:
        llm = create_gemini_llm()
    except LLMNotConfiguredError as exc:
        print(exc)
        sys.exit(1)

    db = ROOT / "data" / "live_demo.db"
    ckpt = ROOT / "data" / "live_demo_checkpoints.db"
    for p in (db, ckpt):
        p.unlink(missing_ok=True)
    database.set_db_path(db)
    database.init_db(seed=True)
    agent = StudyAgent(llm, create_checkpointer(ckpt), fallback_llms=create_fallback_llms())
    thread = "live-demo"

    lines = [f"# Live Gemini run (main model {config.GEMINI_MODEL}; fallbacks "
             f"{', '.join(config.GEMINI_FALLBACK_MODELS) or 'none'})", "",
             f"Run at {datetime.now():%Y-%m-%d %H:%M}. Fresh demo database. Thread `{thread}`.", ""]
    for message, approve in SCENARIOS:
        print(f"\n>>> {message}")
        start = time.perf_counter()
        try:
            res = agent.run(message, thread)
            note = ""
            if res.status == "awaiting_approval":
                if approve:
                    note = (f"_Graph paused at human_approval for schedule #{res.proposed_schedule.id}; "
                            "the script resumed it with approved=True._")
                    approval = agent.resume(thread, approved=True)
                    res.trace += approval.trace
                else:
                    note = (f"_Graph paused at human_approval for schedule #{res.proposed_schedule.id}; "
                            "left undecided (this scenario did not ask for a plan)._")
            elapsed = time.perf_counter() - start
        except Exception as exc:  # record real failures honestly
            lines += [f"## {message}", "", f"**ERROR**: {type(exc).__name__}: {str(exc)[:400]}", ""]
            print("ERROR", exc)
            continue
        lines += [f"## {message}", "", f"- Wall time: {elapsed:.1f}s (includes approval resume if any)",
                  f"- Intent (understand node): {res.intent}", "- Tool calls proposed by Gemini and executed:"]
        lines += [f"  - `{c['tool']}({json.dumps(c['args'])})` → {c.get('status')}" for c in res.tool_calls] or ["  - none"]
        lines += ["- Graph path: " + " → ".join(s.node for s in res.trace),
                  "- Models answering plan steps: " + (", ".join(sorted({step.detail.split("[")[1].split("]")[0]
                      for step in res.trace if step.detail.startswith("LLM [")})) or "n/a")]
        failed_reviews = [s.detail for s in res.trace if s.node == "review" and "FAILED" in s.detail]
        if failed_reviews:
            lines += ["- Review failures (replanning happened):"] + [f"  - {d}" for d in failed_reviews]
        if note:
            lines += [note]
        lines += ["", "**Reply:**", "", res.reply, "", "**Database state after this turn (pending tasks):**", ""]
        lines += [f"- #{t.id} {t.title}: deadline {t.deadline:%a %Y-%m-%d %H:%M}, remaining {t.remaining_hours:g}h"
                  for t in repository.list_tasks("pending")]
        lines.append("")
        if res.proposed_schedule:
            s = res.proposed_schedule
            lines.append(f"Schedule #{s.id}: status {repository.get_schedule(s.id).status}, "
                         f"{len(s.entries)} sessions, valid={s.validation_passed}, "
                         f"at risk={[a.title for a in s.at_risk]}")
            lines.append("")
        print(res.reply[:500])
        time.sleep(4)  # stay under free-tier requests-per-minute limits

    out = ROOT / "docs" / "live_demo_latest.md"
    out.write_text("\n".join(lines))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
