"""Pure testable helpers for research query safety, URL normalization, and formatting."""

from __future__ import annotations

import ipaddress
import logging
import re
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import ValidationError

from app.agents.research.schemas import (
    NormalizedResearchSource,
    ResearchReportOutput,
)
from app.integrations.search.schemas import SearchProviderResponse
from app.security.outbound_guardrails import inspect_outbound_search_query
from app.security.prompt_injection import sanitize_untrusted_content
from app.security.schemas import GuardrailAction

logger = logging.getLogger(__name__)

_RESEARCH_TAG_BREAKOUT_RE = re.compile(
    r"</?(?:untrusted_external_evidence|source|user_question|prior_report|evidence|untrusted_evidence)\b[^>]*>",
    re.IGNORECASE,
)

# Conservative detectors to block obvious credentials/PII/internal references before Tavily calls.
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_API_SECRET_RE = re.compile(
    r"(?:AIza[0-9A-Za-z\-_]{16,}|tvly-[0-9A-Za-z\-_]{12,}|gsk_[0-9A-Za-z\-_]{12,}|sk-[0-9A-Za-z\-_]{16,}|Bearer\s+[A-Za-z0-9\-_.]{12,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})",
    re.IGNORECASE,
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_INTERNAL_REF_RE = re.compile(r"\b(?:CUST|ORD|INV|PAY|TKT|REF)-\d{3,}\b", re.IGNORECASE)

_TRACKING_PARAM_PREFIXES = ("utm_", "mc_", "fbclid", "gclid", "msclkid", "igshid", "ref_src")
_OFFICIAL_DOC_DOMAINS = (
    "docs.",
    "python.org",
    "langchain-ai.github.io",
    "docs.langchain.com",
    "fastapi.tiangolo.com",
    "postgresql.org",
    "docs.aws.amazon.com",
    "aws.amazon.com",
    "cloud.google.com",
    "ai.google.dev",
    "tavily.com",
    "docs.crewai.com",
    "github.com",
)


def sanitize_research_delimiters(text: str) -> str:
    """Neutralize prompt-boundary tags inside external search titles, excerpts, or questions."""
    sanitized = _RESEARCH_TAG_BREAKOUT_RE.sub("[filtered-tag]", text)
    return sanitize_untrusted_content(sanitized)


def normalize_search_query(query: str) -> str:
    """Normalize search query text cleanly for deduplication and outbound bounds."""
    cleaned = " ".join(query.split()).strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        cleaned = cleaned[1:-1].strip()
    return cleaned[:260]


def detect_sensitive_query(query: str) -> str | None:
    """Detect secrets, PII, internal business IDs, or encoded leaks via outbound policy."""
    decision = inspect_outbound_search_query(query)
    if decision.action == GuardrailAction.BLOCKED:
        cats = set(decision.detected_categories)
        if "auth_secret" in cats:
            return "credential_or_token"
        if "business_identifier" in cats:
            return "internal_business_reference"
        if "pii" in cats:
            return "email_address"
        return (
            decision.detected_categories[0]
            if decision.detected_categories
            else decision.reason_code
        )
    return None


def _is_private_or_local_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return "." not in host


def validate_and_canonicalize_url(raw_url: str) -> tuple[str, str, str] | None:
    """Validate http/https public URLs and return (clean_url, canonical_url, domain)."""
    candidate = raw_url.strip()
    if not candidate or len(candidate) > 2048:
        return None
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parsed.username or parsed.password:
        return None
    if not parsed.hostname or _is_private_or_local_host(parsed.hostname):
        return None

    domain = parsed.hostname.lower()
    netloc = domain
    if parsed.port is not None and not (
        (scheme == "http" and parsed.port == 80) or (scheme == "https" and parsed.port == 443)
    ):
        netloc = f"{domain}:{parsed.port}"

    clean_url = urlunparse((scheme, netloc, parsed.path or "/", parsed.params, parsed.query, ""))

    filtered_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not any(k.lower().startswith(pref) for pref in _TRACKING_PARAM_PREFIXES)
    ]
    filtered_params.sort()
    canon_path = (parsed.path or "/").rstrip("/") or "/"
    canon_query = urlencode(filtered_params, doseq=True)
    canonical_url = urlunparse((scheme, netloc, canon_path, "", canon_query, ""))
    return clean_url, canonical_url, domain


def classify_source_type(
    domain: str,
) -> Literal["official_docs", "academic", "government", "news_or_blog", "web"]:
    """Heuristically classify domain type for transparent source metadata (non-authoritative)."""
    d = domain.lower()
    if d.endswith(".gov") or ".gov." in d:
        return "government"
    if d.endswith(".edu") or d in {"arxiv.org", "acm.org", "dl.acm.org", "ieeexplore.ieee.org"}:
        return "academic"
    if any(marker in d for marker in _OFFICIAL_DOC_DOMAINS):
        return "official_docs"
    if any(
        blog in d for blog in ("medium.com", "substack.com", "dev.to", "towardsdatascience.com")
    ):
        return "news_or_blog"
    return "web"


