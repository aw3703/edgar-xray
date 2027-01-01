"""Two-stage Frontier-Model Forensic Interrogation Dossier builder with Blind Mode and Atomic Provenance IDs."""

from __future__ import annotations

import json
import os
import re
import urllib.request


DEFAULT_INTERROGATION_MODEL = "gpt-6.3-astra"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

SYSTEM_INTERROGATION_PROMPT = (
    "You are an institutional forensic accounting and equity research cross-examiner. "
    "Analyze the provided SEC EDGAR Interrogation Dossier strictly along the 7-Axis Protocol: "
    "(1) Management Spin vs Audited Reality (including Multi-Quarter Non-GAAP Persistence), "
    "(2) YoY 10-K Footnote, Auditor CAM & Exhibit 21 Additions/Deletions, "
    "(3) Revenue Quality, ASC 606 Principal-vs-Agent & Working Capital / Workforce Divergence, "
    "(4) Non-GAAP/SBC/Intangible-Capital/M&A Distortions, "
    "(5) Related-Party (Principal vs Non-Principal), Anti-Activist Governance & Discretionary Form 4 × Attention, "
    "(6) Sector Stress, Disclosure Fog & Real-Option Break-Even Feasibility, "
    "and (7) Mandatory Steelman / Disconfirming Evidence. "
    "Every claim MUST cite exact atomic evidence IDs (`[E#]`, `[D#]`, `[M#]`) from the dossier. "
    "If the dossier is anonymized (`[TARGET_CO]` / `[TARGET_TICKER]`), do NOT attempt to guess or unmask the company name from memory; reason exclusively from the supplied accounting, footnote, and governance evidence. "
    "Never accuse an issuer of criminal fraud or misconduct; frame findings objectively as accounting-quality divergences and diligence hypotheses."
)

SECTION_D_PROMPT = (
    "## D. Frontier-Model Interrogation Prompt (7-Axis Atomic & Anti-Memorization Protocol)\n"
    "Cross-examine Sections A (`[E#]`), B (`[D#]`), and C (`[M#]`) above using these strict rules:\n"
    "- **Rule 1 (Atomic Provenance Citations Only)**: Every analytical claim MUST cite exact atomic IDs (`[E#]`, `[D#]`, `[M#]`) alongside exact figures, dates, or verbatim quotes. Uncited assertions are invalid.\n"
    "- **Rule 2 (Zero-Defamation)**: Frame anomalies objectively as accounting divergences, disclosure shifts, governance risks, or valuation hurdles — never assert unproved fraud.\n"
    "- **Rule 3 (Anti-Memorization Blind Discipline)**: When identifiers are redacted (`[TARGET_CO]`, `[TARGET_TICKER]`, `[TARGET_CIK]`), DO NOT guess the company identity or import outside memories; evaluate purely on the dossier evidence.\n"
    "- **Axes 1–7**:\n"
    "  1. Reconcile 8-K Item 2.02 Non-GAAP persistence & Transcript spin (`[M#]`) against GAAP Net Income, FCF-after-SBC, and Intangible-Adjusted ROIC (`[E#]`).\n"
    "  2. Audit 2-year 10-K footnote churn, Auditor CAM shifts / Predecessor Re-Audits, Exhibit 21 offshore/subsidiary sprawl, and Disclosure Fog/Bloat (`[D#]`, `[E#]`).\n"
    "  3. Test revenue & growth durability (Q4 share, DSO/DSI, ASC 606 Principal-vs-Agent risk, RPO, and Workforce Overbuilding vs Contraction Divergence).\n"
    "  4. Separate legitimate M&A, GAAP R&D/SG&A expensing (`B_int` / `RNOA_int`), and hypergrowth distortion from aggressive reserve release or SBC dilution.\n"
    "  5. Scrutinize Principal vs Non-Principal related-party loops, Anti-Activist poison pills, SEC Item 408(a) plan adoptions/terminations, and Discretionary (Non-10b5-1) Form 4 selling during retail attention spikes.\n"
    "  6. Stress-test the vertical sector metrics and whether the Embedded Real-Option Break-Even Hurdle Matrix is plausible.\n"
    "  7. **Steelman Counter-Thesis**: Cite exact `[E#]`/`[D#]`/`[M#]` IDs for at least 2 concrete, data-backed reasons why the bearish signals could be benign, conservative under intangible-capital rules, or already priced in."
)

_SINGLE_LEGAL_SUFFIX_RE = re.compile(
    r"(?:,\s*|\s+)(?:incorporated|inc|corporation|corp|limited|ltd|plc|llc|llp|lp|"
    r"company|co|holdings|holding|group|n\.v|nv|s\.a|sa|a\.g|ag|s\.e|se|ab|oyj|kgaa)\.?$",
    re.IGNORECASE,
)


def _strip_legal_suffixes(name: str) -> str:
    """Iteratively strip trailing corporate legal suffixes without nested regex quantifiers."""
    cur = name.strip()
    for _ in range(8):
        updated = _SINGLE_LEGAL_SUFFIX_RE.sub("", cur).strip(" ,.-")
        if updated == cur:
            break
        cur = updated
    return cur

