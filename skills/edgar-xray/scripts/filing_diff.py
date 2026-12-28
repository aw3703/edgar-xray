"""Two-year 10-K footnote section slicer, YoY semantic/numeric diff, and 8-K/transcript cross-check."""

from __future__ import annotations

import difflib
import html
from html.parser import HTMLParser
from pathlib import Path
import re


class _VisibleTextExtractor(HTMLParser):
    """Fast stdlib HTML-to-text parser skipping scripts, styles, and hidden iXBRL headers."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self._skip_stack: list[str] = []
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        style = dict(attrs).get("style") or ""
        if self._skip_stack:
            if t == self._skip_stack[-1]:
                self._skip_stack.append(t)
            return
        if t in {"script", "style", "ix:header", "ix:hidden"} or "display:none" in style.replace(" ", "").lower():
            self._skip_stack.append(t)
        elif t in {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "td", "th"}:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_stack and t == self._skip_stack[-1]:
            self._skip_stack.pop()

    def handle_data(self, data: str) -> None:
        if not self._skip_stack and data.strip():
            self._chunks.append(data)

    def handle_entityref(self, name: str) -> None:
        if not self._skip_stack:
            self._chunks.append(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        if not self._skip_stack:
            self._chunks.append(html.unescape(f"&#{name};"))

    def get_text(self) -> str:
        raw = " ".join(self._chunks)
        return re.sub(r"\s+", " ", raw).strip()


def html_to_clean_text(raw_html: str) -> str:
    """Convert raw EDGAR HTML/iXBRL filing into normalized visible whitespace-collapsed prose."""
    parser = _VisibleTextExtractor()
    parser.feed(raw_html)
    parser.close()
    return parser.get_text()


SECTION_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "risk_factors",
        "Item 1A. Risk Factors",
        re.compile(r"\bItem\s+1A\.?\s*(?:[-—–:.]|\s)\s*Risk\s+Factors\b", re.IGNORECASE),
    ),
    (
        "critical_accounting",
        "Critical Accounting Policies & Estimates",
        re.compile(
            r"\b(?:Critical\s+Accounting\s+(?:Policies(?:\s+and\s+Estimates)?|Estimates)|"
            r"Summary\s+of\s+Significant\s+Accounting\s+Policies)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "revenue_recognition",
        "Revenue Recognition (ASC 606)",
        re.compile(
            r"(?:\bNote\s+\d+\s*[-—–:.]\s*Revenue(?:\s+Recognition|\s+from\s+Contracts\s+with\s+Customers)?\b|"
            r"\bRevenue\s+from\s+Contracts\s+with\s+Customers\b|\bRevenue\s+Recognition\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "related_party",
        "Related-Party Transactions",
        re.compile(
            r"(?:\bNote\s+\d+\s*[-—–:.]\s*Related[- ]Party(?:\s+Transactions)?\b|"
            r"\bRelated[- ]Party\s+Transactions\b|"
            r"\bTransactions\s+with\s+Related\s+(?:Persons|Parties)\b|"
            r"\bCertain\s+Relationships\s+and\s+Related\s+Transactions\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "commitments_contingencies",
        "Commitments, Contingencies & Purchase Obligations",
        re.compile(
            r"(?:\bNote\s+\d+\s*[-—–:.]\s*Commitments\s+and\s+Contingencies\b|"
            r"\bCommitments\s+and\s+Contingencies\b|"
            r"\bContractual\s+Obligations\s+and\s+Commitments\b|"
            r"\bUnconditional\s+Purchase\s+Obligations\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "segment_concentration",
        "Segments & Customer Concentration",
        re.compile(
            r"(?:\bNote\s+\d+\s*[-—–:.]\s*(?:Segment(?:\s+Information|\s+Reporting)?|Concentration\s+of\s+(?:Credit\s+)?Risk)\b|"
            r"\bSegment\s+(?:Information|Reporting|and\s+Geographic\s+Data)\b|"
            r"\bConcentration\s+of\s+(?:Credit\s+)?Risk\b|"
            r"\b(?:Significant|Major)\s+Customers\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "debt_covenants",
        "Debt, Credit Facilities & Covenants",
        re.compile(
            r"(?:\bNote\s+\d+\s*[-—–:.]\s*(?:Debt|Long[- ]Term\s+Debt|Credit\s+Facilities|Borrowings)\b|"
            r"\bLong[- ]Term\s+Debt\b|\bDebt\s+and\s+Credit\s+Facilities\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "goodwill_acquisitions",
        "Goodwill, Intangibles & Acquisitions",
        re.compile(
            r"(?:\bNote\s+\d+\s*[-—–:.]\s*(?:Goodwill(?:\s+and\s+Intangible\s+Assets)?|Business\s+Combinations|Acquisitions)\b|"
            r"\bGoodwill\s+and\s+Intangible\s+Assets\b|\bBusiness\s+Combinations\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "critical_audit_matters",
        "Critical Audit Matters (Auditor Report)",
        re.compile(r"\bCritical\s+Audit\s+Matters?\b", re.IGNORECASE),
    ),
]

_NEXT_HEADING_RE = re.compile(
    r"(?:\bItem\s+\d+[A-Z]?\.\s+[A-Z]|\bNote\s+\d+\s*[-—–.]\s+[A-Z])",
)
_TOC_MARKER_RE = re.compile(
    r"(?:table\s+of\s+contents|incorporated\s+by\s+reference|"
    r"(?:Item\s+\d+[A-Z]?\.?\s+.{0,55}){2,})",
    re.IGNORECASE,
)
_TOC_PAGE_NUM_RE = re.compile(r"^\s+\d{1,3}\s+(?:Item|Note|PART|[A-Z][a-z]+)\b")

_FORENSIC_KEYWORDS: tuple[tuple[str, int], ...] = (
    ("material weakness", 4),
    ("restat", 4),
    ("going concern", 4),
    ("subpoena", 4),
    ("sec ", 3),
    ("covenant", 3),
    ("related party", 3),
    ("related-party", 3),
    ("useful life", 3),
    ("impairment", 3),
    ("concentration", 3),
    ("non-marketable", 3),
    ("purchase obligation", 3),
    ("10%", 3),
    ("customer", 2),
    ("litigation", 2),
    ("export", 2),
    ("tariff", 2),
    ("commitment", 2),
    ("guarantee", 2),
    ("factoring", 3),
    ("supplier", 2),
    ("deferred", 2),
    ("capitaliz", 2),
    ("amortiz", 2),
    ("goodwill", 2),
    ("acquisition", 2),
    ("layoff", 2),
    ("restructuring", 2),
    ("estimate", 1),
    ("reclassif", 3),
    ("terminate", 2),
    ("default", 3),
)


def _is_toc_hit(clean_text: str, start: int, end: int) -> bool:
    n = len(clean_text)
    if n <= 4000:
        return False
    pre = clean_text[max(0, start - 90): start]
    post = clean_text[end: min(n, end + 320)]
    if start < 0.05 * n and _TOC_MARKER_RE.search(f"{pre} {post}"):
        return True
    if start < 0.15 * n and _TOC_PAGE_NUM_RE.match(post):
        return True
    if "table of contents" in pre.lower():
        return True
    return False


def extract_10k_sections(clean_text: str, max_section_chars: int = 18000) -> dict[str, str]:
    """Slice up to 8 high-risk 10-K/20-F sections/footnotes while skipping Table of Contents hits."""
    if not clean_text:
        return {}
    n = len(clean_text)
    extracted: dict[str, str] = {}

    for key, _label, pat in SECTION_PATTERNS:
        matches = list(pat.finditer(clean_text))
        if not matches:
            continue

        best_slice: str | None = None
        best_score = -1.0
        for m in matches:
            if _is_toc_hit(clean_text, m.start(), m.end()):
                continue
            cand_start = m.start()
            cand_limit = min(n, cand_start + max_section_chars)
            tail = clean_text[cand_start:cand_limit]
            # Find next major Item / Note boundary after at least 500 chars of content
            end_pos = len(tail)
            if len(tail) > 650:
                nxt = _NEXT_HEADING_RE.search(tail, pos=600)
                if nxt:
                    end_pos = nxt.start()
            body = tail[:end_pos].strip()
            if len(body) < 120:
                continue
            # Prefer body matches with rich prose sentences over terse headings/cross-references
            sentence_cnt = len(re.findall(r"\.\s+[A-Z]", body[:4000]))
            body_score = min(len(body), 8000) / 100.0 + sentence_cnt * 6.0
            if body_score > best_score:
                best_score = body_score
                best_slice = body

        if best_slice:
            extracted[key] = best_slice

    return extracted


def _split_sentences(text: str, max_sentences: int = 140) -> list[str]:
    """Split normalized prose into clean, deduplicated sentences >= 45 chars."""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9$])", text or "")
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        s = re.sub(r"\s+", " ", p).strip()
        if len(s) < 45:
            continue
        norm_key = s.lower()[:120]
        if norm_key in seen:
            continue
        seen.add(norm_key)
        out.append(s[:420] + ("..." if len(s) > 420 else ""))
        if len(out) >= max_sentences:
            break
    return out


def _token_set(sentence: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9%$]+", sentence.lower()) if len(w) > 2 or "%" in w}


def _keyword_score(sentence: str) -> int:
    low = f" {sentence.lower()} "
    score = 0
    for kw, wt in _FORENSIC_KEYWORDS:
        if kw in low:
            score += wt
    if re.search(r"\d+(?:\.\d+)?%|\$\d", sentence):
        score += 2
    return score


def _max_jaccard(tok: set[str], ref_sets: list[set[str]]) -> float:
    if not tok or not ref_sets:
        return 0.0
    best = 0.0
    for r in ref_sets:
        if not r:
            continue
        inter = len(tok & r)
        if inter == 0:
            continue
        union = len(tok | r)
        if union > 0:
            val = inter / union
            if val > best:
                best = val
                if best >= 0.65:
                    return best
    return best


_NUM_PCT_RE = re.compile(r"\b\d{1,3}(?:\.\d+)?%")
_NUM_MONEY_RE = re.compile(r"\$\d[\d,.]*(?:\s*(?:million|billion|thousand))?\b", re.IGNORECASE)
_NUM_LIFE_RE = re.compile(r"\b\d+\s*(?:to|-)\s*\d+\s*years\b", re.IGNORECASE)


def _extract_numeric_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for pat in (_NUM_PCT_RE, _NUM_MONEY_RE, _NUM_LIFE_RE):
        for m in pat.finditer(text or ""):
            tok = re.sub(r"\s+", " ", m.group(0).strip())
            tokens.add(tok)
    return tokens


def compute_yoy_10k_diff(
    latest_text: str,
    prior_text: str,
    latest_meta: dict | None = None,
    prior_meta: dict | None = None,
) -> dict:
    """Compare two consecutive annual 10-K/20-F filings across 8 footnote/risk sections."""
    sec_latest = extract_10k_sections(latest_text)
    sec_prior = extract_10k_sections(prior_text)
    label_map = {k: lbl for k, lbl, _ in SECTION_PATTERNS}

    section_diffs: list[dict] = []
    all_highlights: list[str] = []
    total_added_alerts = 0
    total_removed_alerts = 0

    for key, label, _ in SECTION_PATTERNS:
        t_new = sec_latest.get(key, "")
        t_old = sec_prior.get(key, "")
        if not t_new and not t_old:
            continue

        if t_new and t_old:
            ratio = difflib.SequenceMatcher(None, t_old[:12000], t_new[:12000]).quick_ratio()
            churn = round(max(0.0, 1.0 - ratio), 4)
        else:
            churn = 1.0

        sents_new = _split_sentences(t_new)
        sents_old = _split_sentences(t_old)
        toks_new = [_token_set(s) for s in sents_new]
        toks_old = [_token_set(s) for s in sents_old]

        added_candidates: list[tuple[int, float, str]] = []
        for s, tk in zip(sents_new, toks_new):
            sim = _max_jaccard(tk, toks_old)
            if sim < 0.55:
                kw = _keyword_score(s)
                added_candidates.append((kw, -sim, s))
        added_candidates.sort(reverse=True)
        added_sents = [item[2] for item in added_candidates[:5]]

        removed_candidates: list[tuple[int, float, str]] = []
        for s, tk in zip(sents_old, toks_old):
            sim = _max_jaccard(tk, toks_new)
            kw = _keyword_score(s)
            if sim < 0.55 and kw >= 2:
                removed_candidates.append((kw, -sim, s))
        removed_candidates.sort(reverse=True)
        removed_sents = [item[2] for item in removed_candidates[:4]]

        nums_new = _extract_numeric_tokens(t_new[:12000])
        nums_old = _extract_numeric_tokens(t_old[:12000])
        added_nums = sorted(nums_new - nums_old)[:8]
        removed_nums = sorted(nums_old - nums_new)[:8]

        total_added_alerts += sum(1 for kw, _, _ in added_candidates if kw >= 2)
        total_removed_alerts += len(removed_sents)

        section_diffs.append(
            {
                "section_key": key,
                "label": label,
                "latest_chars": len(t_new),
                "prior_chars": len(t_old),
                "churn_ratio": churn,
                "added_clauses": added_sents,
                "removed_clauses": removed_sents,
                "added_numeric_tokens": added_nums,
                "removed_numeric_tokens": removed_nums,
            }
        )

    high_churn = sorted(section_diffs, key=lambda d: d["churn_ratio"], reverse=True)
    for sd in high_churn[:4]:
        if sd["churn_ratio"] >= 0.25 or sd["removed_clauses"] or sd["added_clauses"]:
            all_highlights.append(
                f"{sd['label']}: {sd['churn_ratio']:.1%} text churn | "
                f"+{len(sd['added_clauses'])} notable additions, -{len(sd['removed_clauses'])} dropped/softened disclosures."
            )

    if not section_diffs:
        return {
            "available": False,
            "reason": "Unable to slice matching 10-K sections across the two filings.",
            "sections": [],
            "high_churn_sections": [],
            "diff_highlights": [],
            "section_labels": label_map,
        }

    return {
        "available": True,
        "latest_filing": {
            "form": (latest_meta or {}).get("form"),
            "filing_date": (latest_meta or {}).get("filing_date"),
            "accession": (latest_meta or {}).get("accession"),
        },
        "prior_filing": {
            "form": (prior_meta or {}).get("form"),
            "filing_date": (prior_meta or {}).get("filing_date"),
            "accession": (prior_meta or {}).get("accession"),
        },
        "sections_matched": len(section_diffs),
        "sections": section_diffs,
        "high_churn_sections": high_churn,
        "total_added_alerts": total_added_alerts,
        "total_removed_alerts": total_removed_alerts,
        "diff_highlights": all_highlights,
    }


_NON_GAAP_PAT = re.compile(
    r"\b(?:non-gaap|adjusted\s+(?:ebitda|operating\s+income|net\s+income|eps|free\s+cash\s+flow)|"
    r"stock-based\s+compensation|one-time|acquisition-related|amortization\s+of\s+intangible)\b",
    re.IGNORECASE,
)
_GUIDANCE_PAT = re.compile(
    r"\b(?:outlook|guidance|expects?\s+(?:revenue|margin|earnings)|backlog|"
    r"remaining\s+performance\s+obligations|\brpo\b|inventory|demand|macroeconomic|headwind)\b",
    re.IGNORECASE,
)
_QA_TENSION_PAT = re.compile(
    r"\b(?:q&a|question-and-answer|operator|clarify|pushback|decelerat|compression|churn|elongat)\b",
    re.IGNORECASE,
)


_EXCLUSION_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("stock_based_compensation", "Stock-Based Compensation", re.compile(r"stock[- ]based\s+compensation|share[- ]based\s+compensation", re.IGNORECASE)),
    ("restructuring", "Restructuring / Severance", re.compile(r"\brestructuring\b|\bseverance\b", re.IGNORECASE)),
    ("acquisition_amortization", "Acquisition / Intangible Amortization", re.compile(r"acquisition[- ]related|amortization\s+of\s+(?:acquired\s+)?intangible|purchase\s+accounting", re.IGNORECASE)),
    ("litigation_settlement", "Litigation / Regulatory Settlement", re.compile(r"litigation|legal\s+settlement|regulatory\s+settlement", re.IGNORECASE)),
    ("impairment_writedown", "Impairment / Write-Down", re.compile(r"impairment|write[- ]?down", re.IGNORECASE)),
    ("transformation_integration", "Transformation / Integration Costs", re.compile(r"transformation\s+cost|integration\s+cost|one[- ]time\s+charge", re.IGNORECASE)),
]


def _extract_matching_sentences(text: str, pattern: re.Pattern[str], limit: int = 5) -> list[str]:
    hits: list[str] = []
    for sent in _split_sentences(text, max_sentences=320):
        if pattern.search(sent):
            hits.append(sent)
            if len(hits) >= limit:
                break
    return hits


_GUIDANCE_RAISE_RE = re.compile(
    r"\b(?:rais(?:e[ds]?|ing)|increas(?:e[ds]?|ing)|upgrad(?:e[ds]?|ing))\b.{0,70}?\b(?:full[- ]?year|fiscal|annual|revenue|eps|earnings|margin)?\s*(?:guidance|outlook|forecast)\b",
    re.IGNORECASE,
)
_GUIDANCE_LOWER_RE = re.compile(
    r"\b(?:lower(?:ed|ing|s)?|reduc(?:e[ds]?|ing)|cut(?:ting)?|trim(?:med|ming|s)?|withdraw(?:ing|n)?|withdrew|suspend(?:ed|ing)?)\b.{0,70}?\b(?:full[- ]?year|fiscal|annual|revenue|eps|earnings|margin)?\s*(?:guidance|outlook|forecast)\b",
    re.IGNORECASE,
)
_GUIDANCE_REAFFIRM_RE = re.compile(
    r"\b(?:reaffirm(?:ed|ing|s)?|maintain(?:ed|ing|s)?|reit(?:erat(?:ed|ing|es?)))\b.{0,70}?\b(?:guidance|outlook)\b",
    re.IGNORECASE,
)
_GUIDANCE_REV_NUM_RE = re.compile(
    r"\b(?:revenue|net\s+sales)\b.{0,90}?\$\s?\d[\d,.]*(?:\s*(?:to|-|–)\s*\$?\s?\d[\d,.]*)?\s*(?:billion|million)\b",
    re.IGNORECASE,
)
_GUIDANCE_MARGIN_EPS_RE = re.compile(
    r"\b(?:gross\s+margin|operating\s+margin|diluted\s+eps|non-gaap\s+eps|gaap\s+eps)\b.{0,80}?(?:\d{1,2}(?:\.\d+)?\s*%|\$\s?\d[\d,.]*)",
    re.IGNORECASE,
)


def _extract_guidance_signals(text: str) -> dict:
    """Extract directional guidance revisions and quantitative revenue/margin/EPS outlook mentions."""
    raised: list[str] = []
    lowered: list[str] = []
    reaffirmed: list[str] = []
    rev_snips: list[str] = []
    margin_eps_snips: list[str] = []

    for sent in _split_sentences(text, max_sentences=1400):
        low = sent.lower()
        if not any(k in low for k in ("guidance", "outlook", "expect", "forecast", "projected")):
            continue
        if _GUIDANCE_LOWER_RE.search(sent) and len(lowered) < 2:
            lowered.append(sent)
        elif _GUIDANCE_RAISE_RE.search(sent) and len(raised) < 2:
            raised.append(sent)
        elif _GUIDANCE_REAFFIRM_RE.search(sent) and len(reaffirmed) < 2:
            reaffirmed.append(sent)
        if _GUIDANCE_REV_NUM_RE.search(sent) and len(rev_snips) < 3:
            rev_snips.append(sent)
        if _GUIDANCE_MARGIN_EPS_RE.search(sent) and len(margin_eps_snips) < 3:
            margin_eps_snips.append(sent)

    if lowered and not raised:
        direction = "LOWERED_OR_WITHDRAWN"
    elif raised and not lowered:
        direction = "RAISED"
    elif raised and lowered:
        direction = "MIXED_REVISED"
    elif reaffirmed:
        direction = "REAFFIRMED"
    elif rev_snips or margin_eps_snips:
        direction = "QUANTITATIVE_OUTLOOK_PROVIDED"
    else:
        direction = "UNSPECIFIED"

    return {
        "direction": direction,
        "raised_snippets": raised,
        "lowered_snippets": lowered,
        "revenue_guidance_snippets": rev_snips,
        "margin_or_eps_snippets": margin_eps_snips,
    }


def analyze_management_commentary(
    release_exhibits: list[dict],
    transcript_path: str | None,
    core_snapshot: dict,
) -> dict:
    """Extract 8-K Item 2.02 / 6-K Exhibit 99.x (multi-quarter) and optional transcript excerpts, paired with XBRL reality checks."""
    sources: list[str] = []
    seen_sources: set[str] = set()
    combined_chunks: list[str] = []
    filing_texts: dict[str, str] = {}

    for idx, ex in enumerate(release_exhibits or []):
        cleaned = html_to_clean_text(ex.get("raw_html") or "")
        if cleaned:
            fdate = ex.get("filing_date") or "N/A"
            fname = ex.get("filename") or "ex99"
            src_lbl = f"SEC Filing Exhibit ({fname}, filed {fdate})"
            if src_lbl not in seen_sources:
                seen_sources.add(src_lbl)
                sources.append(src_lbl)
            combined_chunks.append(cleaned[:90000])
            fkey = str(ex.get("accession") or fdate or idx)
            filing_texts[fkey] = (filing_texts.get(fkey, "") + " " + cleaned[:70000]).strip()

    transcript_provided = False
    if transcript_path:
        p = Path(transcript_path).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"Transcript file not found: {transcript_path}")
        txt = p.read_text(encoding="utf-8", errors="ignore")
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt:
            transcript_provided = True
            sources.append(f"Local Transcript ({p.name})")
            combined_chunks.append(txt[:120000])

    if not combined_chunks:
        return {
            "available": False,
            "transcript_provided": False,
            "sources": [],
            "non_gaap_excerpts": [],
            "guidance_excerpts": [],
            "guidance_signals": {"direction": "UNSPECIFIED", "raised_snippets": [], "lowered_snippets": [], "revenue_guidance_snippets": [], "margin_or_eps_snippets": []},
            "qa_excerpts": [],
            "nongaap_persistence": {"filings_checked": 0, "category_counts": {}, "persistent_categories": [], "persistent_nongaap_flag": False},
            "reality_cross_checks": [],
            "reason": "No 8-K Item 2.02 / 6-K earnings release exhibits or local --transcript file available.",
        }

    merged = " ".join(combined_chunks)
    non_gaap_hits = _extract_matching_sentences(merged, _NON_GAAP_PAT, limit=6)
    guidance_hits = _extract_matching_sentences(merged, _GUIDANCE_PAT, limit=6)
    guidance_signals = _extract_guidance_signals(merged)
    qa_hits = _extract_matching_sentences(merged, _QA_TENSION_PAT, limit=5) if transcript_provided else []

    # Multi-quarter Non-GAAP Exclusion Persistence across 8-K / 6-K releases
    cat_counts: dict[str, int] = {k: 0 for k, _, _ in _EXCLUSION_PATTERNS}
    cat_labels = {k: lbl for k, lbl, _ in _EXCLUSION_PATTERNS}
    for _fkey, ftxt in filing_texts.items():
        # Focus on non-GAAP adjustment windows when available, fallback to release text
        for key, _lbl, pat in _EXCLUSION_PATTERNS:
            if pat.search(ftxt) and _NON_GAAP_PAT.search(ftxt):
                cat_counts[key] += 1
    persistent_keys = [k for k, cnt in cat_counts.items() if cnt >= 2]
    persistent_labels = [cat_labels[k] for k in persistent_keys]
    nongaap_persistence = {
        "filings_checked": len(filing_texts),
        "category_counts": cat_counts,
        "persistent_categories": persistent_labels,
        "persistent_nongaap_flag": bool(len(filing_texts) >= 2 and persistent_keys),
    }

    # Deterministic reality cross-checks vs audited XBRL
    ref = (core_snapshot.get("reformulated") or [{}])[-1]
    rev = ref.get("revenue") or 0.0
    ni = ref.get("net_income")
    fcf_cash = ref.get("fcf_cash")
    fcf_after_sbc = ref.get("fcf_after_sbc")
    sbc_pct = ref.get("sbc_pct_rev")
    for_sec = core_snapshot.get("forensic") or {}
    dso_delta = (for_sec.get("working_capital") or {}).get("dso_delta") if for_sec.get("available") else None
    ttm = core_snapshot.get("ttm") or {}
    inv_fg = core_snapshot.get("modern_inv_fg_yoy")

    checks: list[str] = []
    if guidance_signals["direction"] == "LOWERED_OR_WITHDRAWN":
        checks.append(
            "Forward Guidance Cut / Withdrawn: Earnings release explicitly lowered or withdrew forward outlook targets."
        )
    elif guidance_signals["direction"] == "RAISED":
        checks.append(
            "Forward Guidance Raised: Management raised forward revenue/earnings outlook in latest SEC filing."
        )
    if nongaap_persistence["persistent_nongaap_flag"]:
        checks.append(
            f"Persistent Non-GAAP Exclusion Alert: {', '.join(persistent_labels)} excluded across multiple ({len(filing_texts)}) consecutive 8-K Item 2.02 earnings releases — treat as recurring operating expenses rather than one-time items."
        )
    if non_gaap_hits and ni is not None and fcf_cash is not None and fcf_cash > 0 and ni < 0.50 * fcf_cash:
        checks.append(
            f"Non-GAAP / Adjusted Emphasis vs. GAAP Reality: Management highlights Non-GAAP/Adjusted metrics while GAAP NI (${ni/1e6:,.1f}M) is <50% of Cash FCF (${fcf_cash/1e6:,.1f}M) — reconcile SBC (${(ref.get('sbc') or 0)/1e6:,.1f}M) and M&A amortization add-backs."
        )
    if non_gaap_hits and sbc_pct is not None and sbc_pct > 0.10:
        checks.append(
            f"Heavy SBC Dilution Gap: Stock-based compensation absorbs {sbc_pct:.1%} of Revenue (post-SBC FCF = ${(fcf_after_sbc or 0)/1e6:,.1f}M)."
        )
    if guidance_hits and dso_delta is not None and dso_delta > 15.0:
        checks.append(
            f"Demand / Backlog Narrative vs. Receivables Stretch: Guidance cites demand/outlook while DSO expanded +{dso_delta:.1f} days."
        )
    if ttm.get("available") and ttm.get("latest_q_yoy_rev_growth") is not None:
        g_q = ttm["latest_q_yoy_rev_growth"]
        if guidance_hits and g_q < 0.05 and rev > 0:
            checks.append(
                f"Growth Deceleration Check: Latest-quarter TTM YoY revenue growth slowed to {g_q:+.1%}."
            )
    if inv_fg is not None and inv_fg > 0.35:
        checks.append(
            f"Finished-Goods Inventory Build vs. Demand Tone: Finished-goods inventory rose {inv_fg:+.1%} YoY."
        )

    return {
        "available": True,
        "transcript_provided": transcript_provided,
        "sources": sources,
        "non_gaap_excerpts": non_gaap_hits,
        "guidance_excerpts": guidance_hits,
        "guidance_signals": guidance_signals,
        "qa_excerpts": qa_hits,
        "nongaap_persistence": nongaap_persistence,
        "reality_cross_checks": checks,
    }


# ---------------------------------------------------------------------------
# Empirical Forensic Modules: CAM Diff, Re-Audit, Exhibit 21 & Disclosure Quality
# ---------------------------------------------------------------------------

_CAM_THEME_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("inventory_valuation", re.compile(r"\binventor(?:y|ies)\b.{0,90}\b(?:valuation|excess|obsolete|write-?down|reserve|lower\s+of\s+cost)|\bvaluation\s+of\s+inventor", re.IGNORECASE)),
    ("ma_valuation", re.compile(r"business\s+combination|acquisition|fair\s+value\s+of\s+(?:acquired\s+)?intangible|contingent\s+consideration", re.IGNORECASE)),
    ("goodwill_impairment", re.compile(r"\bgoodwill\b.{0,80}\bimpairment|\bimpairment\b.{0,80}\bgoodwill", re.IGNORECASE)),
    ("revenue_recognition", re.compile(r"revenue\s+recognition|standalone\s+selling\s+price|variable\s+consideration|principal\s+versus\s+agent|asc\s+606", re.IGNORECASE)),
    ("going_concern_liquidity", re.compile(r"going\s+concern|substantial\s+doubt|debt\s+covenant\s+compliance", re.IGNORECASE)),
    ("tax_reserves", re.compile(r"uncertain\s+tax|valuation\s+allowance|income\s+tax(?:es)?", re.IGNORECASE)),
    ("credit_loss", re.compile(r"allowance\s+for\s+(?:credit|loan)\s+losses|expected\s+credit\s+loss", re.IGNORECASE)),
]

_REAUDIT_PAT = re.compile(
    r"\b(?:re-?audit(?:ed|ing)?|predecessor\s+auditor(?:s)?|audited\s+by\s+other\s+auditors|previously\s+audited\s+by)\b",
    re.IGNORECASE,
)
_CAM_END_PAT = re.compile(
    r"(?:/s/|we\s+have\s+served\s+as\s+the\s+company(?:'s)?\s+auditor\s+since|consolidated\s+balance\s+sheets|consolidated\s+statements\s+of\s+(?:operations|income))",
    re.IGNORECASE,
)


def _truncate_cam_block(block: str) -> str:
    if not block or len(block) <= 140:
        return block
    m_end = _CAM_END_PAT.search(block[120:])
    if m_end:
        return block[: 120 + m_end.start()].strip()
    return block


def _extract_cam_block(clean_text: str) -> str:
    sec = extract_10k_sections(clean_text).get("critical_audit_matters", "")
    if sec:
        return _truncate_cam_block(sec)
    for m in re.finditer(r"\bcritical\s+audit\s+matters?\b", clean_text or "", re.IGNORECASE):
        if _is_toc_hit(clean_text, m.start(), m.end()):
            continue
        win = clean_text[m.start(): min(len(clean_text), m.start() + 6500)]
        if re.search(r"there\s+(?:are|were)\s+no\s+critical\s+audit\s+matters", win[:180], re.IGNORECASE):
            continue
        return _truncate_cam_block(win)
    return ""


def _cam_themes_for_text(block: str) -> list[str]:
    if not block:
        return []
    return [name for name, pat in _CAM_THEME_PATTERNS if pat.search(block)]


def analyze_audit_report_signals(latest_text: str, prior_text: str | None = None) -> dict:
    """Detect YoY Critical Audit Matter (CAM) shifts and predecessor-auditor re-audit disclosures."""
    cam_latest = _extract_cam_block(latest_text or "")
    cam_prior = _extract_cam_block(prior_text or "") if prior_text else ""

    latest_themes = set(_cam_themes_for_text(cam_latest))
    prior_themes = set(_cam_themes_for_text(cam_prior))
    new_themes = sorted(latest_themes - prior_themes)
    new_high_risk = bool(
        set(new_themes) & {"inventory_valuation", "ma_valuation", "goodwill_impairment", "revenue_recognition", "going_concern_liquidity"}
    )

    re_audit_hits: list[str] = []
    txt = latest_text or ""
    for am in re.finditer(r"report\s+of\s+independent\s+registered\s+public\s+accounting\s+firm", txt, re.IGNORECASE):
        if _is_toc_hit(txt, am.start(), am.end()):
            continue
        win = txt[am.start(): min(len(txt), am.end() + 12000)]
        rm = _REAUDIT_PAT.search(win)
        if rm:
            lo = max(0, rm.start() - 80)
            hi = min(len(win), rm.end() + 180)
            re_audit_hits.append(f"...{win[lo:hi].strip()}...")
            break
    if not re_audit_hits:
        rm = _REAUDIT_PAT.search(txt)
        if rm:
            lo = max(0, rm.start() - 80)
            hi = min(len(txt), rm.end() + 180)
            re_audit_hits.append(f"...{txt[lo:hi].strip()}...")

    return {
        "available": bool(cam_latest or re_audit_hits),
        "cam_latest_themes": sorted(latest_themes),
        "cam_prior_themes": sorted(prior_themes),
        "new_cam_themes": new_themes,
        "new_high_risk_cam_flag": new_high_risk,
        "cam_latest_excerpt": cam_latest[:500] if cam_latest else None,
        "re_audit_flag": bool(re_audit_hits),
        "re_audit_snippets": re_audit_hits,
    }


_EX21_ROW_SPLIT_RE = re.compile(r"</?(?:tr|p|div|li|br)\b[^>]*>|\r?\n", re.IGNORECASE)
_EX21_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_EX21_TD_RE = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_EX21_HEADER_NOISE_RE = re.compile(
    r"^(?:ex-?21(?:\.\d+)?|ex-?8(?:\.\d+)?|.*\.html?|document|exhibit\s+(?:21|8)(?:\.\d+)?|"
    r"list\s+of\s+subsidiaries(?:\s+and\s+consolidated\s+entities)?(?:\s+of)?|"
    r"subsidiar(?:y|ies)(?:\s+of\b.*)?|subsidiary\s+name|name\s+of\s+(?:subsidiary|entity)|"
    r"entity\s+name|jurisdiction(?:\s+of\s+(?:incorporation|organization))?|"
    r"state\s+or\s+(?:other\s+)?jurisdiction(?:\s+of\s+(?:incorporation|organization))?|"
    r"place\s+of\s+incorporation|percentage\s+of\s+(?:ownership|voting|equity).*|"
    r"ownership(?:\s+percentage)?|page\s+\d+|significant\s+subsidiaries|\*.*)$",
    re.IGNORECASE,
)
_EX21_TITLE_BANNER_RE = re.compile(
    r"(?:\bas\s+of\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2},\s*\d{4}\b|"
    r"^[A-Z][A-Z0-9\s,.&'-]{4,}(?:HOLDING\s+LIMITED|CORPORATION|CORP\.|INC\.)$)",
)
_OFFSHORE_JURIS_RE = re.compile(
    r"\b(?:cayman|british\s+virgin\s+islands|b\.?v\.?i\.?|bermuda|luxembourg|ireland|"
    r"netherlands|singapore|jersey|guernsey|mauritius|cyprus|hong\s+kong|"
    r"isle\s+of\s+man|barbados|bahamas|panama|curacao|gibraltar)\b",
    re.IGNORECASE,
)


def _clean_ex21_text(chunk: str) -> str:
    txt = html.unescape(_HTML_TAG_STRIP_RE.sub(" ", chunk))
    txt = txt.replace("\u200b", " ").replace("\xa0", " ").replace("\ufeff", " ")
    return re.sub(r"\s+", " ", txt).strip(" |-–—:")


def parse_exhibit_21_subsidiaries(raw_html: str) -> dict:
    """Parse Exhibit 21 / 8.1 HTML/text into deduplicated entity rows and offshore/conduit counts."""
    if not raw_html:
        return {"available": False, "total_count": 0, "offshore_count": 0, "sample": []}

    raw_rows: list[str] = []
    if re.search(r"<tr\b", raw_html, re.IGNORECASE):
        for tr_m in _EX21_TR_RE.finditer(raw_html):
            tr_inner = tr_m.group(1)
            td_cells = [_clean_ex21_text(td_m.group(1)) for td_m in _EX21_TD_RE.finditer(tr_inner)]
            kept_cells = [
                c
                for c in td_cells
                if c
                and not re.fullmatch(r"(?:\(\d{1,2}\)|\d{1,3}(?:\.\d+)?%?|\*+)", c)
                and not _EX21_HEADER_NOISE_RE.match(c)
            ]
            if kept_cells:
                joined = " — ".join(kept_cells)
                if len(kept_cells) >= 2 and all(len(c) >= 3 for c in kept_cells) or len(joined) >= 4:
                    raw_rows.append(joined)
    if not raw_rows:
        for chunk in _EX21_ROW_SPLIT_RE.split(raw_html):
            cleaned = _clean_ex21_text(chunk)
            if cleaned:
                raw_rows.append(cleaned)

    seen: set[str] = set()
    entities: list[str] = []
    offshore_count = 0

    for txt in raw_rows:
        if len(txt) < 4 or len(txt) > 220:
            continue
        if re.fullmatch(r"[\d,.\-()%$]+", txt):
            continue
        if _EX21_HEADER_NOISE_RE.match(txt) or _EX21_TITLE_BANNER_RE.search(txt):
            continue
        key = txt.lower()
        if key in seen:
            continue
        seen.add(key)
        entities.append(txt)
        if _OFFSHORE_JURIS_RE.search(txt):
            offshore_count += 1

    return {
        "available": len(entities) > 0,
        "total_count": len(entities),
        "offshore_count": offshore_count,
        "offshore_share": (offshore_count / len(entities)) if entities else 0.0,
        "sample": entities[:8],
    }


def compare_exhibit_21(latest_ex21: dict | None, prior_ex21: dict | None) -> dict:
    """Compare two consecutive 10-K Exhibit 21 subsidiary schedules for entity/offshore bloat."""
    if not latest_ex21:
        return {"available": False, "reason": "Latest Exhibit 21 subsidiary schedule unavailable."}

    cur = parse_exhibit_21_subsidiaries(latest_ex21.get("raw_html") or "")
    if not cur.get("available"):
        return {"available": False, "reason": "Could not parse entities from latest Exhibit 21."}

    prev = parse_exhibit_21_subsidiaries(prior_ex21.get("raw_html") or "") if prior_ex21 else None
    delta_cnt = (cur["total_count"] - prev["total_count"]) if (prev and prev.get("available")) else None
    delta_pct = (delta_cnt / prev["total_count"]) if (delta_cnt is not None and prev["total_count"] > 0) else None
    offshore_delta = (cur["offshore_share"] - prev["offshore_share"]) if (prev and prev.get("available")) else None

    bloat_flag = bool(
        (delta_pct is not None and delta_pct >= 0.25 and (delta_cnt or 0) >= 5)
        or (offshore_delta is not None and offshore_delta >= 0.08 and cur["offshore_count"] >= 3)
    )

    return {
        "available": True,
        "latest_filename": latest_ex21.get("filename"),
        "prior_filename": (prior_ex21 or {}).get("filename"),
        "latest_count": cur["total_count"],
        "prior_count": prev["total_count"] if (prev and prev.get("available")) else None,
        "delta_count": delta_cnt,
        "delta_pct": delta_pct,
        "offshore_latest": cur["offshore_count"],
        "offshore_prior": prev["offshore_count"] if (prev and prev.get("available")) else None,
        "offshore_share_latest": cur["offshore_share"],
        "offshore_share_delta": offshore_delta,
        "subsidiary_bloat_flag": bloat_flag,
    }


def _count_syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if len(w) <= 3:
        return 1
    if w.endswith("e") and not w.endswith(("le", "ee", "ye")):
        w = w[:-1]
    groups = re.findall(r"[aeiouy]+", w)
    return max(1, len(groups))


def compute_gunning_fog(text: str, max_chars: int = 60000) -> float | None:
    """Compute approximate Gunning Fog readability index on a bounded clean prose slice."""
    sample = (text or "")[:max_chars]
    sents = [s for s in re.split(r"[.!?]+", sample) if len(s.split()) >= 4]
    if not sents:
        return None
    total_words = 0
    complex_words = 0
    for s in sents:
        words = re.findall(r"[A-Za-z]+", s)
        total_words += len(words)
        for w in words:
            if _count_syllables(w) >= 3:
                complex_words += 1
    if total_words < 50:
        return None
    avg_sent_len = total_words / len(sents)
    pct_complex = (complex_words / total_words) * 100.0
    return round(0.4 * (avg_sent_len + pct_complex), 2)


_ASC606_PA_PAT = re.compile(
    r"\b(?:principal\s+(?:versus|vs\.?|or)\s+agent|principal-versus-agent|gross\s+(?:versus|vs\.?|or)\s+net\s+(?:basis|revenue|presentation)|"
    r"acts\s+as\s+(?:an\s+)?agent|acts\s+as\s+(?:a\s+)?principal)\b",
    re.IGNORECASE,
)
_PRINCIPAL_RPT_PAT = re.compile(
    r"\b(?:chief\s+executive|ceo|cfo|director|chairman|founder|brother|sister|spouse|father|mother|"
    r"family\s+member|controlling\s+stockholder|majority\s+stockholder|owned\s+by|affiliated\s+with\s+our)\b",
    re.IGNORECASE,
)
_RPT_BOILERPLATE_PAT = re.compile(
    r"(?:\bincorporated\s+(?:herein\s+|therein\s+)?by\s+reference\b|definitive\s+proxy\s+statement|proxy\s+statement|"
    r"director\s+independence|outside\s+director\s+compensation|non-employee\s+director|compensation\s+policy|"
    r"amended\s+and\s+restated\b|\b10-K\s+\d{3}-\d+)",
    re.IGNORECASE,
)
_RPT_ECONOMIC_CUE_PAT = re.compile(
    r"(?:\$\d|\b(?:transaction|lease[ds]?|sublease|loan(?:ed|s)?|advance[ds]?|purchase[ds]?|sale[s]?|sold|"
    r"service[s]?|consulting|royalt(?:y|ies)|payable|receivable|guarant(?:y|ee)|fees?|paid|reimburs|"
    r"million|thousand|entity\s+owned)\b)",
    re.IGNORECASE,
)
_POISON_PILL_PAT = re.compile(
    r"\b(?:stockholder\s+rights\s+plan|shareholder\s+rights\s+plan|poison\s+pill)\b|"
    r"(?:\b(?:acting\s+in\s+concert|synthetic\s+equity)\b.{0,180}\b(?:rights\s+agreement|beneficial\s+ownership|trigger)\b)",
    re.IGNORECASE,
)
_POISON_HYPO_PAT = re.compile(
    r"\b(?:could\s+adopt|may\s+adopt|does\s+not\s+currently\s+have|anti-?takeover\s+provisions\s+may)\b",
    re.IGNORECASE,
)
_ITEM408_PAT = re.compile(
    r"(?:Item\s+408|\bRule\s+10b5-1\s+(?:trading\s+)?arrangement)",
    re.IGNORECASE,
)


def analyze_disclosure_quality_and_governance(
    latest_text: str,
    prior_text: str | None = None,
    xbrl_tag_count: int | None = None,
) -> dict:
    """Assess Gunning Fog drift, ASC 606 Principal-vs-Agent exposure, Principal RPT, Poison Pills, and Item 408(a)."""
    if not latest_text:
        return {"available": False, "reason": "Empty 10-K text."}

    fog_latest = compute_gunning_fog(latest_text)
    fog_prior = compute_gunning_fog(prior_text) if prior_text else None
    fog_delta = round(fog_latest - fog_prior, 2) if (fog_latest is not None and fog_prior is not None) else None
    len_bloat = ((len(latest_text) - len(prior_text)) / len(prior_text)) if (prior_text and len(prior_text) > 0) else None
    obfuscation_flag = bool((fog_delta is not None and fog_delta >= 1.5) or (len_bloat is not None and len_bloat >= 0.25))

    secs_new = extract_10k_sections(latest_text)
    secs_old = extract_10k_sections(prior_text) if prior_text else {}

    # 1. ASC 606 Principal-vs-Agent (Gross vs Net Revenue)
    rev_txt_new = secs_new.get("revenue_recognition") or latest_text[:250000]
    rev_txt_old = secs_old.get("revenue_recognition") or (prior_text[:250000] if prior_text else "")
    pa_hits_new = _extract_matching_sentences(rev_txt_new, _ASC606_PA_PAT, limit=2)
    pa_detected_old = bool(rev_txt_old and _ASC606_PA_PAT.search(rev_txt_old))
    pa_res = {
        "detected": bool(pa_hits_new),
        "newly_added_yoy": bool(pa_hits_new and prior_text and not pa_detected_old),
        "snippets": pa_hits_new,
    }

    # 2. Principal vs Non-Principal Related-Party Transactions (suppressing Proxy-statement boilerplate)
    rpt_txt = secs_new.get("related_party") or ""
    if not rpt_txt:
        m_rpt = re.search(r"\brelated[- ]party\s+transactions?\b", latest_text, re.IGNORECASE)
        if m_rpt:
            rpt_txt = latest_text[m_rpt.start(): min(len(latest_text), m_rpt.start() + 8000)]
    principal_rpt_snips: list[str] = []
    matched_terms: set[str] = set()
    for sent in _split_sentences(rpt_txt, max_sentences=120):
        if _RPT_BOILERPLATE_PAT.search(sent):
            continue
        pm = _PRINCIPAL_RPT_PAT.search(sent)
        if pm and _RPT_ECONOMIC_CUE_PAT.search(sent):
            matched_terms.add(pm.group(0).lower())
            if len(principal_rpt_snips) < 3:
                principal_rpt_snips.append(sent)

    # 3. Anti-Activist Poison Pill / Acting-in-Concert Clauses
    pill_snips: list[str] = []
    for m in _POISON_PILL_PAT.finditer(latest_text):
        lo = max(0, m.start() - 80)
        hi = min(len(latest_text), m.end() + 140)
        win = latest_text[lo:hi]
        if _POISON_HYPO_PAT.search(win):
            continue
        pill_snips.append(f"...{win.strip()}...")
        if len(pill_snips) >= 2:
            break

    # 4. SEC Item 408(a) Rule 10b5-1 Trading Arrangement Adoptions / Terminations
    item408_snips: list[str] = []
    adopted_cnt = 0
    terminated_cnt = 0
    modified_cnt = 0
    for sent in _split_sentences(latest_text, max_sentences=1200):
        if _ITEM408_PAT.search(sent):
            low = sent.lower()
            has_event = False
            if re.search(r"\badopt(?:ed|ion)\b", low):
                adopted_cnt += 1
                has_event = True
            if re.search(r"\bterminat(?:ed|ion)\b", low):
                terminated_cnt += 1
                has_event = True
            if re.search(r"\bmodif(?:ied|ication)\b", low):
                modified_cnt += 1
                has_event = True
            if has_event and len(item408_snips) < 3:
                item408_snips.append(sent)

    return {
        "available": True,
        "gunning_fog_latest": fog_latest,
        "gunning_fog_prior": fog_prior,
        "gunning_fog_delta": fog_delta,
        "length_bloat_pct": len_bloat,
        "xbrl_tag_count": xbrl_tag_count,
        "obfuscation_drift_flag": obfuscation_flag,
        "asc606_principal_agent": pa_res,
        "principal_rpt_flag": bool(principal_rpt_snips),
        "principal_rpt_terms": sorted(matched_terms),
        "principal_rpt_snippets": principal_rpt_snips,
        "poison_pill_flag": bool(pill_snips),
        "poison_pill_snippets": pill_snips,
        "item_408_flag": bool(terminated_cnt > 0 or modified_cnt > 0),
        "item_408_counts": {
            "adopted": adopted_cnt,
            "terminated": terminated_cnt,
            "modified": modified_cnt,
        },
        "item_408_snippets": item408_snips,
    }


_CUST_PCT_PAT1 = re.compile(
    r"\b(?:largest|single|one|two|three|individual|direct|major|primary|key)?\s*"
    r"(?:customer|distributor|partner|reseller)s?(?:\s+[a-z0-9])?\b[^%]{0,90}?"
    r"\b(?:accounted\s+for|represented|comprised|generated|exceeded)\s+(?:approximately\s+|approx\.?\s+)?(\d{1,2}(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)
_CUST_PCT_PAT2 = re.compile(
    r"\b(\d{1,2}(?:\.\d+)?)\s*%\s+of\s+(?:our\s+)?(?:total\s+)?(?:net\s+)?(?:revenue|revenues|sales|accounts\s+receivable)\b",
    re.IGNORECASE,
)
_CUST_SUBJECT_PAT = re.compile(
    r"(?:\b(?:largest|single|one|two|three|top|individual|direct|end|major|primary|key)\s+(?:customer|distributor|partner|reseller|buyer|client)s?\b|"
    r"\bcustomer\s+[a-z0-9]\b|"
    r"\b(?:customer|distributor|partner|reseller)s?\s+(?:that\s+)?(?:accounted\s+for|represented|comprised|generated|exceeded|made\s+up)\b|"
    r"\b(?:one|two|three)\s+entit(?:y|ies)\b|"
    r"\bconcentration\s+of\s+(?:credit\s+risk|revenue|accounts\s+receivable)\b)",
    re.IGNORECASE,
)
_CUST_HYPO_PAT = re.compile(r"\b(?:could\s+account|may\s+represent|might\s+account|would\s+adversely)\b", re.IGNORECASE)
_CUST_NEG_PAT = re.compile(
    r"\b(?:no\s+(?:single|individual|one|external|commercial)?\s*customer|"
    r"none\s+of\s+our\s+customers|did\s+not\s+have\s+any\s+(?:single\s+|individual\s+)?customer|"
    r"no\s+customer\s+(?:accounted|represented|exceeded|comprised)|"
    r"less\s+than\s+10\s*%\s+of|below\s+10\s*%\s+of)\b",
    re.IGNORECASE,
)

_GEO_CHINA_TERM_RE = re.compile(r"\b(?:greater\s+china|china|prc|taiwan)\b", re.IGNORECASE)
_GEO_RIVAL_CLAUSE_RE = re.compile(
    r"\b(?:europe|emea|americas|latin\s+america|middle\s+east|united\s+states|japan|international\s+operations)\b",
    re.IGNORECASE,
)
_GEO_CHINA_PCT_RE = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*%")
_GEO_TABULAR_HDR_RE = re.compile(r"\b(?:20\d\d\s+change\s+20\d\d|change\s+20\d\d\s+change)\b", re.IGNORECASE)
_GEO_TABULAR_GROWTH_RE = re.compile(r"\d{1,3}(?:,\d{3})+\s+\(?\d{1,2}(?:\.\d+)?\)?\s*%")
_GEO_GROWTH_VERB_RE = re.compile(
    r"\b(?:increas(?:ed|ing)|decreas(?:ed|ing)|grew|grow(?:th|ing)?|declin(?:ed|ing)|"
    r"rose|fell|up|down|change[ds]?|higher|lower)\b",
    re.IGNORECASE,
)
_GEO_SHARE_CUE_RE = re.compile(
    r"(?:%\s+of\s+(?:our\s+|total\s+|consolidated\s+|net\s+)?(?:revenue|revenues|sales|supply|production|"
    r"manufacturing|cost|purchases|orders)|accounted\s+for|represented|representing|comprised|"
    r"derived\s+from|generated\s+(?:in|from)|attributable\s+to|sourced\s+from|"
    r"manufactured\s+in|assembled\s+in|located\s+in|\bfrom\s+(?:greater\s+)?(?:china|prc|taiwan)\b)",
    re.IGNORECASE,
)
_GEO_ATTRIB_US_PAT = re.compile(
    r"\battributed\s+to\s+end\s+customers\s+based\s+in\s+the\s+united\s+states\b|\bend\s+customers\s+based\s+in\s+the\s+u\.?s\.?\b",
    re.IGNORECASE,
)


def _extract_china_pcts(sent: str) -> list[float]:
    """Extract percentages tightly associated with China/PRC/Taiwan exposure shares, excluding YoY growth changes."""
    if _GEO_TABULAR_HDR_RE.search(sent):
        return []
    vals: list[float] = []
    # Split multi-region breakdowns on conjunctions/semicolons so "21% from Europe and 12% from China" stays separated
    clauses = re.split(r";|\band\s+(?=\d{1,2}(?:\.\d+)?\s*%)|,\s*including\s+", sent, flags=re.IGNORECASE)
    for clause in clauses:
        if not _GEO_CHINA_TERM_RE.search(clause):
            continue
        if not (_GEO_SHARE_CUE_RE.search(clause) or _GEO_SHARE_CUE_RE.search(sent)):
            continue
        for tm in _GEO_CHINA_TERM_RE.finditer(clause):
            w_lo = max(0, tm.start() - 65)
            w_hi = min(len(clause), tm.end() + 75)
            win = clause[w_lo:w_hi]
            # If the narrow window starts with a rival region percentage ("21% from Europe and 12% from China"), trim after the rival region
            for pm in _GEO_CHINA_PCT_RE.finditer(win):
                pct_val = float(pm.group(1))
                if not (5.0 <= pct_val <= 99.9):
                    continue
                if _GEO_TABULAR_GROWTH_RE.search(win[max(0, pm.start() - 18): pm.end()]):
                    continue
                local_ctx = win[max(0, pm.start() - 35): min(len(win), pm.end() + 45)]
                if _GEO_GROWTH_VERB_RE.search(local_ctx) and not re.search(r"%\s+of\b", local_ctx, re.IGNORECASE):
                    continue
                between = (
                    win[pm.end(): tm.start() - w_lo]
                    if pm.end() <= (tm.start() - w_lo)
                    else win[tm.end() - w_lo: pm.start()]
                )
                if _GEO_RIVAL_CLAUSE_RE.search(between) and "outside the" not in between.lower():
                    continue
                vals.append(pct_val)
    return vals


def analyze_concentration_exposure(latest_text: str) -> dict:
    """Extract disclosed single-customer / AR concentration and China / Taiwan geopolitical revenue/supply exposure."""
    if not latest_text:
        return {"available": False, "reason": "Empty 10-K text."}

    customer_pcts: list[float] = []
    customer_snips: list[str] = []
    geo_pcts: list[float] = []
    geo_snips: list[str] = []

    for sent in _split_sentences(latest_text, max_sentences=1800):
        low = sent.lower()
        if any(k in low for k in ("customer", "distributor", "partner", "reseller", "concentration")):
            if not _CUST_HYPO_PAT.search(low) and not _CUST_NEG_PAT.search(low) and _CUST_SUBJECT_PAT.search(sent):
                sent_cust = re.sub(
                    r"\bcustomer\s+(?:support|service|acquisition|care|deposits|satisfaction)\b[^.;,]*",
                    " ",
                    sent,
                    flags=re.IGNORECASE,
                )
                hits1 = [float(x) for x in _CUST_PCT_PAT1.findall(sent_cust) if 5.0 <= float(x) <= 99.9]
                hits2 = [float(x) for x in _CUST_PCT_PAT2.findall(sent_cust) if 5.0 <= float(x) <= 99.9]
                vals = hits1 + hits2
                if vals:
                    customer_pcts.extend(vals)
                    if len(customer_snips) < 3 and sent not in customer_snips:
                        customer_snips.append(sent)
        if _GEO_CHINA_TERM_RE.search(sent) and any(
            u in low for u in ("revenue", "sales", "supplier", "manufactur", "assembl", "foundry", "facility", "market")
        ) and not _GEO_ATTRIB_US_PAT.search(low):
            g_vals = _extract_china_pcts(sent)
            if g_vals:
                geo_pcts.extend(g_vals)
                if len(geo_snips) < 2 and sent not in geo_snips:
                    geo_snips.append(sent)

    max_cust = max(customer_pcts) if customer_pcts else None
    max_china = max(geo_pcts) if geo_pcts else None
    cust_flag = bool(max_cust is not None and max_cust >= 15.0)
    china_flag = bool(max_china is not None and max_china >= 15.0)

    return {
        "available": bool(customer_pcts or geo_pcts),
        "max_single_customer_pct": max_cust,
        "customer_snippets": customer_snips,
        "single_customer_risk_flag": cust_flag,
        "china_max_pct": max_china,
        "geo_snippets": geo_snips,
        "china_exposure_flag": china_flag,
    }
