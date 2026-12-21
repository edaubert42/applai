"""A by-hand application's generated letter, as the tests of Générer fake what the models return."""

from datetime import datetime

from letters import padded

from applai.agents import AgentResult, Usage
from applai.texts.draft.agent import DRAFTING_MODEL
from applai.texts.drafting_judge import JUDGE_MODEL

NOON = datetime(2026, 11, 20, 12, 0)
F1 = "Je suis data engineer depuis six ans."
F3 = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
OTHER = "J'ai bâti une prévision utilisée par 120 entrepôts chez Pivoine Analytics."
UNSUPPORTED = "Les faits ne disent pas où."
LETTER = (f"{F1} Pivoine Analytics m'intéresse.", F3, OTHER)
ASK_LETTER = {"kind": "cover_letter", "language": "fr"}
DRAFTED = Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600)
JUDGED = Usage(model=JUDGE_MODEL, duration_ms=1000, input_tokens=500, output_tokens=50)


def letter_result(*texts: str, fact: str = "F1") -> AgentResult:
    paragraphs = padded([[{"text": text, "facts": [fact]}] for text in texts])
    return AgentResult(
        output={"answers": {}, "formal": False, "cover_letter": paragraphs}, usage=DRAFTED
    )


def judge_result(*supported: bool) -> AgentResult:
    verdicts = [{"supported": s, "reason": None if s else UNSUPPORTED} for s in supported]
    return AgentResult(output={"verdicts": verdicts}, usage=JUDGED)