_GENERIC_INDUSTRY_NOUNS = {
    "networks",
    "network",
    "technologies",
    "technology",
    "systems",
    "system",
    "solutions",
    "services",
    "semiconductors",
    "semiconductor",
    "computer",
    "computers",
    "devices",
    "industries",
    "industrial",
    "entertainment",
    "financial",
    "pharmaceuticals",
    "therapeutics",
    "biosciences",
    "robotics",
    "software",
    "cloud",
    "outdoor",
    "brands",
    "motors",
    "stores",
    "retail",
    "labs",
    "laboratories",
    "international",
    "worldwide",
    "americas",
    "electronics",
    "communications",
}


def _money_s(v: float | None) -> str:
    if v is None:
        return "N/A"
    s = "-" if v < 0 else ""
    av = abs(v)
    if av >= 1e9:
        return f"{s}${av / 1e9:.2f}B"
    if av >= 1e6:
        return f"{s}${av / 1e6:.2f}M"
    return f"{s}${av:,.0f}"


def _pct_s(v: float | None, digits: int = 1) -> str:
    return "N/A" if v is None else f"{v * 100:.{digits}f}%"


def _mult_s(v: float | None, digits: int = 1) -> str:
    return "N/A" if v is None else f"{v:.{digits}f}x"


def _ps_s(v: float | None) -> str:
    if v is None:
        return "N/A"
    s = "-" if v < 0 else ""
    return f"{s}${abs(v):,.2f}"


def _ps_sh_s(v: float | None) -> str:
    return "N/A" if v is None else f"{_ps_s(v)}/sh"


def _flex_phrase_regex(phrase: str) -> str:
    """Turn a multi-word company or person string into a flexible punctuation/whitespace word-boundary regex."""
    tokens = [re.escape(tok) for tok in re.split(r"[\s,./&\"“”'’`-]+", phrase.strip()) if tok]
    if not tokens:
        return ""
    sep = r"[\s,./&\"“”'’`-]+"
    return r"(?<![A-Za-z0-9])" + sep.join(tokens) + r"(?![A-Za-z0-9])"


