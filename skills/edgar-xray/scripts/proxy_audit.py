"""Zero-dependency DEF 14A Proxy Statement governance, insider pledging, and Non-GAAP incentive auditor."""

from __future__ import annotations

import re

from filing_diff import _split_sentences, html_to_clean_text
from table_parser import extract_sct_ceo_comp


_PLEDGE_MENTION_RE = re.compile(
    r"\b(?:pledg(?:e|ed|es|ing)|margin\s+loan|margin\s+account|collateral\s+for\s+(?:a\s+)?loan)\b",
    re.IGNORECASE,
)
_PLEDGE_PROHIBIT_RE = re.compile(
    r"\b(?:prohibit(?:s|ed|ing|ion|ions)?|do(?:es)?\s+not\s+permit|forbid(?:s|den)?|not\s+permitted|"
    r"may\s+not(?:\s+be)?|cannot(?:\s+be)?|must\s+not(?:\s+be)?|shall\s+not(?:\s+be)?|"
    r"barred\s+from|restricted\s+from|ban\s+on\s+pledging|not\s+allowed\s+to\s+pledge|"
    r"none\s+of\s+(?:the\s+|such\s+|these\s+|our\s+)?(?:directors|executive|officers|shares|stock|"
    r"common\s+stock|units|securities|individuals|persons|beneficial\s+owners|named\s+executive)|"
    r"no\s+shares\s+(?:are|were|have\s+been)\s+pledged|zero\s+shares\s+(?:are|were|have\s+been)\s+pledged|"
    r"no\s+(?:director|executive\s+officer)\s+(?:has|have)\s+pledged|against\s+pledging|"
    r"neither\s+.{0,40}\s+nor\s+.{0,40}\s+(?:has|have)\s+pledged|not\s+(?:been\s+)?pledged)\b",
    re.IGNORECASE,
)
_PLEDGE_CONFIRMED_RE = re.compile(
    r"\b(?:has\s+pledged|have\s+pledged|shares\s+(?:are\s+)?pledged|pledged\s+as\s+collateral)\b",
    re.IGNORECASE,
)
_PLEDGE_POLICY_ALLOW_RE = re.compile(
    r"(?:\bmay\s+pledge\b|\bpledging\s+policy\b.{0,120}?(?:limit\s+of|upon\s+approval|approved\s+in\s+advance)|\bupon\s+approval.{0,120}?\bpledge\b)",
    re.IGNORECASE,
)
_DUAL_CLASS_RE = re.compile(
    r"(?:\b(?:ten|10|20|five|5)\s+votes\s+per\s+share\b|\bsuper-?voting\b|"
    r"\bclass\s+[bc]\s+common\s+stock\b.{0,100}?\bvotes\s+per\s+share\b)",
    re.IGNORECASE,
)
_STAGGERED_BOARD_RE = re.compile(
    r"\b(?:classified\s+(?:board|into\s+three\s+classes)|staggered\s+(?:board|terms)|"
    r"divided\s+into\s+three\s+classes|three[- ]year\s+staggered\s+terms)\b",
    re.IGNORECASE,
)
_STAGGERED_DENY_RE = re.compile(
    r"\b(?:declassif(?:y|ied)|eliminat(?:e|ed|ing)\s+(?:our\s+|the\s+)?(?:classified|staggered)\s+board|"
    r"no\s+longer\s+(?:classified|staggered)|do(?:es)?\s+not\s+have\s+a\s+(?:classified|staggered)\s+board)\b",
    re.IGNORECASE,
)
_TAX_GROSSUP_RE = re.compile(
    r"\b(?:280g|golden\s+parachute|excise\s+tax)\b.{0,90}?\bgross-?up",
    re.IGNORECASE,
)
_TAX_GROSSUP_DENY_RE = re.compile(
    r"\b(?:no\s+(?:280g|golden\s+parachute|excise\s+tax)?\s*gross-?ups?|do(?:es)?\s+not\s+provide.{0,60}gross-?ups?|"
    r"eliminated.{0,40}gross-?ups?|without\s+(?:any\s+)?(?:tax\s+)?gross-?ups?)\b",
    re.IGNORECASE,
)
_NONGAAP_BONUS_RE = re.compile(
    r"\b(?:adjusted\s+ebitda|non-?gaap\s+operating\s+income|non-?gaap\s+eps|non-?gaap\s+diluted\s+eps|"
    r"adjusted\s+free\s+cash\s+flow|adjusted\s+net\s+income|non-?gaap\s+gross\s+margin)\b",
    re.IGNORECASE,
)
_INCENTIVE_CTX_RE = re.compile(
    r"\b(?:bonus|incentive|psu|performance[- ]based|annual\s+cash|short-term\s+incentive|target\s+payout|compensation)\b",
    re.IGNORECASE,
)
_SAY_ON_PAY_RE = re.compile(
    r"\bsay-on-pay\b.{0,140}?(\d{1,2}(?:\.\d+)?|100)\s*%|\b(\d{1,2}(?:\.\d+)?|100)\s*%.{0,80}?\bsay-on-pay\b|"
    r"\badvisory\s+vote\s+on\s+(?:named\s+)?executive\s+compensation\b.{0,120}?(\d{1,2}(?:\.\d+)?|100)\s*%",
    re.IGNORECASE,
)
_PAY_RATIO_RE = re.compile(
    r"(?:pay\s+ratio|annual\s+total\s+compensation\s+of\s+our\s+(?:chief\s+executive\s+officer|ceo)).{0,160}?\b(\d{1,6}(?:,\d{3})?)\s*(?:to|:)\s*1\b",
    re.IGNORECASE,
)
_PROXY_RPT_HDR_RE = re.compile(
    r"(?:certain\s+relationships\s+and\s+related\s+(?:person|party)\s+transactions|"
    r"related\s+(?:person|party)\s+transactions)\b",
    re.IGNORECASE,
)
_PROXY_PRINCIPAL_RE = re.compile(
    r"\b(?:chief\s+executive|ceo|cfo|president|founder|chairman|spouse|brother|sister|"
    r"family\s+member|controlling\s+stockholder|majority\s+stockholder|owned\s+by|affiliated\s+with)\b",
    re.IGNORECASE,
)
_PROXY_RPT_STOP_RE = re.compile(
    r"(?:\bcompensation\s+discussion\s+and\s+analysis\b|\bexecutive\s+compensation\b|"
    r"\baudit\s+committee\s+report\b|\bproposal\s+(?:no\.?\s*)?\d+\b|\bbeneficial\s+ownership\s+of\b)",
    re.IGNORECASE,
)
_PROXY_XREF_PRE_RE = re.compile(
    r"(?:\b(?:see|described\s+in|discussed\s+in|refer\s+to|section\s+titled|under\s+the\s+heading)\s*$|"
    r"(?:note\s+\d+\s*[—–-]\s*|item\s+8[.,]?\s*note\s+\d+[—–\s-]*|form\s+10-k\b.{0,45})$)",
    re.IGNORECASE,
)
_PROXY_ECONOMIC_CUE_RE = re.compile(
    r"(?:\$\s?\d|\b(?:lease[ds]?|sublease|loan(?:ed|s)?\s+(?:to|from|by)|purchase[ds]?\s+(?:from|of)|sold\s+to|"
    r"service\s+agreement|consulting\s+fee|royalt(?:y|ies)|paid\s+to|reimburs(?:ed|ement)|aircraft)\b)",
    re.IGNORECASE,
)
_PROXY_DOLLAR_TX_RE = re.compile(
    r"\$\s?\d[\d,.]*(?:\s*(?:million|billion|thousand))?\b.{0,120}\b(?:paid|incurred|reimburs|purchased|sold|leased|subleased|agreement|revenue|expense|fee)\b|"
    r"\b(?:paid|incurred|reimburs|purchased|sold|leased|subleased|recognized|fee)\b.{0,90}\$\s?\d",
    re.IGNORECASE,
)
_PROXY_RPT_NOISE_RE = re.compile(
    r"\b(?:no\s+related\s+(?:person|party)\s+transactions|written\s+policy|audit\s+committee\s+reviews|"
    r"director\s+independence|base\s+salary\s+of\s+\$1|total\s+shareholder\s+return|assumed\s+the\s+role|"
    r"assuming\s+the\s+role|pledg(?:e|ed|es|ing)|collateral\s+for\s+a\s+loan|not\s+exceed\s+\$120,000|"
    r"item\s+404\s+threshold)\b",
    re.IGNORECASE,
)


