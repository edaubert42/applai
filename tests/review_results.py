"""The model's answer to a review of the files sent outside applAI."""

from applai.agents import AgentResult, Usage
from applai.form.review.agent import REVIEW_MODEL


def review_ok(*problems: dict[str, str]) -> AgentResult:
    usage = Usage(model=REVIEW_MODEL, duration_ms=90, input_tokens=300, output_tokens=40)
    return AgentResult(output={"problems": list(problems)}, usage=usage)