def build_blind_redaction_map(payload: dict) -> dict:
    """Build deterministic entity-redaction patterns and reverse legend for anti-memorization blind mode."""
    core = payload.get("core") or {}
    pro = payload.get("pro") or {}
    m = core.get("metadata") or {}
    f4 = pro.get("form4_insiders") or {}

    ticker = (m.get("ticker") or "").strip()
    name = (m.get("name") or "").strip()
    cik10 = (m.get("cik10") or "").strip()
    cik_int = str(m.get("cik_int") or "").strip()

    rules: list[dict] = []
    seen_rules: set[tuple[str, bool, str]] = set()
    legend: dict[str, str] = {}

    def _add_rule(regex: str, ignore_case: bool, replacement: str, priority: int) -> None:
        if not regex:
            return
        key = (regex, bool(ignore_case), replacement)
        if key not in seen_rules:
            seen_rules.add(key)
            rules.append(
                {
                    "regex": regex,
                    "ignore_case": bool(ignore_case),
                    "replacement": replacement,
                    "priority": priority,
                }
            )

    if name:
        legend["[TARGET_CO]"] = name
        # Strip SEC trailing state/exchange noise such as "/DE" or "/NV"
        base_name = re.sub(r"/[A-Z]{2,3}$", "", name).strip()
        stem = _strip_legal_suffixes(base_name)

        variants: list[str] = [name, base_name]
        if stem:
            variants.append(stem)
            words = [w for w in re.split(r"[\s,./&-]+", stem) if w]
            # Strip trailing generic industry descriptor (e.g. "Palo Alto Networks" -> "Palo Alto")
            if len(words) >= 2 and words[-1].lower() in _GENERIC_INDUSTRY_NOUNS:
                shorter = " ".join(words[:-1]).strip()
                if len(words) - 1 >= 2 or len(shorter) >= 7:
                    variants.append(shorter)
            joined = re.sub(r"[^A-Za-z0-9]", "", stem).lower()
            if len(joined) >= 6:
                _add_rule(
                    rf"(?i)\b(?:https?://)?(?:www\.)?[A-Za-z0-9.-]*{re.escape(joined)}[A-Za-z0-9.-]*(?:\.[A-Za-z]{{2,6}})(?:/[^\s)>\]]*)?",
                    False,
                    "[TARGET_DOMAIN]",
                    len(joined) + 40,
                )

        for var in sorted(set(v.strip() for v in variants if v and v.strip()), key=len, reverse=True):
            toks = [t for t in re.split(r"[\s,./&-]+", var) if t]
            if len(toks) == 1 and len(toks[0]) < 4:
                continue
            pat = _flex_phrase_regex(var)
            if not pat:
                continue
            if len(toks) >= 2 or len(toks[0]) >= 7:
                _add_rule(pat, True, "[TARGET_CO]", len(var) + 20)
            else:
                # Short 1-word stem (4-6 chars): match Title Case or ALL CAPS only so lowercase prose stays intact
                cap = toks[0].capitalize()
                up = toks[0].upper()
                cs_pat = rf"(?<![A-Za-z0-9])(?:{re.escape(cap)}|{re.escape(up)})(?![A-Za-z0-9])"
                _add_rule(cs_pat, False, "[TARGET_CO]", len(var) + 15)

    # Short-ticker guardrail: NEVER globally regex-mask 1-char tickers (e.g. 'O'); header handles them explicitly.
    if ticker:
        legend["[TARGET_TICKER]"] = ticker
        if len(ticker) >= 2:
            _add_rule(
                rf"\b(?:NASDAQ|NYSE|AMEX)\s*:\s*{re.escape(ticker)}\b",
                True,
                "[EXCHANGE]: [TARGET_TICKER]",
                len(ticker) + 25,
            )
            _add_rule(rf"(?<![A-Za-z0-9]){re.escape(ticker)}(?![A-Za-z0-9])", False, "[TARGET_TICKER]", len(ticker) + 10)

    if cik10:
        legend["[TARGET_CIK]"] = cik10
        _add_rule(rf"\b{re.escape(cik10)}-\d{{2}}-\d{{6}}\b", False, "[TARGET_CIK]-XX-XXXXXX", 30)
        _add_rule(rf"\b{re.escape(cik10)}\b", False, "[TARGET_CIK]", 25)
    if cik_int and len(cik_int) >= 5:
        _add_rule(rf"\b0*{re.escape(cik_int)}-\d{{2}}-\d{{6}}\b", False, "[TARGET_CIK]-XX-XXXXXX", 28)
        _add_rule(rf"\b{re.escape(cik_int)}\b", False, "[TARGET_CIK]", 22)

    insider_names: list[str] = []
    for raw_name in (
        list(f4.get("distinct_sellers") or [])
        + list(f4.get("distinct_buyers") or [])
        + list(f4.get("discretionary_sellers") or [])
        + list(f4.get("c_suite_sellers") or [])
    ):
        nm = str(raw_name or "").strip()
        if nm and nm not in insider_names and len(nm) >= 4:
            insider_names.append(nm)
    for tx in list(f4.get("top_sells") or []) + list(f4.get("top_buys") or []):
        nm = (tx.get("owner") or "").strip() if isinstance(tx, dict) else ""
        if nm and nm not in insider_names and len(nm) >= 4:
            insider_names.append(nm)

    # Also extract named executives / related persons from 8-K 5.02 and DEF 14A snippets so --blind-mode never leaks them
    a10k_pro = pro.get("filing_10k_audit") or {}
    pxy_pro = pro.get("proxy_audit") or {}
    exec_name_re = re.compile(
        r"([A-Z][a-z]+(?:\s*[\"“]\s*[A-Za-z]{1,8}\s*[\"”])?(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+)"
        r"(?=\s*,\s*(?:the\s+Company(?:\s*['’]\s*s)?|our)\s+(?:Chairman|Chief|President|Executive|Senior|Principal|Director|Vice))",
    )
    rpt_person_re = re.compile(
        r"(?:owned\s+by|controlled\s+by|affiliated\s+with|(?:our\s+)?(?:Chairman|Chief\s+Executive\s+Officer|CEO))\s+"
        r"([A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+)",
    )
    for ce in a10k_pro.get("cfo_cao_departures") or []:
        ex = (ce.get("excerpt") or "") if isinstance(ce, dict) else ""
        for nm in exec_name_re.findall(ex):
            clean_nm = re.sub(r"\s+", " ", nm).strip()
            if clean_nm and clean_nm not in insider_names and len(clean_nm) >= 6:
                insider_names.append(clean_nm)
    for sn in list(pxy_pro.get("proxy_rpt_snippets") or []) + list(pxy_pro.get("share_pledging_snippets") or []):
        for pat in (exec_name_re, rpt_person_re):
            for nm in pat.findall(sn):
                clean_nm = re.sub(r"\s+", " ", nm).strip()
                if clean_nm and clean_nm not in insider_names and len(clean_nm) >= 6:
                    insider_names.append(clean_nm)
    sct_ceo = (pxy_pro.get("sct_ceo_comp") or {}).get("ceo_name")
    if sct_ceo:
        clean_ceo = re.sub(r"\s+", " ", str(sct_ceo)).strip()
        if clean_ceo and clean_ceo not in insider_names and len(clean_ceo) >= 4:
            insider_names.append(clean_ceo)

    for idx, nm in enumerate(insider_names, start=1):
        tag = f"[INSIDER_{idx}]"
        legend[tag] = nm
        _add_rule(_flex_phrase_regex(nm), True, tag, len(nm) + 12)
        stripped_nick = re.sub(r'\s*["“]\s*[A-Za-z]{1,8}\s*["”]\s*', " ", nm).strip()
        if stripped_nick != nm and len(stripped_nick) >= 6:
            _add_rule(_flex_phrase_regex(stripped_nick), True, tag, len(stripped_nick) + 12)

    rules.sort(key=lambda r: r["priority"], reverse=True)
    return {
        "blind_mode": True,
        "legend": legend,
        "rules": rules,
    }


def apply_blind_mask(text: str, redaction_map: dict | None) -> str:
    """Apply entity and ticker redaction rules to dossier text when blind_mode is active."""
    if not text or not redaction_map or not redaction_map.get("blind_mode"):
        return text
    masked = text
    for rule in redaction_map.get("rules") or []:
        flags = re.IGNORECASE if rule.get("ignore_case") else 0
        masked = re.sub(rule["regex"], rule["replacement"], masked, flags=flags)
    return masked