def _clip_text(text: str, max_chars: int) -> str:
    cleaned = " ".join(text.split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return f"{cleaned[: max(1, max_chars - 3)].rstrip()}..."


def normalize_and_deduplicate_sources(
    *,
    responses: list[SearchProviderResponse],
    existing_sources: list[dict[str, Any]] | None = None,
    max_sources: int = 12,
    max_excerpt_chars: int = 2000,
) -> tuple[list[NormalizedResearchSource], int]:
    """Validate, canonicalize, deduplicate by canonical URL, and assign stable SRC-N IDs."""
    normalized: list[NormalizedResearchSource] = []
    seen_canonical: set[str] = set()
    duplicate_count = 0

    for item in existing_sources or []:
        try:
            src = NormalizedResearchSource.model_validate(item)
        except ValidationError as exc:
            logger.warning("Skipping invalid existing research source: %s", exc)
            continue
        if src.canonical_url in seen_canonical:
            duplicate_count += 1
            continue
        seen_canonical.add(src.canonical_url)
        normalized.append(src)

    for resp in responses:
        retrieved_iso = resp.retrieved_at.isoformat()
        for raw in resp.results:
            url_parts = validate_and_canonicalize_url(raw.url)
            if url_parts is None:
                continue
            clean_url, canonical_url, domain = url_parts
            if canonical_url in seen_canonical:
                duplicate_count += 1
                continue
            excerpt = _clip_text(raw.content, max_excerpt_chars)
            title = _clip_text(raw.title, 260) or domain
            if not excerpt:
                continue
            if len(normalized) >= max_sources:
                break

            seen_canonical.add(canonical_url)
            src_id = f"SRC-{len(normalized) + 1}"
            pub_at = raw.published_date.strip()[:64] if raw.published_date else None
            if pub_at == "":
                pub_at = None

            normalized.append(
                NormalizedResearchSource(
                    source_id=src_id,
                    title=title,
                    url=clean_url,
                    canonical_url=canonical_url,
                    domain=domain,
                    content_excerpt=excerpt,
                    provider_relevance_score=raw.score,
                    published_at=pub_at,
                    retrieved_at=retrieved_iso,
                    search_query=resp.query,
                    content_type="search_excerpt",
                    source_type=classify_source_type(domain),
                )
            )
    return normalized, duplicate_count


def format_research_evidence_block(
    sources: list[NormalizedResearchSource],
    *,
    max_context_chars: int = 24000,
) -> str:
    """Wrap untrusted search excerpts in explicit XML boundaries within total context cap."""
    text, _ = pack_research_evidence_with_ids(sources, max_context_chars=max_context_chars)
    return text


def pack_research_evidence_with_ids(
    sources: list[NormalizedResearchSource],
    *,
    max_context_chars: int = 24000,
) -> tuple[str, list[str]]:
    """Return bounded XML evidence block plus exact ordered list of included SRC-* IDs."""
    blocks: list[str] = []
    included_ids: list[str] = []
    used = 0
    for src in sources:
        safe_title = sanitize_research_delimiters(src.title).replace('"', "'")
        safe_body = sanitize_research_delimiters(src.content_excerpt)
        pub_attr = f' published_at="{src.published_at}"' if src.published_at else ""
        block = (
            f'<source id="{src.source_id}" domain="{src.domain}" '
            f'source_type="{src.source_type}" content_type="{src.content_type}"'
            f'{pub_attr} title="{safe_title}">\n'
            f"{safe_body}\n"
            "</source>"
        )
        if blocks and used + len(block) + 2 > max_context_chars:
            break
        blocks.append(block)
        included_ids.append(src.source_id)
        used += len(block) + 2
    return "\n\n".join(blocks), included_ids


def render_research_report_markdown(
    report: ResearchReportOutput,
    sources: list[NormalizedResearchSource],
) -> str:
    """Render structured ResearchReportOutput cleanly into plain Markdown without raw HTML."""
    lines: list[str] = [f"## {report.title}", "", report.executive_summary]

    if report.key_findings:
        lines.extend(["", "### Key Findings"])
        for finding in report.key_findings:
            cites = " ".join(f"[{sid}]" for sid in finding.source_ids)
            suffix = f" {cites}" if cites else ""
            lines.append(f"- {finding.statement}{suffix}")

    for section in report.sections:
        cites = " ".join(f"[{sid}]" for sid in section.source_ids)
        suffix = f" ({cites})" if cites else ""
        lines.extend(["", f"### {section.heading}{suffix}", section.content])

    if report.comparison:
        lines.extend(["", "### Comparison"])
        for row in report.comparison:
            cites = " ".join(f"[{sid}]" for sid in row.source_ids)
            suffix = f" {cites}" if cites else ""
            details_txt = " | ".join(row.details)
            lines.append(f"- **{row.criterion}:** {details_txt}{suffix}")

    lines.extend(["", "### Conclusion", report.conclusion])

    if report.recommendations:
        lines.extend(["", "### Recommendations"])
        for rec in report.recommendations:
            lines.append(f"- {rec}")

    if report.limitations or report.unanswered_questions:
        lines.extend(["", "### Limitations & Open Questions"])
        for lim in report.limitations:
            lines.append(f"- Limitation: {lim}")
        for q in report.unanswered_questions:
            lines.append(f"- Unanswered: {q}")

    if report.citations:
        src_map = {s.source_id: s for s in sources}
        ref_labels = [
            f"[{sid}] {src_map[sid].title} ({src_map[sid].domain})"
            if sid in src_map
            else f"[{sid}]"
            for sid in report.citations
        ]
        lines.extend(["", "### Sources Referenced", *[f"- {lbl}" for lbl in ref_labels]])

    return "\n".join(lines).strip()
