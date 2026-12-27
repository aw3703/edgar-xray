"""Two-stage Frontier-Model Forensic Interrogation Dossier builder and optional OpenAI-compatible auditor."""

from __future__ import annotations

import json
import os
import urllib.request


DEFAULT_INTERROGATION_MODEL = "gpt-6.3-astra"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

SYSTEM_INTERROGATION_PROMPT = (
    "You are an institutional forensic accounting and equity research cross-examiner. "
    "Analyze the provided SEC EDGAR Interrogation Dossier strictly along the 7-Axis Protocol: "
    "(1) Management Spin vs Audited Reality, (2) YoY 10-K Footnote Additions & Silent Deletions, "
    "(3) Revenue Quality & Working Capital, (4) Non-GAAP/SBC/M&A Distortions, "
    "(5) Related-Party & Ecosystem Circularity, (6) Sector Stress & Real-Option Break-Even Feasibility, "
    "and (7) Mandatory Steelman / Disconfirming Evidence. "
    "Cite only exact figures, filing dates, and verbatim snippets present in the dossier. "
    "Never accuse an issuer of criminal fraud or misconduct; frame findings objectively as accounting-quality divergences and diligence hypotheses."
)

SECTION_D_PROMPT = (
    "## D. Frontier-Model Interrogation Prompt (7-Axis Protocol)\n"
    "Cross-examine Sections A, B, and C above using these strict rules:\n"
    "- **Rule 1 (Verbatim Evidence Only)**: Cite exact dollar amounts, filing dates, and verbatim quotes from the dossier. Do not invent numbers.\n"
    "- **Rule 2 (Zero-Defamation)**: Frame anomalies objectively as accounting divergences, disclosure shifts, or valuation risks — never assert unproved fraud.\n"
    "- **Axes 1–7**:\n"
    "  1. Reconcile 8-K Exhibit 99.1 / Transcript Non-GAAP spin against GAAP Net Income, FCF-after-SBC, and DSO/Inventory.\n"
    "  2. Audit the 2-year 10-K footnote churn: explain the sharpest newly added clauses (`+`), quietly dropped disclosures (`-`), and shifted numeric thresholds.\n"
    "  3. Test revenue durability (Q4 share, DSO/DSI, Deferred Rev / RPO, and Purchase Obligations).\n"
    "  4. Separate legitimate M&A/hypergrowth accounting distortion from aggressive reserve release or SBC dilution.\n"
    "  5. Scrutinize non-marketable stakes, customer concentration, and related-party loops.\n"
    "  6. Stress-test the vertical sector metrics and whether the Embedded Real-Option Break-Even Hurdle Matrix is plausible.\n"
    "  7. **Steelman Counter-Thesis**: Provide at least 2 concrete, data-backed reasons why the bearish signals could be benign or priced in."
)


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