def unmask_blind_text(text: str, redaction_map: dict | None, include_legend: bool = True) -> str:
    """Restore redacted tokens in an LLM audit response using the caller's redaction_map."""
    if not text or not redaction_map or not redaction_map.get("blind_mode"):
        return text
    legend = redaction_map.get("legend") or {}
    out = text
    # Restore longer tokens first so [TARGET_TICKER] isn't partially touched
    for placeholder in sorted(legend.keys(), key=len, reverse=True):
        out = out.replace(placeholder, legend[placeholder])
    if include_legend and legend:
        legend_lines = ["", "---", "### Post-Audit Identity Unmasking Legend"]
        for k, v in legend.items():
            legend_lines.append(f"- `{k}` -> `{v}`")
        out = out.rstrip() + "\n" + "\n".join(legend_lines)
    return out


def build_interrogation_dossier_with_map(
    payload: dict,
    diff_res: dict | None,
    commentary_res: dict | None,
    max_chars: int = 42000,
    blind_mode: bool = False,
) -> tuple[str, dict]:
    """Build a bounded Markdown Interrogation Dossier with Atomic Provenance IDs (`[E#]`, `[D#]`, `[M#]`)."""
    core = payload["core"]
    pro = payload["pro"]
    m = core["metadata"]
    val = core["valuation"]
    ref = (core.get("reformulated") or [{}])[-1]
    forensic = core.get("forensic") or {}
    quant = core.get("quant_diagnostics") or {}
    intang = core.get("intangible_capital") or {}
    dec = pro.get("dechow_f_score") or {}
    qs = pro.get("reserve_and_sustainability") or {}
    mod = pro.get("modern_earnings_management") or {}
    sec_sp = pro.get("sector_specialization") or {}
    ro = pro.get("real_options") or {}
    f4 = pro.get("form4_insiders") or {}
    attn = pro.get("attention_insider_signal") or {}
    a10k = pro.get("filing_10k_audit") or {}
    audit_sig = pro.get("audit_report_signals") or {}
    ex21_diff = pro.get("exhibit_21_diff") or {}
    disc_q = pro.get("disclosure_quality") or {}
    conc = pro.get("concentration_exposure") or {}
    pxy = pro.get("proxy_audit") or {}
    seg_dis = pro.get("segment_disaggregation") or {}
    qtraj = core.get("quarterly_trajectory") or {}
    dmw = core.get("debt_maturity_wall") or {}
    alt = pro.get("alt_data") or {}

    redaction_map = build_blind_redaction_map(payload) if blind_mode else {"blind_mode": False, "legend": {}, "rules": []}

    e_idx = 0
    d_idx = 0
    m_idx = 0

    def emit_e(line: str, indent: str = "- ") -> str:
        nonlocal e_idx
        e_idx += 1
        return f"{indent}`[E{e_idx}]` {line}"

    def emit_d(line: str, indent: str = "- ") -> str:
        nonlocal d_idx
        d_idx += 1
        return f"{indent}`[D{d_idx}]` {line}"

    def emit_m(line: str, indent: str = "- ") -> str:
        nonlocal m_idx
        m_idx += 1
        return f"{indent}`[M{m_idx}]` {line}"

    header_entity = "[TARGET_CO] ([TARGET_TICKER])" if blind_mode else f"{m['name']} ({m['ticker']})"
    header_cik = "[TARGET_CIK]" if blind_mode else m["cik10"]
    bs_err = float(ref.get("identity_bs_error") or 0.0)
    is_err = float(ref.get("identity_is_error") or 0.0)
    sec_a: list[str] = [
        f"# SEC EDGAR Forensic Interrogation Dossier: {header_entity}",
        f"- **CIK**: `{header_cik}` | **SIC**: `{m.get('sic') or 'N/A'}` ({m.get('sic_description') or 'N/A'}) | **Identity Audit**: `BS=${bs_err:.2f}`, `IS=${is_err:.2f}`",
    ]
    if core.get("as_of_date"):
        sec_a.append(f"- **Point-in-Time As-Of**: `{core['as_of_date']}` (strict zero-lookahead cutoff)")
    if blind_mode:
        sec_a.append("- **Audit Mode**: Blinded (identifiers anonymized; do not guess ticker; cite Atomic IDs `[E#]`, `[D#]`, `[M#]`)")

    sec_a.append("\n## A. Deterministic XBRL, Intangible Capital, Sector, Real-Options & Governance Digest")
    if val.get("available"):
        g_imp = _pct_s(val.get("g_implied"), 2)
        cons = val.get("street_consensus") or {}
        cons_str = (
            f" | Street Consensus `${cons['consensus_eps']:,.2f}/sh` (`{_mult_s(cons.get('consensus_pe'), 1)}` Fwd P/E, `{_pct_s(cons.get('consensus_vs_audited_ni_pct'))}` vs audited)"
            if cons.get("available")
            else ""
        )
        sec_a.append(
            emit_e(
                f"**Valuation**: Price `{_ps_s(val.get('price'))}` | MktCap `{_money_s(val.get('market_cap'))}` | `P/E = {_mult_s(val.get('p_e'), 1)}` | `V_no_growth = {_ps_sh_s(val.get('v_no_growth_per_share'))}` | `Spec% = {_pct_s(val.get('speculation_weight_pct'))}` | `g_implied = {g_imp}`{cons_str}"
            )
        )
    sec_a.append(
        emit_e(
            f"**Latest FY Operating Reformulation**: Rev `{_money_s(ref.get('revenue'))}` | OI `{_money_s(ref.get('oi'))}` | GAAP NI `{_money_s(ref.get('net_income'))}` | FCF `{_money_s(ref.get('fcf_cash'))}` | FCF After SBC `{_money_s(ref.get('fcf_after_sbc'))}` | NOA `{_money_s(ref.get('noa'))}` | CSE `{_money_s(ref.get('cse'))}`"
        )
    )
    if intang.get("available"):
        pb_int_s = f"{intang['p_b_int']:.2f}x" if intang.get("p_b_int") is not None else "N/A"
        sec_a.append(
            emit_e(
                f"**Intangible Capital Adjustment (5Y R&D + 30% SG&A Perpetual Inventory)**: Total `{_money_s(intang.get('total_intangible_capital'))}` (Knowledge `{_money_s(intang.get('knowledge_capital'))}`, Org `{_money_s(intang.get('organization_capital'))}`) | `B_int = {_money_s(intang.get('b_int'))}` | `P/B_int = {pb_int_s}` | `RNOA_int = {_pct_s(intang.get('rnoa_int'))}` vs GAAP RNOA `{_pct_s(ref.get('rnoa'))}`"
            )
        )
    if sec_sp.get("available"):
        met = sec_sp.get("metrics") or {}
        parts: list[str] = []
        for k, v in list(met.items())[:8]:
            if v is None:
                continue
            if k.endswith("_bps"):
                fv = f"{v:+.0f} bps"
            elif any(tok in k for tok in ("margin", "pct", "growth", "roe", "rotce", "yield", "payout", "skew")):
                fv = _pct_s(v)
            elif isinstance(v, float):
                fv = f"{v:.2f}"
            else:
                fv = str(v)
            parts.append(f"{k}={fv}")
        top_kv = ", ".join(parts)
        sec_a.append(emit_e(f"**Sector Model (`{sec_sp['sector_code']}`)**: {top_kv}"))
        for fl in sec_sp.get("sector_flags", []):
            sec_a.append(emit_e(f"Sector Flag: {fl}", indent="  - "))
    if ro.get("available"):
        sec_a.append(
            emit_e(
                f"**Embedded Real Options**: Core Floor `{_ps_sh_s(ro.get('core_floor_per_share'))}` ({ro.get('core_floor_basis', 'N/A')}) | Embedded Option `{_money_s(ro.get('embedded_option_total_usd'))}` (`{_pct_s(ro.get('embedded_option_pct_mktcap'))}` MktCap, `{ro.get('option_regime', 'N/A')}`)"
            )
        )
        if ro.get("hurdle_matrix"):
            h_base = next((h for h in ro["hurdle_matrix"] if h["horizon_years"] == 7 and h["exit_pe"] == 20.0), ro["hurdle_matrix"][0])
            mult_str = f" ({h_base['incremental_rev_vs_current']:.1f}x current Rev)" if h_base.get("incremental_rev_vs_current") else ""
            sec_a.append(
                emit_e(
                    f"Key Hurdle ({h_base['horizon_years']}Y @ {h_base['exit_pe']:.0f}x P/E, {h_base['net_margin']:.0%} NM): Needs `+{_money_s(h_base['required_incremental_rev_usd'])}` new Rev{mult_str} & `+{_money_s(h_base['required_incremental_ni_usd'])}` NI",
                    indent="  - ",
                )
            )

    pio = (quant.get("piotroski_f_score") or {}).get("score")
    bm = (forensic.get("beneish") or {}).get("m_score") if forensic.get("available") else None
    df_sc = dec.get("f_score") if dec.get("available") else None
    s_sc = (qs.get("s_score_analysis") or {}).get("s_score_numeric") if qs.get("available") else None
    xbrl_tags = disc_q.get("xbrl_tag_count")
    sec_a.append(
        emit_e(
            f"**Forensic Scorecard**: Piotroski `{pio if pio is not None else 'N/A'}/9` | Beneish M `{f'{bm:.2f}' if bm is not None else 'N/A'}` | Dechow F `{f'{df_sc:.2f}' if df_sc is not None else 'N/A'}` | S-Score `{f'{s_sc:.3f}' if s_sc is not None else 'N/A'}` | XBRL Silent Restatements `{len(core.get('restatement_diffs') or [])}` | XBRL Distinct Tags `{xbrl_tags if xbrl_tags is not None else 'N/A'}`"
        )
    )
    alerts = (
        (forensic.get("divergences") or [])
        + (mod.get("active_modern_flags") or [])
        + (quant.get("diagnostic_flags") or [])
    )
    for al in alerts[:14]:
        sec_a.append(emit_e(f"Alert: {al}", indent="  - "))
    aa = a10k.get("annual_filing_audit") or {}
    if aa.get("available"):
        sec_a.append(
            emit_e(
                f"**10-K Auditor & Complexity**: `{aa.get('auditor')}` | Acronyms `{((aa.get('complexity_acronyms') or {}).get('total_mentions')) or 0}`"
            )
        )
    if audit_sig.get("available"):
        sec_a.append(
            emit_e(
                f"**PCAOB CAM & Audit Report Signals**: Latest CAM Themes `{', '.join(audit_sig.get('cam_latest_themes') or []) or 'None'}` | New YoY CAMs `{', '.join(audit_sig.get('new_cam_themes') or []) or 'None'}` | New High-Risk CAM `{bool(audit_sig.get('new_high_risk_cam_flag'))}` | Predecessor Re-Audit `{bool(audit_sig.get('re_audit_flag'))}`"
            )
        )
    if ex21_diff.get("available"):
        delta_s = f"`{ex21_diff['delta_count']:+d}`" if ex21_diff.get("delta_count") is not None else "`N/A`"
        ex_lbl = "Exhibit 8.1 (20-F)" if "ex8" in str(ex21_diff.get("latest_filename") or "").lower() else "Exhibit 21"
        sec_a.append(
            emit_e(
                f"**{ex_lbl} Legal Entity Footprint**: Subsidiaries `{ex21_diff.get('latest_count', 0)}` (YoY {delta_s}) | Offshore/Conduit Entities `{ex21_diff.get('offshore_latest', 0)}` (`{_pct_s(ex21_diff.get('offshore_share_latest'))}`) | Entity Bloat Flag `{bool(ex21_diff.get('subsidiary_bloat_flag'))}`"
            )
        )
    if disc_q.get("available"):
        fog_s = f"{disc_q['gunning_fog_latest']:.1f}" if disc_q.get("gunning_fog_latest") is not None else "N/A"
        fog_d = f" ({disc_q['gunning_fog_delta']:+.1f} YoY)" if disc_q.get("gunning_fog_delta") is not None else ""
        pa_flag = bool((disc_q.get("asc606_principal_agent") or {}).get("detected"))
        sec_a.append(
            emit_e(
                f"**Disclosure Quality & Governance**: Fog `{fog_s}{fog_d}` | 10-K Bloat `{_pct_s(disc_q.get('length_bloat_pct'))}` | ASC 606 Principal-Agent `{pa_flag}` | Principal RPT `{bool(disc_q.get('principal_rpt_flag'))}` | Poison Pill `{bool(disc_q.get('poison_pill_flag'))}` | Item 408(a) 10b5-1 Flag `{bool(disc_q.get('item_408_flag'))}`"
            )
        )
    if dmw.get("available"):
        cov_s = f"{dmw['near_term_cash_coverage']:.2f}x" if dmw.get("near_term_cash_coverage") is not None else "N/A"
        sec_a.append(
            emit_e(
                f"**5Y Debt Maturity Wall (`{dmw.get('as_of_period_end')}`)**: Due <=12M `{_money_s(dmw.get('due_12m'))}` | Due <=24M `{_money_s(dmw.get('due_24m'))}` (`{_pct_s(dmw.get('pct_due_24m'))}` of sched.) | Cash Coverage `{cov_s}` | Wall Flag `{bool(dmw.get('maturity_wall_flag'))}`"
            )
        )
    if qtraj.get("available") and qtraj.get("quarters"):
        qlast = qtraj["quarters"][-1]
        dso_s = f"{qlast['dso_days']:.1f}d" if qlast.get("dso_days") is not None else "N/A"
        sec_a.append(
            emit_e(
                f"**Quarterly Inflection Trajectory ({qtraj.get('quarters_count')}Q, latest `{qlast.get('period_end')}`)**: Rev YoY `{_pct_s(qlast.get('rev_yoy'))}` | GM `{_pct_s(qlast.get('gm'))}` | DSO `{dso_s}` | Inflection Alerts `{'; '.join(qtraj.get('inflection_flags') or []) or 'None'}`"
            )
        )
    if conc.get("available"):
        c_s = f"{conc['max_single_customer_pct']:.1f}%" if conc.get("max_single_customer_pct") is not None else "N/A"
        ch_s = f"{conc['china_max_pct']:.1f}%" if conc.get("china_max_pct") is not None else "N/A"
        sec_a.append(
            emit_e(
                f"**Customer & Geo Concentration**: Max Customer `{c_s}` (`Flag: {bool(conc.get('single_customer_risk_flag'))}`) | China/TW `{ch_s}` (`Flag: {bool(conc.get('china_exposure_flag'))}`)"
            )
        )
    if seg_dis.get("available") and seg_dis.get("segments"):
        seg_bits = ", ".join(
            f"{sg['name']}={_money_s(sg.get('latest_rev'))} ({_pct_s(sg.get('yoy_growth'))} YoY, {_pct_s(sg.get('rev_share_pct'))} share)"
            for sg in seg_dis["segments"][:4]
        )
        sec_a.append(
            emit_e(
                f"**ASC 280 Segment Disaggregation (`{seg_dis.get('table_kind')}`, FY{seg_dis.get('latest_year')})**: {seg_bits} | Hidden Erosion `{bool(seg_dis.get('hidden_segment_erosion_flag'))}`"
            )
        )
    if pxy.get("available"):
        sop_s = f"{pxy['say_on_pay_approval_pct']:.1f}%" if pxy.get("say_on_pay_approval_pct") is not None else "N/A"
        pr_s = f"{pxy['ceo_pay_ratio']}:1" if pxy.get("ceo_pay_ratio") is not None else "N/A"
        sct = pxy.get("sct_ceo_comp") or {}
        sct_str = (
            f" | CEO SCT (`{sct.get('ceo_name')}`, {sct.get('latest_year')}) `{_money_s(sct.get('latest_total_usd'))}` (YoY `{_pct_s(sct.get('yoy_total_change_pct'))}`, Equity `{_pct_s(sct.get('equity_pay_share_pct'))}`, Pay-vs-Perf Div `{bool(sct.get('pay_performance_divergence_flag'))}`)"
            if sct.get("available")
            else ""
        )
        sec_a.append(
            emit_e(
                f"**DEF 14A Proxy Governance (`{pxy.get('filing_date') or 'N/A'}`)**: Pledging `{pxy.get('pledging_status', 'N/A')}` | Dual-Class `{bool(pxy.get('dual_class_flag'))}` | Staggered Board `{bool(pxy.get('staggered_board_flag'))}` | Say-on-Pay `{sop_s}` | Pay Ratio `{pr_s}` | Non-GAAP Bonus `{', '.join(pxy.get('nongaap_bonus_metrics') or []) or 'None'}` | Item 404 RPT `{bool(pxy.get('proxy_rpt_flag'))}`{sct_str}"
            )
        )
    if a10k.get("cfo_cao_departures"):
        for ce in a10k["cfo_cao_departures"][:2]:
            sec_a.append(emit_e(f"8-K 5.02 Exit [{ce['date']}]: {ce['excerpt'][:240]}", indent="  - "))
    if not f4.get("skipped"):
        sec_a.append(
            emit_e(
                f"**Form 4 Insiders (12M)**: Buys `{f4.get('open_market_buys_count', 0)}` (`{_money_s(f4.get('open_market_buys_usd'))}`) vs Sells `{f4.get('open_market_sells_count', 0)}` (`{_money_s(f4.get('open_market_sells_usd'))}`) | Discretionary Sells `{f4.get('discretionary_sells_count', 0)}` (`{_money_s(f4.get('discretionary_sells_usd'))}`) | Cluster Sell `{bool(f4.get('cluster_selling_flag'))}`"
            )
        )
    if attn.get("available"):
        sec_a.append(
            emit_e(
                f"**Attention-Timed Insider Signal**: Score `{attn.get('score', 0)}/3` | Discretionary Selling `{bool(attn.get('discretionary_selling_flag'))}` | Retail Attention Elevated `{bool(attn.get('attention_elevated'))}` | Regime `{attn.get('regime', 'NEUTRAL')}`"
            )
        )
    for afl in (alt.get("active_alt_flags") or [])[:4]:
        sec_a.append(emit_e(f"Alt-Data Signal: {afl}", indent="  - "))

    sec_b: list[str] = ["\n## B. 2-Year 10-K / 20-F Footnote Diff, CAM & Exhibit 21 Evidence Pack"]
    has_b = False
    if diff_res and diff_res.get("available"):
        has_b = True
        lf = diff_res.get("latest_filing") or {}
        pf = diff_res.get("prior_filing") or {}
        sec_b.append(
            emit_d(
                f"**Comparison**: `{lf.get('form', '10-K')}` (`{lf.get('filing_date', 'N/A')}`) vs Prior (`{pf.get('filing_date', 'N/A')}`) | Sections Matched `{diff_res.get('sections_matched', 0)}`"
            )
        )
        for sd in (diff_res.get("high_churn_sections") or [])[:6]:
            sec_b.append(f"### {sd['label']} (Churn `{sd['churn_ratio']:.1%}`)")
            if sd.get("added_numeric_tokens") or sd.get("removed_numeric_tokens"):
                sec_b.append(
                    emit_d(
                        f"Numeric Shifts: Added `{', '.join(sd['added_numeric_tokens'][:6]) or 'None'}` | Removed `{', '.join(sd['removed_numeric_tokens'][:6]) or 'None'}`"
                    )
                )
            for s in sd.get("added_clauses", [])[:3]:
                sec_b.append(emit_d(f"`[+ ADDED]` {s}", indent="  - "))
            for s in sd.get("removed_clauses", [])[:3]:
                sec_b.append(emit_d(f"`[- DROPPED]` {s}", indent="  - "))
    if audit_sig.get("available"):
        if audit_sig.get("new_cam_themes"):
            has_b = True
            sec_b.append(emit_d(f"`[CAM +NEW THEMES]` {', '.join(audit_sig['new_cam_themes'])}"))
        for sn in (audit_sig.get("re_audit_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[RE-AUDIT / PREDECESSOR AUDITOR]` {sn}"))
    if ex21_diff.get("available") and (ex21_diff.get("subsidiary_bloat_flag") or ex21_diff.get("delta_count") is not None):
        has_b = True
        sec_b.append(
            emit_d(
                f"`[EXHIBIT 21]` Latest Entities `{ex21_diff.get('latest_count', 0)}` vs Prior `{ex21_diff.get('prior_count', 'N/A')}` (Offshore `{ex21_diff.get('offshore_latest', 0)}`, Bloat=`{bool(ex21_diff.get('subsidiary_bloat_flag'))}`)"
            )
        )
    if disc_q.get("available"):
        pa = disc_q.get("asc606_principal_agent") or {}
        for sn in (pa.get("snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[ASC 606 PRINCIPAL/AGENT]` {sn}"))
        for sn in (disc_q.get("principal_rpt_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[PRINCIPAL RELATED-PARTY]` {sn}"))
        for sn in (disc_q.get("poison_pill_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[POISON PILL / RIGHTS PLAN]` {sn}"))
        for sn in (disc_q.get("item_408_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[ITEM 408(a) 10B5-1]` {sn}"))
    if conc.get("available"):
        for sn in (conc.get("customer_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[CUSTOMER CONCENTRATION]` {sn}"))
        for sn in (conc.get("geo_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[GEO / CHINA EXPOSURE]` {sn}"))
    if pxy.get("available"):
        for sn in (pxy.get("share_pledging_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[DEF 14A PLEDGING]` {sn}"))
        for sn in (pxy.get("proxy_rpt_snippets") or [])[:2]:
            has_b = True
            sec_b.append(emit_d(f"`[DEF 14A ITEM 404 RPT]` {sn}"))
        for gf in (pxy.get("governance_risk_flags") or [])[:3]:
            has_b = True
            sec_b.append(emit_d(f"`[DEF 14A GOVERNANCE]` {gf}"))
    if not has_b:
        reason = (diff_res or {}).get("reason") or "Two consecutive 10-K/20-F filings unavailable or --diff-10k not run."
        sec_b.append(emit_d(reason))

    sec_c: list[str] = ["\n## C. Multi-Quarter Management Earnings Releases (8-K Item 2.02) & Transcript Cross-Check"]
    if commentary_res and commentary_res.get("available"):
        sec_c.append(emit_m(f"**Sources**: {'; '.join(commentary_res.get('sources') or [])}"))
        ng_pers = commentary_res.get("nongaap_persistence") or {}
        if ng_pers.get("persistent_categories"):
            p_cats = ", ".join(ng_pers["persistent_categories"])
            sec_c.append(
                emit_m(
                    f"**Multi-Quarter Non-GAAP Persistence ({ng_pers.get('filings_checked', 0)} releases)**: Recurring exclusions -> {p_cats}"
                )
            )
        gsig = commentary_res.get("guidance_signals") or {}
        if gsig.get("direction") and gsig["direction"] != "UNSPECIFIED":
            sec_c.append(emit_m(f"**Forward Guidance Direction**: `{gsig['direction']}`"))
        for rc in commentary_res.get("reality_cross_checks", []):
            sec_c.append(emit_m(f"**Reality Check**: {rc}"))
        for s in commentary_res.get("non_gaap_excerpts", [])[:4]:
            sec_c.append(emit_m(f"`[Non-GAAP / Add-Back]` {s}", indent="  - "))
        for s in commentary_res.get("guidance_excerpts", [])[:4]:
            sec_c.append(emit_m(f"`[Guidance / Demand]` {s}", indent="  - "))
        for s in commentary_res.get("qa_excerpts", [])[:3]:
            sec_c.append(emit_m(f"`[Q&A Cue]` {s}", indent="  - "))
    else:
        sec_c.append(emit_m((commentary_res or {}).get("reason") or "No earnings release exhibits or local transcript supplied."))

    sec_d = "\n" + SECTION_D_PROMPT
    head_body = "\n".join(sec_a) + "\n" + "\n".join(sec_b) + "\n" + "\n".join(sec_c)
    # Apply blind redaction before truncation so redaction never expands past budget and zero leak occurs
    if blind_mode:
        head_body = apply_blind_mask(head_body, redaction_map)
        sec_d = apply_blind_mask(sec_d, redaction_map)
    budget_for_body = max(2000, max_chars - len(sec_d) - 80)
    if len(head_body) > budget_for_body:
        head_body = head_body[:budget_for_body].rstrip() + "\n\n[... Evidence truncated cleanly to fit dossier budget ...]"
    return head_body + "\n" + sec_d, redaction_map


