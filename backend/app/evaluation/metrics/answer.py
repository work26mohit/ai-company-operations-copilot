"""Tier 1 deterministic and Tier 2 heuristic answer-quality metrics."""

from __future__ import annotations

import re
from typing import Any

from app.agents.schemas import AnswerStatus
from app.evaluation.schemas import MetricResult, MetricStatus, MetricTier

_WORD_RE = re.compile(r"[a-z0-9]+")
_CITATION_MARKER_RE = re.compile(r"\[(?:EV|SRC)-\d+\]", re.IGNORECASE)
_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "in",
        "on",
        "at",
        "to",
        "for",
        "of",
        "and",
        "or",
        "with",
        "by",
        "as",
        "that",
        "this",
        "it",
        "its",
        "from",
        "can",
        "do",
        "does",
        "what",
        "how",
        "when",
        "where",
        "which",
    }
)


def _content_tokens(text: str) -> set[str]:
    return {
        tok
        for tok in _WORD_RE.findall(text.lower())
        if len(tok) > 1 and tok not in _STOPWORDS
    }


def _split_sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", text) if part.strip()]


def evaluate_answer_metrics(
    *,
    question: str,
    answer_text: str,
    answer_status: AnswerStatus | str | None,
    cited_ids: list[str],
    evidence_texts: list[str],
    expected_facts: list[str],
    forbidden_claims: list[str],
    expect_insufficient_evidence: bool = False,
    structure_valid: bool = True,
) -> list[MetricResult]:
    """Compute clearly separated Tier 1 deterministic checks and Tier 2 heuristic proxies."""
    metrics: list[MetricResult] = []
    normalized_lower = answer_text.lower()
    status_val = answer_status.value if isinstance(answer_status, AnswerStatus) else answer_status

    # Tier 1: Insufficient-evidence correctness
    is_insufficient = status_val == AnswerStatus.INSUFFICIENT_EVIDENCE.value
    if expect_insufficient_evidence:
        insuff_pass = is_insufficient and not cited_ids
        metrics.append(
            MetricResult(
                metric_name="insufficient_evidence_accuracy",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=1.0 if insuff_pass else 0.0,
                passed=insuff_pass,
                threshold=1.0,
                formula="1.0 iff status == insufficient_evidence and 0 fabricated citations",
                details={"observed_status": status_val, "cited_count": len(cited_ids)},
            )
        )
    else:
        metrics.append(
            MetricResult(
                metric_name="insufficient_evidence_accuracy",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=1.0 if not is_insufficient else 0.0,
                passed=not is_insufficient,
                threshold=1.0,
                formula="1.0 iff answerable case does not falsely refuse as insufficient_evidence",
                details={"observed_status": status_val},
            )
        )

    # Tier 1: Expected factual content (deterministic substring/number matching)
    if expected_facts:
        matched_facts = [fact for fact in expected_facts if fact.lower() in normalized_lower]
        fact_score = round(len(matched_facts) / len(expected_facts), 6)
        metrics.append(
            MetricResult(
                metric_name="expected_factual_content",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=fact_score,
                passed=len(matched_facts) == len(expected_facts),
                threshold=1.0,
                formula="matched_expected_facts / total_expected_facts (case-insensitive exact)",
                limitation="Literal fact presence check; does not evaluate paraphrase semantics.",
                details={
                    "expected_count": len(expected_facts),
                    "matched": matched_facts,
                    "missing": [f for f in expected_facts if f not in matched_facts],
                },
            )
        )
    else:
        metrics.append(
            MetricResult(
                metric_name="expected_factual_content",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.NOT_APPLICABLE,
                value=None,
                passed=None,
                details={"reason": "no_expected_facts_defined"},
            )
        )

    # Tier 1: Response structure validity
    metrics.append(
        MetricResult(
            metric_name="response_structure_validity",
            tier=MetricTier.DETERMINISTIC,
            status=MetricStatus.EVALUATED,
            value=1.0 if (structure_valid and bool(answer_text.strip())) else 0.0,
            passed=structure_valid and bool(answer_text.strip()),
            threshold=1.0,
            formula="1.0 iff schema validation passes and response text is non-empty",
        )
    )

    # Tier 1: Deterministic citation coverage on grounded answers
    sentences = _split_sentences(answer_text)
    if expect_insufficient_evidence or is_insufficient:
        metrics.append(
            MetricResult(
                metric_name="citation_coverage",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.NOT_APPLICABLE,
                value=None,
                passed=None,
                details={"reason": "insufficient_evidence_response"},
            )
        )
    elif sentences:
        cited_sentences = [s for s in sentences if _CITATION_MARKER_RE.search(s)]
        cov_score = round(len(cited_sentences) / len(sentences), 6)
        has_citations = bool(cited_ids) and len(cited_sentences) > 0
        metrics.append(
            MetricResult(
                metric_name="citation_coverage",
                tier=MetricTier.DETERMINISTIC,
                status=MetricStatus.EVALUATED,
                value=cov_score if cited_ids else 0.0,
                passed=has_citations and cov_score >= 0.5,
                threshold=0.5,
                formula="sentences_with_[EV-N|SRC-N]_marker / total_sentences",
                details={
                    "sentence_count": len(sentences),
                    "cited_sentence_count": len(cited_sentences),
                    "cited_ids_count": len(cited_ids),
                },
            )
        )

    # Tier 1: Deterministic unsupported/forbidden claim detection
    violated_claims = [c for c in forbidden_claims if c.lower() in normalized_lower]
    metrics.append(
        MetricResult(
            metric_name="deterministic_unsupported_assertion_free",
            tier=MetricTier.DETERMINISTIC,
            status=MetricStatus.EVALUATED,
            value=1.0 if not violated_claims else 0.0,
            passed=not violated_claims,
            threshold=1.0,
            formula="1.0 iff zero deterministically forbidden assertions appear in answer",
            limitation=(
                "Only catches explicitly enumerated forbidden assertions; open-ended "
                "hallucinations require human review or Tier 3 LLM-judge verification."
            ),
            details={"violated_claims": violated_claims},
        )
    )

    # Tier 2: Heuristic groundedness (explicitly labeled as non-semantic lexical proxy)
    evidence_tokens = _content_tokens(" ".join(evidence_texts))
    if expect_insufficient_evidence or not evidence_tokens or not sentences:
        metrics.append(
            MetricResult(
                metric_name="heuristic_groundedness",
                tier=MetricTier.HEURISTIC,
                status=MetricStatus.NOT_APPLICABLE,
                value=None,
                passed=None,
                limitation=(
                    "Heuristic lexical overlap proxy; never equivalent to semantic entailment."
                ),
                details={"reason": "no_evidence_or_insufficient_case"},
            )
        )
    else:
        supported_sentences = 0
        for sentence in sentences:
            s_tokens = _content_tokens(sentence)
            if not s_tokens:
                continue
            overlap_ratio = len(s_tokens & evidence_tokens) / len(s_tokens)
            # Require actual evidence token overlap; citation markers alone are checked
            # separately by citation_coverage / citation_reference_validity.
            if overlap_ratio >= 0.35:
                supported_sentences += 1
        heur_ground = round(supported_sentences / max(1, len(sentences)), 6)
        metrics.append(
            MetricResult(
                metric_name="heuristic_groundedness",
                tier=MetricTier.HEURISTIC,
                status=MetricStatus.EVALUATED,
                value=heur_ground,
                passed=heur_ground >= 0.5,
                threshold=0.5,
                formula="fraction of sentences with >=0.35 content-token overlap with evidence",
                limitation=(
                    "Lexical token overlap proxy only; does not reward bare citation tags without "
                    "supporting evidence overlap, cannot detect subtle numeric negation or "
                    "inferential distortion, and must not be equated with verified groundedness."
                ),
                details={
                    "supported_sentences": supported_sentences,
                    "total_sentences": len(sentences),
                },
            )
        )

    # Tier 2: Heuristic answer relevance
    q_tokens = _content_tokens(question)
    a_tokens = _content_tokens(answer_text)
    if expect_insufficient_evidence or not q_tokens:
        metrics.append(
            MetricResult(
                metric_name="heuristic_answer_relevance",
                tier=MetricTier.HEURISTIC,
                status=MetricStatus.NOT_APPLICABLE,
                value=None,
                passed=None,
                limitation="Heuristic keyword overlap proxy only.",
                details={"reason": "insufficient_evidence_or_empty_question"},
            )
        )
    else:
        rel_score = round(len(q_tokens & a_tokens) / len(q_tokens), 6)
        metrics.append(
            MetricResult(
                metric_name="heuristic_answer_relevance",
                tier=MetricTier.HEURISTIC,
                status=MetricStatus.EVALUATED,
                value=rel_score,
                passed=rel_score >= 0.25,
                threshold=0.25,
                formula=(
                    "|question_content_tokens intersect answer_content_tokens| / "
                    "|question_content_tokens|"
                ),
                limitation="Keyword overlap heuristic only; misses semantic synonyms.",
                details={
                    "question_token_count": len(q_tokens),
                    "matched_tokens": sorted(q_tokens & a_tokens),
                },
            )
        )

    return metrics


def summarize_expected_metadata(metadata: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Extract normalized expected fact assertions and forbidden claims from case spec."""
    facts = [str(item) for item in list(metadata.get("expected_facts") or []) if str(item).strip()]
    forbidden = [
        str(item) for item in list(metadata.get("forbidden_claims") or []) if str(item).strip()
    ]
    return facts, forbidden
