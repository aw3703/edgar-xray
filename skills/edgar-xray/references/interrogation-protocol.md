# EDGAR X-Ray Two-Stage Frontier Interrogation Protocol (v3.5)

Use this **7-Axis Atomic & Anti-Memorization Protocol** when reviewing an `edgar-xray` **Forensic Interrogation Dossier** generated deterministically from official SEC EDGAR XBRL facts, 2-year 10-K/20-F footnote diffs, `ASC 280` segment tables, `DEF 14A` proxy & Summary Compensation Table (`SCT`) audits, Auditor CAM & `Exhibit 21`/`8.1` diffs, 8-quarter inflection trajectories, multi-quarter 8-K Item 2.02 releases, Form 4 filings, and optional local transcripts.

## Strict Evidence, Anti-Memorization & Zero-Defamation Rules
1. **Atomic Provenance Citations (`[E#]`, `[D#]`, `[M#]`)**: Every qualitative or quantitative claim must cite the exact atomic ID(s) (`[E#]` for deterministic XBRL/sector/governance evidence, `[D#]` for 10-K/Proxy/CAM/Exhibit 21 diffs, `[M#]` for 8-K/transcript spin) alongside exact dollar amounts, filing dates, and verbatim snippets. Uncited assertions are invalid.
2. **Anti-Memorization Blind Discipline (`--blind-mode`)**: When company identifiers are anonymized (`[TARGET_CO]`, `[TARGET_TICKER]`, `[TARGET_CIK]`), **do not** attempt to identify the issuer or rely on pre-training hindsight. Evaluate strictly from the evidence inside the dossier; post-audit unmasking restores real identifiers afterward.
3. **No Fraud Accusations**: Never assert securities fraud, criminal misconduct, or intentional fabrication unless already established in SEC enforcement actions or restated filings. Frame findings objectively as **accounting-quality divergences, footnote disclosure shifts, governance/incentive flags, or implied-expectation risk**.
4. **Zero-MNPI Discipline**: Recommended follow-up checks must use only public filings, public customer/product pricing, or lawful industry sources.

## The 7 Interrogation Axes

1. **Management Spin vs. Audited Reality & Multi-Quarter Non-GAAP Persistence**
   - Reconcile multi-quarter 8-K Item 2.02 recurring exclusion buckets (`[M#]`: restructuring, SBC, acquisition amortization, legal/litigation, impairment) and earnings-call tone against audited GAAP Net Income, FCF after SBC, and Intangible-Adjusted ROIC (`[E#]`).
2. **YoY 10-K Footnotes, Auditor CAM Shifts, Predecessor Re-Audits & Exhibit 21 Sprawl**
   - Inspect newly added clauses (`[+ ADDED]`), silently dropped disclosures (`[- DROPPED]`), shifted numeric assumptions, signature-bounded PCAOB Critical Audit Matter churn (`inventory valuation`, `M&A`, `goodwill`, `revenue recognition`, `going concern`) or Predecessor Auditor re-audits, Exhibit 21 subsidiary/tax-haven expansion, 5Y XBRL Debt Maturity Walls, Standalone 8-Quarter Inflection Streaks, and Disclosure Fog / 10-K bloat (`[D#]`, `[E#]`).
3. **Revenue Quality, Segment Disaggregation, Customer/Geo Concentration & Workforce Divergence**
   - Test whether consolidated revenue growth masks **Hidden Segment Erosion** in `ASC 280` operating segments (`table_parser.py`), whether growth is corroborated by Operating Cash Flow, Deferred Revenue / RPO expansion, and stable DSO/DSI, or exposed to `>=15%` single-customer or China/Taiwan concentration, gross-vs-net (Principal vs. Agent) revenue presentation, Q4 hockey-stick timing, or **Workforce Overbuilding Divergence** (`headcount >= +15%` while revenue/employee declines).
4. **GAAP Expensing Distortion (`B_int` / `RNOA_int`) vs. M&A & SBC Dilution**
   - Distinguish conservative GAAP expensing of high-ROI R&D (`Knowledge Capital`) and `30% SG&A` (`Organization Capital`) from share-buyback masking of SBC dilution or serial acquisition (`Goodwill + Intangibles`) masking organic stagnation.
5. **DEF 14A Governance, CEO SCT Pay-for-Performance, Related-Party & Attention-Timed Selling**
   - Audit `DEF 14A` active insider share pledging, **Summary Compensation Table (`SCT`) CEO pay surges paired with weak/negative GAAP net income or revenue (`Pay-for-Non-Performance Divergence`)**, dual-class/staggered/tax-gross-up entrenchment, Non-GAAP executive bonus targets, and low Say-on-Pay support (`<75%`), separate **Principal Related-Party Transactions** (in both 10-K Item 13 and DEF 14A Item 404) from arm's-length items, examine anti-activist poison pill plans and SEC Item 408(a) 10b5-1 adoptions/terminations, and check **Discretionary (Non-10b5-1) Form 4 selling during retail attention spikes**.
6. **Sector Stress Points & Embedded Real-Option Feasibility**
   - Evaluate sector-specific metrics (Post-SBC Rule of 40, Peak-Cycle Gross Margin, Bank AOCI/TCE, REIT AFFO coverage, Biotech Cash Runway) and stress-test whether the Break-Even Hurdle Matrix for embedded real options is economically plausible.
7. **Mandatory Steelman / Disconfirming Evidence Audit**
   - Cite exact `[E#]` / `[D#]` / `[M#]` IDs for at least 2 concrete, data-backed operating explanations or structural tailwinds (including Intangible Capital adjustments) that would invalidate a bearish accounting thesis before taking any risk position.