def build_interrogation_dossier(
    payload: dict,
    diff_res: dict | None,
    commentary_res: dict | None,
    max_chars: int = 42000,
    blind_mode: bool = False,
) -> str:
    """Build a bounded, high-signal Markdown Interrogation Dossier for frontier reasoning models."""
    dossier, _ = build_interrogation_dossier_with_map(
        payload,
        diff_res,
        commentary_res,
        max_chars=max_chars,
        blind_mode=blind_mode,
    )
    return dossier


def run_openai_compatible_audit(
    dossier_md: str,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: int = 120,
) -> dict:
    """Opt-in unattended interrogation call via OpenAI-compatible Chat Completions API (zero external deps)."""
    resolved_key = (api_key or os.environ.get("OPENAI_API_KEY") or "").strip()
    if not resolved_key:
        raise ValueError(
            "OPENAI_API_KEY is required when --llm-audit is enabled. Omit --llm-audit to generate a zero-key Dossier for your host AI agent."
        )
    resolved_base = (base_url or os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL).strip().rstrip("/")
    resolved_model = (model or os.environ.get("EDGAR_XRAY_LLM_MODEL") or DEFAULT_INTERROGATION_MODEL).strip()
    url = f"{resolved_base}/chat/completions"

    payload = json.dumps(
        {
            "model": resolved_model,
            "temperature": 0.1,
            "messages": [
                {"role": "system", "content": SYSTEM_INTERROGATION_PROMPT},
                {"role": "user", "content": dossier_md},
            ],
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {resolved_key}",
            "User-Agent": "EdgarXRay/3.5",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    choices = data.get("choices") or []
    content = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
    return {
        "model": resolved_model,
        "base_url": resolved_base,
        "analysis_markdown": content.strip(),
        "usage": data.get("usage") or {},
    }