def build_interrogation_dossier(
    payload: dict,
    diff_res: dict | None,
    commentary_res: dict | None,
    max_chars: int = 42000,
) -> str:
    """Build a bounded, high-signal Markdown Interrogation Dossier for frontier reasoning models."""
    core = payload["core"]
    pro = payload["pro"]
    m = core["metadata"]
    val = core["valuation"]
    ref = (core.get("reformulated") or [{}])[-1]
    forensic = core.get("forensic") or {}
    quant = core.get("quant_diagnostics") or {}
    dec = pro.get("dechow_f_score") or {}
    qs = pro.get("reserve_and_sustainability") or {}
    mod = pro.get("modern_earnings_management") or {}
    sec_sp = pro.get("sector_specialization") or {}
    ro = pro.get("real_options") or {}
    f4 = pro.get("form4_insiders") or {}
    a10k = pro.get("filing_10k_audit") or {}

    sec_a: list[str] = [
        f"# SEC EDGAR Forensic Interrogation Dossier: {m['name']} ({m['ticker']})",
        f"- **CIK**: `{m['cik10']}` | **SIC**: `{m.get('sic') or 'N/A'}` ({m.get('sic_description') or 'N/A'}) | **Identity Audit**: `BS=${ref.get('identity_bs_error', 0):.2f}`, `IS=${ref.get('identity_is_error', 0):.2f}`",
        "\n## A. Deterministic XBRL, Sector, Real-Options & Governance Digest",
    ]
    if val.get("available"):
        g_imp = _pct_s(val.get("g_implied"), 2)
        sec_a.append(
            f"- **Valuation**: Price `${val['price']:,.2f}` | MktCap `{_money_s(val.get('market_cap'))}` | `P/E = {val.get('p_e', 0):.1f}x` | `V_no_growth = ${val.get('v_no_growth_per_share', 0):,.2f}/sh` | `Spec% = {_pct_s(val.get('speculation_weight_pct'))}` | `g_implied = {g_imp}`"
        )
    sec_a.append(
        f"- **Latest FY Operating Reformulation**: Rev `{_money_s(ref.get('revenue'))}` | OI `{_money_s(ref.get('oi'))}` | GAAP NI `{_money_s(ref.get('net_income'))}` | FCF `{_money_s(ref.get('fcf_cash'))}` | FCF After SBC `{_money_s(ref.get('fcf_after_sbc'))}` | NOA `{_money_s(ref.get('noa'))}` | CSE `{_money_s(ref.get('cse'))}`"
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
        sec_a.append(f"- **Sector Model (`{sec_sp['sector_code']}`)**: {top_kv}")
        for fl in sec_sp.get("sector_flags", []):
            sec_a.append(f"  - Sector Flag: {fl}")
    if ro.get("available"):
        sec_a.append(
            f"- **Embedded Real Options**: Core Floor `${ro['core_floor_per_share']:,.2f}/sh` ({ro['core_floor_basis']}) | Embedded Option `{_money_s(ro['embedded_option_total_usd'])}` (`{_pct_s(ro['embedded_option_pct_mktcap'])}` MktCap, `{ro['option_regime']}`)"
        )
        if ro.get("hurdle_matrix"):
            h_base = next((h for h in ro["hurdle_matrix"] if h["horizon_years"] == 7 and h["exit_pe"] == 20.0), ro["hurdle_matrix"][0])
            mult_str = f" ({h_base['incremental_rev_vs_current']:.1f}x current Rev)" if h_base.get("incremental_rev_vs_current") else ""
            sec_a.append(
                f"  - Key Hurdle ({h_base['horizon_years']}Y @ {h_base['exit_pe']:.0f}x P/E, {h_base['net_margin']:.0%} NM): Needs `+{_money_s(h_base['required_incremental_rev_usd'])}` new Rev{mult_str} & `+{_money_s(h_base['required_incremental_ni_usd'])}` NI"
            )

    pio = (quant.get("piotroski_f_score") or {}).get("score")
    bm = (forensic.get("beneish") or {}).get("m_score") if forensic.get("available") else None
    df_sc = dec.get("f_score") if dec.get("available") else None
    s_sc = (qs.get("s_score_analysis") or {}).get("s_score_numeric") if qs.get("available") else None
    sec_a.append(
        f"- **Forensic Scorecard**: Piotroski `{pio if pio is not None else 'N/A'}/9` | Beneish M `{f'{bm:.2f}' if bm is not None else 'N/A'}` | Dechow F `{f'{df_sc:.2f}' if df_sc is not None else 'N/A'}` | S-Score `{f'{s_sc:.3f}' if s_sc is not None else 'N/A'}` | XBRL Silent Restatements `{len(core.get('restatement_diffs') or [])}`"
    )
    alerts = (
        (forensic.get("divergences") or [])
        + (mod.get("active_modern_flags") or [])
        + (quant.get("diagnostic_flags") or [])
    )
    for al in alerts[:12]:
        sec_a.append(f"  - Alert: {al}")
    aa = a10k.get("annual_filing_audit") or {}
    if aa.get("available"):
        sec_a.append(f"- **10-K Auditor & Complexity**: `{aa.get('auditor')}` | Acronyms `{((aa.get('complexity_acronyms') or {}).get('total_mentions')) or 0}`")
    if a10k.get("cfo_cao_departures"):
        for ce in a10k["cfo_cao_departures"][:2]:
            sec_a.append(f"  - 8-K 5.02 Exit [{ce['date']}]: {ce['excerpt'][:240]}")
    if not f4.get("skipped"):
        sec_a.append(
            f"- **Form 4 Insiders (12M)**: Buys `{f4.get('open_market_buys_count', 0)}` (`{_money_s(f4.get('open_market_buys_usd'))}`) vs Sells `{f4.get('open_market_sells_count', 0)}` (`{_money_s(f4.get('open_market_sells_usd'))}`) | Cluster Sell `{bool(f4.get('cluster_selling_flag'))}`"
        )

    sec_b: list[str] = ["\n## B. 2-Year 10-K / 20-F Footnote Diff Evidence Pack"]
    if diff_res and diff_res.get("available"):
        lf = diff_res.get("latest_filing") or {}
        pf = diff_res.get("prior_filing") or {}
        sec_b.append(
            f"- **Comparison**: `{lf.get('form', '10-K')}` (`{lf.get('filing_date', 'N/A')}`) vs Prior (`{pf.get('filing_date', 'N/A')}`) | Sections Matched `{diff_res.get('sections_matched', 0)}`"
        )
        for sd in (diff_res.get("high_churn_sections") or [])[:6]:
            sec_b.append(f"### {sd['label']} (Churn `{sd['churn_ratio']:.1%}`)")
            if sd.get("added_numeric_tokens") or sd.get("removed_numeric_tokens"):
                sec_b.append(
                    f"- Numeric Shifts: Added `{', '.join(sd['added_numeric_tokens'][:6]) or 'None'}` | Removed `{', '.join(sd['removed_numeric_tokens'][:6]) or 'None'}`"
                )
            for s in sd.get("added_clauses", [])[:3]:
                sec_b.append(f"  - `[+ ADDED]` {s}")
            for s in sd.get("removed_clauses", [])[:3]:
                sec_b.append(f"  - `[- DROPPED]` {s}")
    else:
        reason = (diff_res or {}).get("reason") or "Two consecutive 10-K/20-F filings unavailable or --diff-10k not run."
        sec_b.append(f"- {reason}")

    sec_c: list[str] = ["\n## C. Management Earnings Release (8-K Item 2.02) & Transcript Cross-Check"]
    if commentary_res and commentary_res.get("available"):
        sec_c.append(f"- **Sources**: {'; '.join(commentary_res.get('sources') or [])}")
        for rc in commentary_res.get("reality_cross_checks", []):
            sec_c.append(f"- **Reality Check**: {rc}")
        for s in commentary_res.get("non_gaap_excerpts", [])[:4]:
            sec_c.append(f"  - `[Non-GAAP / Add-Back]` {s}")
        for s in commentary_res.get("guidance_excerpts", [])[:4]:
            sec_c.append(f"  - `[Guidance / Demand]` {s}")
        for s in commentary_res.get("qa_excerpts", [])[:3]:
            sec_c.append(f"  - `[Q&A Cue]` {s}")
    else:
        sec_c.append(f"- {(commentary_res or {}).get('reason') or 'No earnings release exhibits or local transcript supplied.'}")

    # Enforce strict token/character budget while always preserving Section D completely
    sec_d = "\n" + SECTION_D_PROMPT
    head_body = "\n".join(sec_a) + "\n" + "\n".join(sec_b) + "\n" + "\n".join(sec_c)
    budget_for_body = max(2000, max_chars - len(sec_d) - 80)
    if len(head_body) > budget_for_body:
        head_body = head_body[:budget_for_body].rstrip() + "\n\n[... Evidence truncated cleanly to fit dossier budget ...]"
    return head_body + "\n" + sec_d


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
            "User-Agent": "EdgarXRay/2.0",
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