def analyze_proxy_statement(
    raw_html: str,
    filing_meta: dict | None = None,
    annual_records: list[dict] | None = None,
) -> dict:
    """Analyze latest DEF 14A HTML for share pledging, entrenchment, Non-GAAP bonuses, SCT CEO pay, and Item 404 RPT."""
    if not raw_html:
        return {"available": False, "reason": "Empty DEF 14A document."}

    clean_text = html_to_clean_text(raw_html)
    if len(clean_text) < 40:
        return {"available": False, "reason": "DEF 14A normalized prose too short."}

    sents = _split_sentences(clean_text, max_sentences=3500)

    confirmed_pledge_snips: list[str] = []
    policy_pledge_snips: list[str] = []
    dual_class_flag = False
    staggered_board_flag = False
    tax_gross_up_flag = False
    nongaap_metrics_map: dict[str, str] = {}
    say_on_pay_vals: list[float] = []
    ceo_pay_ratio: int | None = None

    for sent in sents:
        low = sent.lower()
        # 1. Share Pledging (Confirmed Active vs Conditional Policy Allowance vs Prohibition)
        if _PLEDGE_MENTION_RE.search(sent) and any(k in low for k in ("shares", "stock", "securities", "collateral")):
            if not _PLEDGE_PROHIBIT_RE.search(sent):
                if _PLEDGE_CONFIRMED_RE.search(sent) and len(confirmed_pledge_snips) < 2:
                    confirmed_pledge_snips.append(sent)
                elif _PLEDGE_POLICY_ALLOW_RE.search(sent) and len(policy_pledge_snips) < 2:
                    policy_pledge_snips.append(sent)

        # 2. Governance Entrenchment
        if _DUAL_CLASS_RE.search(sent):
            dual_class_flag = True
        if _STAGGERED_BOARD_RE.search(sent) and not _STAGGERED_DENY_RE.search(sent):
            staggered_board_flag = True
        if _TAX_GROSSUP_RE.search(sent) and not _TAX_GROSSUP_DENY_RE.search(sent):
            tax_gross_up_flag = True

        # 3. Non-GAAP Executive Bonus Alignment
        if _INCENTIVE_CTX_RE.search(sent):
            for gm in _NONGAAP_BONUS_RE.findall(sent):
                cleaned_m = re.sub(r"\s+", " ", gm.strip())
                key_m = cleaned_m.lower()
                if key_m not in nongaap_metrics_map:
                    nongaap_metrics_map[key_m] = cleaned_m

        # 4. Say-on-Pay %
        if "say-on-pay" in low or "advisory vote on" in low:
            for m in _SAY_ON_PAY_RE.finditer(sent):
                for grp in m.groups():
                    if grp is not None:
                        val = float(grp)
                        if 10.0 <= val <= 100.0:
                            say_on_pay_vals.append(val)

        # 5. CEO Pay Ratio
        if ceo_pay_ratio is None:
            pr_m = _PAY_RATIO_RE.search(sent)
            if pr_m:
                try:
                    ratio_num = int(pr_m.group(1).replace(",", ""))
                    if 1 <= ratio_num <= 200000:
                        ceo_pay_ratio = ratio_num
                except ValueError:
                    pass

    # 6. Item 404 Related-Party Section Extraction (scan all valid sections; skip ToC/cross-refs; stop at CD&A/Proposals)
    rpt_snips: list[str] = []
    seen_rpt: set[str] = set()
    cand_positions: list[int] = []
    for hm in _PROXY_RPT_HDR_RE.finditer(clean_text):
        tail_chunk = clean_text[hm.end(): min(len(clean_text), hm.end() + 80)]
        pre_chunk = clean_text[max(0, hm.start() - 55): hm.start()]
        if re.match(r"^\s*\.{2,}|\s+\d{1,3}\b", tail_chunk):
            continue
        if _PROXY_XREF_PRE_RE.search(pre_chunk):
            continue
        cand_positions.append(hm.start())
    for pos in cand_positions:
        if len(rpt_snips) >= 3:
            break
        rpt_slice = clean_text[pos: min(len(clean_text), pos + 30000)]
        if len(rpt_slice) > 220:
            m_stop = _PROXY_RPT_STOP_RE.search(rpt_slice[200:])
            if m_stop:
                rpt_slice = rpt_slice[: 200 + m_stop.start()]
        slice_has_affiliate_ctx = bool(
            re.search(
                r"\b(?:controlling\s+(?:stockholder|shareholder)|wholly\s+owned\s+subsidiary\s+of|"
                r"related\s+(?:person|party)\s+transactions|affiliated\s+with)\b",
                rpt_slice[:8000],
                re.IGNORECASE,
            )
        )
        for sent in _split_sentences(rpt_slice, max_sentences=240):
            if _PROXY_RPT_NOISE_RE.search(sent):
                continue
            has_principal = bool(_PROXY_PRINCIPAL_RE.search(sent))
            has_econ = bool(_PROXY_ECONOMIC_CUE_RE.search(sent))
            has_dollar_tx = bool(_PROXY_DOLLAR_TX_RE.search(sent))
            if (has_principal and has_econ) or (slice_has_affiliate_ctx and has_dollar_tx):
                norm_s = sent.strip().lower()
                if norm_s not in seen_rpt:
                    seen_rpt.add(norm_s)
                    rpt_snips.append(sent)
                if len(rpt_snips) >= 3:
                    break

    sop_pct = say_on_pay_vals[0] if say_on_pay_vals else None
    sop_dissent_flag = bool(sop_pct is not None and sop_pct < 75.0)
    entrenchment_flags: list[str] = []
    if dual_class_flag:
        entrenchment_flags.append("Dual-Class / Super-Voting Equity Structure")
    if staggered_board_flag:
        entrenchment_flags.append("Classified / Staggered Board Structure")
    if tax_gross_up_flag:
        entrenchment_flags.append("Active Excise Tax / Parachute Gross-Up Provisions")

    pledging_status = (
        "CONFIRMED_ACTIVE"
        if confirmed_pledge_snips
        else ("PERMITTED_BY_POLICY" if policy_pledge_snips else "PROHIBITED_OR_NONE")
    )
    all_pledge_snips = (confirmed_pledge_snips + policy_pledge_snips)[:2]

    governance_flags: list[str] = []
    if confirmed_pledge_snips:
        governance_flags.append("Confirmed Active Insider Share Pledging Disclosed in DEF 14A")
    elif policy_pledge_snips:
        governance_flags.append("Conditional Insider Share Pledging Permitted by DEF 14A Policy")
    if entrenchment_flags:
        governance_flags.extend(entrenchment_flags)
    if sop_dissent_flag:
        governance_flags.append(f"Low Say-on-Pay Shareholder Support ({sop_pct:.1f}% < 75%)")
    nongaap_list = sorted(nongaap_metrics_map.values(), key=str.lower)
    if nongaap_list:
        governance_flags.append(f"Non-GAAP Executive Incentive Alignment ({', '.join(nongaap_list[:4])})")
    if rpt_snips:
        governance_flags.append("Principal Item 404 Related-Party Transaction(s) Disclosed in DEF 14A")

    sct_ceo_comp = extract_sct_ceo_comp(raw_html, annual_records=annual_records)
    if sct_ceo_comp.get("pay_performance_divergence_flag") and sct_ceo_comp.get("pay_divergence_note"):
        governance_flags.append(sct_ceo_comp["pay_divergence_note"])

    return {
        "available": True,
        "filing_date": (filing_meta or {}).get("filing_date"),
        "accession": (filing_meta or {}).get("accession"),
        "pledging_status": pledging_status,
        "share_pledging_flag": bool(all_pledge_snips),
        "share_pledging_snippets": all_pledge_snips,
        "dual_class_flag": dual_class_flag,
        "staggered_board_flag": staggered_board_flag,
        "tax_gross_up_flag": tax_gross_up_flag,
        "entrenchment_flags": entrenchment_flags,
        "nongaap_bonus_metrics": nongaap_list,
        "nongaap_bonus_flag": bool(nongaap_list),
        "say_on_pay_approval_pct": sop_pct,
        "say_on_pay_dissent_flag": sop_dissent_flag,
        "ceo_pay_ratio": ceo_pay_ratio,
        "sct_ceo_comp": sct_ceo_comp,
        "proxy_rpt_flag": bool(rpt_snips),
        "proxy_rpt_snippets": rpt_snips,
        "governance_risk_flags": governance_flags,
    }
