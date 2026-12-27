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


def _extract_matching_sentences(text: str, pattern: re.Pattern[str], limit: int = 5) -> list[str]:
    hits: list[str] = []
    for sent in _split_sentences(text, max_sentences=320):
        if pattern.search(sent):
            hits.append(sent)
            if len(hits) >= limit:
                break
    return hits


def analyze_management_commentary(
    release_exhibits: list[dict],
    transcript_path: str | None,
    core_snapshot: dict,
) -> dict:
    """Extract 8-K Item 2.02 Exhibit 99.x and optional transcript excerpts, paired with XBRL reality checks."""
    sources: list[str] = []
    combined_chunks: list[str] = []

    for ex in release_exhibits or []:
        cleaned = html_to_clean_text(ex.get("raw_html") or "")
        if cleaned:
            fdate = ex.get("filing_date") or "N/A"
            fname = ex.get("filename") or "ex99"
            sources.append(f"SEC 8-K Item 2.02 Exhibit ({fname}, filed {fdate})")
            combined_chunks.append(cleaned[:90000])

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
            "qa_excerpts": [],
            "reality_cross_checks": [],
            "reason": "No 8-K Item 2.02 earnings release exhibits or local --transcript file available.",
        }

    merged = " ".join(combined_chunks)
    non_gaap_hits = _extract_matching_sentences(merged, _NON_GAAP_PAT, limit=6)
    guidance_hits = _extract_matching_sentences(merged, _GUIDANCE_PAT, limit=6)
    qa_hits = _extract_matching_sentences(merged, _QA_TENSION_PAT, limit=5) if transcript_provided else []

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
    inv_fg = (core_snapshot.get("modern_inv_fg_yoy"))

    checks: list[str] = []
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
        "qa_excerpts": qa_hits,
        "reality_cross_checks": checks,
    }
