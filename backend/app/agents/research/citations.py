"""Deterministic server-side citation validation for Research Agent reports."""

from __future__ import annotations

from dataclasses import dataclass

from app.agents.research.schemas import (
    NormalizedResearchSource,
    ResearchComparisonRow,
    ResearchFinding,
    ResearchReportOutput,
    ResearchReportSection,
    ResearchReportStatus,
)


@dataclass(frozen=True)
class ResearchCitationValidationResult:
    """Validation outcome establishing source provenance against collected search results."""

    is_valid: bool
    valid_source_ids: list[str]
    invalid_source_ids: list[str]
    uncited_findings_count: int
    reason: str | None = None


def _clean_id_list(
    ids: list[str], valid_map: dict[str, NormalizedResearchSource]
) -> tuple[list[str], list[str]]:
    valid: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for raw in ids:
        norm = raw.strip().upper()
        if not norm:
            continue
        if norm not in valid_map:
            invalid.append(raw)
            continue
        if norm not in seen:
            seen.add(norm)
            valid.append(norm)
    return valid, invalid


def validate_and_resolve_research_citations(
    *,
    report: ResearchReportOutput,
    sources: list[NormalizedResearchSource],
    supplied_source_ids: set[str] | None = None,
) -> ResearchCitationValidationResult:
    """Validate cited SRC-N IDs exist, originated from search, and were supplied to the model."""
    allowed_set = (
        {sid.strip().upper() for sid in supplied_source_ids if sid.strip()}
        if supplied_source_ids is not None
        else None
    )
    valid_map = {
        src.source_id.upper(): src
        for src in sources
        if src.url
        and src.content_excerpt.strip()
        and (allowed_set is None or src.source_id.upper() in allowed_set)
    }

    all_invalid: list[str] = []
    used_valid: set[str] = set()

    top_valid, top_invalid = _clean_id_list(report.citations, valid_map)
    all_invalid.extend(top_invalid)
    used_valid.update(top_valid)

    uncited_findings = 0
    for finding in report.key_findings:
        f_valid, f_invalid = _clean_id_list(finding.source_ids, valid_map)
        all_invalid.extend(f_invalid)
        used_valid.update(f_valid)
        if not f_valid:
            uncited_findings += 1

    for section in report.sections:
        s_valid, s_invalid = _clean_id_list(section.source_ids, valid_map)
        all_invalid.extend(s_invalid)
        used_valid.update(s_valid)

    for row in report.comparison:
        r_valid, r_invalid = _clean_id_list(row.source_ids, valid_map)
        all_invalid.extend(r_invalid)
        used_valid.update(r_valid)

    ordered_valid = [s.source_id for s in sources if s.source_id.upper() in used_valid]

    if report.status != ResearchReportStatus.INSUFFICIENT_EVIDENCE and not ordered_valid:
        return ResearchCitationValidationResult(
            is_valid=False,
            valid_source_ids=[],
            invalid_source_ids=all_invalid,
            uncited_findings_count=uncited_findings,
            reason="Research report contains no valid source citations from retrieved results.",
        )

    if all_invalid:
        return ResearchCitationValidationResult(
            is_valid=False,
            valid_source_ids=ordered_valid,
            invalid_source_ids=all_invalid,
            uncited_findings_count=uncited_findings,
            reason=f"Unknown or unverified citation identifiers: {', '.join(all_invalid[:5])}",
        )

    if uncited_findings > 0:
        return ResearchCitationValidationResult(
            is_valid=False,
            valid_source_ids=ordered_valid,
            invalid_source_ids=[],
            uncited_findings_count=uncited_findings,
            reason="One or more key findings lack valid SRC-N source references.",
        )

    return ResearchCitationValidationResult(
        is_valid=True,
        valid_source_ids=ordered_valid,
        invalid_source_ids=[],
        uncited_findings_count=0,
        reason=None,
    )


def apply_deterministic_citation_cleanup(
    *,
    report: ResearchReportOutput,
    sources: list[NormalizedResearchSource],
    supplied_source_ids: set[str] | None = None,
) -> ResearchReportOutput:
    """Strip unverified findings/claims and downgrade status cleanly if citations fail."""
    allowed_set = (
        {sid.strip().upper() for sid in supplied_source_ids if sid.strip()}
        if supplied_source_ids is not None
        else None
    )
    valid_map = {
        src.source_id.upper(): src
        for src in sources
        if src.url
        and src.content_excerpt.strip()
        and (allowed_set is None or src.source_id.upper() in allowed_set)
    }

    cleaned_findings: list[ResearchFinding] = []
    for finding in report.key_findings:
        f_valid, _ = _clean_id_list(finding.source_ids, valid_map)
        if f_valid:
            cleaned_findings.append(
                ResearchFinding(statement=finding.statement, source_ids=f_valid)
            )

    cleaned_sections: list[ResearchReportSection] = []
    for section in report.sections:
        s_valid, _ = _clean_id_list(section.source_ids, valid_map)
        if s_valid:
            cleaned_sections.append(
                ResearchReportSection(
                    heading=section.heading,
                    content=section.content,
                    source_ids=s_valid,
                )
            )

    cleaned_rows: list[ResearchComparisonRow] = []
    for row in report.comparison:
        r_valid, _ = _clean_id_list(row.source_ids, valid_map)
        if r_valid:
            cleaned_rows.append(
                ResearchComparisonRow(
                    criterion=row.criterion,
                    details=row.details,
                    source_ids=r_valid,
                )
            )

    top_valid, _ = _clean_id_list(report.citations, valid_map)
    used_ids: list[str] = list(
        dict.fromkeys(
            top_valid
            + [sid for f in cleaned_findings for sid in f.source_ids]
            + [sid for s in cleaned_sections for sid in s.source_ids]
            + [sid for r in cleaned_rows for sid in r.source_ids]
        )
    )

    has_grounded_claims = bool(used_ids and (cleaned_findings or cleaned_sections))
    if not has_grounded_claims:
        final_status = ResearchReportStatus.INSUFFICIENT_EVIDENCE
        safe_exec_summary = (
            "Insufficient verified evidence: claims referencing excluded or unverified sources "
            "were removed during server-side citation validation."
        )
        safe_conclusion = (
            "No grounded conclusions can be reported because remaining claims lacked verified "
            "source citations supplied to the model."
        )
    elif (
        len(cleaned_findings) < len(report.key_findings)
        or len(cleaned_sections) < len(report.sections)
        or report.unanswered_questions
        or report.status == ResearchReportStatus.PARTIAL
    ):
        final_status = ResearchReportStatus.PARTIAL
        safe_exec_summary = report.executive_summary
        safe_conclusion = report.conclusion
    else:
        final_status = report.status
        safe_exec_summary = report.executive_summary
        safe_conclusion = report.conclusion

    limitations = list(report.limitations)
    if (
        len(cleaned_findings) < len(report.key_findings)
        or len(cleaned_sections) < len(report.sections)
        or len(cleaned_rows) < len(report.comparison)
    ):
        note = "Unverified or uncited claims were removed during server-side citation validation."
        if note not in limitations:
            limitations.append(note)

    return ResearchReportOutput(
        title=report.title,
        objective=report.objective,
        executive_summary=safe_exec_summary,
        key_findings=cleaned_findings,
        sections=cleaned_sections,
        comparison=cleaned_rows,
        conclusion=safe_conclusion,
        recommendations=(
            report.recommendations if (has_grounded_claims and cleaned_findings) else []
        ),
        limitations=limitations,
        unanswered_questions=report.unanswered_questions,
        citations=used_ids if has_grounded_claims else [],
        status=final_status,
    )
