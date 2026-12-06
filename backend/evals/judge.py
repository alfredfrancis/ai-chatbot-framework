"""LLM judge: grades a case's output against the suite's rubric. Goes through acf.llm like every model call."""

from __future__ import annotations

import json
import re

from langchain_core.messages import HumanMessage, SystemMessage

from acf.llm import LLMConfig, make_model, text_of

PROMPT = """You grade one answer of an AI assistant against a rubric. Be strict: pass only if the rubric is met.

<rubric>
{rubric}
</rubric>

<case>
{case}
</case>

<answer kind="{kind}">
{output}
</answer>

Reply with JSON only: {{"pass": true or false, "reason": "one sentence"}}"""


async def grade(cfg: LLMConfig, rubric: str, case: dict, kind: str, output: str | None) -> tuple[bool, str]:
    model = make_model(cfg)
    shown = {k: case[k] for k in ("id", "messages", "files", "note") if k in case}
    ai = await model.ainvoke(
        [
            SystemMessage("You are a careful evaluator."),
            HumanMessage(
                PROMPT.format(
                    rubric=rubric.strip(),
                    case=json.dumps(shown, ensure_ascii=False, indent=1),
                    kind=kind,
                    output=output if output is not None else "(nothing)",
                )
            ),
        ]
    )
    text = text_of(ai)
    m = re.search(r"\{.*\}", text, re.S)
    try:
        verdict = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        verdict = {}
    if not isinstance(verdict.get("pass"), bool):
        return False, f"judge gave no verdict: {text[:200]}"
    return verdict["pass"], str(verdict.get("reason", ""))
