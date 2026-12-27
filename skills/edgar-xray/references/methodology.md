# EDGAR X-Ray Quantitative & Forensic Methodology

This reference documents every deterministic formula and guardrail implemented in `edgar-xray`.

## 1. Operating vs. Financing Statement Reformulation

GAAP/IFRS statements combine operating value creation with capital-structure financing. `value_engine.py` reformulates every fiscal year into exact balanced identities:

- **Financial Assets (`FA`)**: `Cash & Cash Equivalents + Short-Term Marketable Securities` (strictly deduplicated when combined XBRL tags exist; residual marketable securities inferred safely only when `AssetsCurrent` constituents and AFS flags are present).
- **Financial Obligations (`FO`)**: `Short-Term Debt + Current LT Debt + Long-Term Debt + Preferred Stock / Mezzanine Equity` (operating lease liabilities tracked separately as supplementary lease obligations).
- **Net Financial Obligations (`NFO`)**:
  $$\text{NFO} = \text{FO} - \text{FA}$$
  When $\text{NFO} < 0$, the issuer holds Net Financial Assets ("net cash").
- **Common Shareholders' Equity (`CSE`)**: Stockholders' Equity minus non-mezzanine Preferred Stock.
- **Net Operating Assets (`NOA`) & Operating Liability Leverage (`OLLEV`)**:
  $$\text{NOA} = \text{OA} - \text{OL} = \text{CSE} + \text{NFO}, \qquad \text{OLLEV} = \frac{\text{OL}}{\text{NOA}} \; (\text{or } \frac{\text{OL}}{\text{OA}} \text{ when } \text{NOA} \le 0)$$
  When $\text{Avg}(\text{NOA}) \le 0$, `RNOA` and `ATO` are omitted (`NEGATIVE_OR_DEMINIMIS`), and negative NOA is classified into `NEGATIVE_NOA_QUALITY_FLOAT` ($\text{OI} > 0$, quantifying supplier/deferred-revenue float contribution $-r_F \cdot \text{NOA}_{t-1} > 0$) vs. `NEGATIVE_NOA_DISTRESSED` ($\text{OI} \le 0$).
- **Free Cash Flow Classification (`fcf_regime`)**:
  Separates `HIGH_RNOA_REINVESTMENT_BURN` ($\text{FCF}_{\text{reinvest}} < 0$ with $\text{RNOA} > r_F$) from `LOW_RETURN_OR_OPERATING_CASH_BURN`, `LIQUIDATION_BOOSTED_FCF` (positive FCF inflated by $>5\%$ NOA contraction), and `ORGANIC_POSITIVE_FCF`.
- **Off-Balance-Sheet Intangible Capital Adjustment (`B_int`, `RNOA_int`)**:
  Computed independently of balanced GAAP `Identity Audit = $0.00` via Perpetual Inventory ($\delta = 20\%$, $g_0 = 8\%$):
  $$K_{\text{know}, t} = (1 - \delta)\cdot K_{\text{know}, t-1} + \text{R\&D}_t, \qquad K_{\text{org}, t} = (1 - \delta)\cdot K_{\text{org}, t-1} + 0.30\cdot \text{SG\&A}_t$$
  $$\text{B}_{\text{int}} = \text{CSE} + K_{\text{know}} + K_{\text{org}}, \qquad \text{RNOA}_{\text{int}} = \frac{\text{OI} + (1 - \text{ETR})\Delta K_{\text{int}}}{\text{Avg}(\text{NOA} + K_{\text{int}})}$$
- **Net Financial Expense (`NFE`) & After-Tax Operating Income (`OI`)**:
  $$\text{NFE} = (\text{Interest Expense} - \text{Interest Income}) \times (1 - \text{ETR}), \qquad \text{OI} = \text{Net Income} + \text{NFE}$$
  where $\text{ETR} = \text{clamp}(\text{Tax} / \text{Pretax}, 0.0, 0.35)$ for positive pretax income.
- **Residual Operating Income (`ReOI`) & Leverage Identity**:
  $$\text{ReOI}_t = \text{OI}_t - r_F \cdot \text{NOA}_{t-1}, \qquad \text{ROCE} = \text{RNOA} + \text{FLEV} \times (\text{RNOA} - \text{NBC})$$

---

## 2. Reverse-Engineered Valuation & Competitive Fade

Rather than guessing terminal perpetuity growth rates or CAPM betas:

1. **Unlevered (Enterprise) vs. Levered Equity Multiples**:
   $$P_{\text{NOA}} = \text{Market Cap} + \text{NFO}_0, \qquad \text{Ent P/B} = \frac{P_{\text{NOA}}}{\text{NOA}_0}, \qquad \text{Ent P/E} = \frac{P_{\text{NOA}}}{\text{OI}_1}$$
   Positive net debt lowers Levered P/E relative to Enterprise P/E without creating operating value; net cash cushions inflate Levered P/E above Enterprise P/E.
2. **No-Growth, Unlevered Enterprise Anchor & Abnormal Earnings Growth (`AEG`)**:
   $$V_{\text{no-growth}} = B_0 + \frac{\text{RE}_1}{r_E} = \frac{E_1}{r_E}, \qquad V_{\text{unlevered}} = \frac{\text{OI}_1}{r_F} - \text{NFO}_0, \qquad V_{\text{risky}} = B_0 + \frac{\text{RE}_1}{r_f}$$
   $$\text{AEG}_t = \left[E_t + r_E \cdot \text{Div}_{t-1}\right] - (1 + r_E) E_{t-1}, \qquad \text{Normal P/E} = \frac{1}{r_E}$$
   Checks whether enterprise no-growth yield $\text{OI}_1 / P_{\text{NOA}}$ clears the issuer's credit floor $\max(r_f, \text{NBC})$.
3. **Implied Residual Earnings Growth ($g_{\text{implied}}$) & 2-Way `E/P × B/P` Quadrants**:
   $$g_{\text{implied}} = r_E - \frac{\text{RE}_1}{P_0 - B_0}, \qquad g_{\text{NOA, implied}} = r_F - \frac{\text{ReOI}_1}{P_{\text{NOA}} - \text{NOA}_0}$$
   Computes both levered and unlevered enterprise `E/P × B/P` quadrants.
4. **Competitive Advantage Fade Weight ($w$) & Probability-Weighted Scenario Lattice**:
   Solves deterministically for $w \in [0, 0.995]$ under $g_{t+1} = w g_t + (1 - w) g_{\text{gdp}}$ over 40 years plus a $g_{\text{gdp}}$ terminal anchor, reporting implied competitive half-life $\ln(0.5)/\ln(w)$ years. Computes 25%/50%/25% Bear/Base/Bull probability-weighted value per share and upside/downside asymmetry skew.
5. **CAPM-Free Expected Return Curve $r(g)$**:
   $$r_E(g) = \frac{E_1}{P_0} + \left(1 - \frac{B_0}{P_0}\right) g, \qquad r_F(g) = \frac{\text{OI}_1}{P_{\text{NOA}}} + \left(1 - \frac{\text{NOA}_0}{P_{\text{NOA}}}\right) g$$

---

## 3. Institutional Quantitative Diagnostics

- **Liquidity & Leverage**: Current Ratio, Quick Ratio $(\text{FA}+\text{AR})/\text{CL}$, Cash Ratio, Degree of Operating Leverage ($\text{DOL} = \%\Delta \text{EBIT} / \%\Delta \text{Rev}$), Degree of Financial Leverage ($\text{DFL} = \text{EBIT}/(\text{EBIT}-\text{Int})$), and $\text{DTL} = \text{DOL} \times \text{DFL}$.
- **Piotroski F-Score (0–9)**: 9 binary quality signals spanning Profitability (ROA, OCF, $\Delta$ROA, OCF $>$ NI), Leverage/Liquidity ($\Delta$LT Debt/Assets, $\Delta$Current Ratio, No Share Dilution), and Operating Efficiency ($\Delta$Gross Margin, $\Delta$Asset Turnover).
- **Credit & Debt Refinancing Cliff**: $\text{CapEx}/\text{D\&A}$ ($<0.70\text{x}$ underinvestment warning), $\text{OCF}/\text{Debt}$, and embedded pre-tax debt interest cost vs. market refinancing benchmark ($r_f + 150\text{ bps}$).
- **Net Shareholder Yield & Justified P/B**: $(\text{Dividends} + \text{Buybacks} - \text{Equity Issuance}) / \text{MktCap}$ and $(\text{ROCE} - g_{\text{gdp}})/(r_E - g_{\text{gdp}})$.
- **5-Factor Extended DuPont**:
  $$\text{ROE} = \underbrace{\frac{\text{NI}}{\text{EBT}}}_{\text{Tax Burden}} \times \underbrace{\frac{\text{EBT}}{\text{EBIT}}}_{\text{Int. Burden}} \times \underbrace{\frac{\text{EBIT}}{\text{Rev}}}_{\text{EBIT Margin}} \times \underbrace{\frac{\text{Rev}}{\text{Avg TA}}}_{\text{Asset Turn}} \times \underbrace{\frac{\text{Avg TA}}{\text{Avg Eq}}}_{\text{Fin. Leverage}}$$
- **Full Cash Conversion Cycle**: $\text{CCC} = \text{DSO} + \text{DSI} - \text{DPO}$, with $\Delta \text{DPO} > +15\text{d}$ flagged for vendor-payable stretching.
- **Dual Accruals Cross-Check**: Compares Balance-Sheet Accruals $(\Delta \text{NOA} / \text{Avg NOA})$ against Cash-Flow Accruals $((\text{NI} - \text{OCF} - \text{CFI}) / \text{Avg NOA})$.
- **Sustainable Growth Rate**: $\text{SGR} = \text{ROCE} \times (1 - \text{Payout Ratio})$; compares internal capacity against realized revenue growth.
- **Dirty-Surplus / OCI Bleed & ASC 350 Risk**: Measures $\text{Comprehensive Income} - \text{Net Income}$, tracks `AOCI`, and flags $(\text{Goodwill} + \text{Intangibles}) / \text{CSE} > 30\%$ when $P/B < 1.05\text{x}$.
- **Liquidity, Tail Risk & Implied ERP**: Computes 20-day Average Daily Dollar Volume ($\text{ADTV}$), trading days required to exit a $\$10\text{M}$ block at $10\%$ daily volume participation, Equity Risk Premium spread $(E_1/P_0 - r_f)$, 6M Max Drawdown, annualized Downside Semi-Deviation, daily log-return skewness, 95% Historical Daily CVaR, and inverse-volatility **Risk-Parity** basket weights ($w_i \propto 1/\sigma_i$).

---

## 4. Forensic, Modern Manipulation & Multi-Reserve Models

- **Beneish M-Score (1999)**: $M > -1.78$ threshold; financial sector (`SIC 6000–6999`) excluded.
- **Montier C-Score (0–6)**: cash conversion lag, rising DSO, rising DSI, rising Other Current Assets, falling depreciation rate, $>10\%$ asset growth.
- **Dechow F-Score (2011)**: RSST accruals excluding operating cash (`FIN` uses short/long investments minus debt/preferred) so idle T-bill/cash accumulation does not trigger false accruals.
- **Benford's Law First-Digit Test**: Runs across unique annual XBRL facts (`>= 25`) with exact $\chi^2_{\text{df}=8}$ $p$-value, requiring $N \ge 100$, $\text{MAD} > 0.015$, and $p < 0.05$ for statistically significant nonconformity.
- **Multi-Reserve `Q-Score` & Quantitative `S-Score` (`0.00–1.00`)**: Aggregates 5Y R&D amortized reserves (`1.0, 0.8, 0.6, 0.4, 0.2`), 2Y Advertising reserves (`1.0, 0.5`), and disclosed LIFO reserves (plus LIFO liquidation dipping detection) normalized by `NOA` (or `Total Assets` fallback); `S-Score` scores forward `RNOA` persistence across margin trend, asset turnover trend, sales-vs-NOA capital intensity, accruals, and `Q-Score`.
- **Modern Accounting, Disclosure Quality & Insider Timing Checks**: Useful-life PP&E extension, bad-debt allowance dipping, DTA valuation-allowance cookie-jar release, finished-goods inventory skew, software & ASC 606 contract-cost capitalization creep, non-marketable ecosystem circularity & purchase obligations, Q4 hockey-stick seasonality, workforce contraction & **overbuilding** divergences (`+15%` headcount vs declining Rev/Employee), debt-funded buyback EPS engineering, **PCAOB CAM shifts & Predecessor Re-Audit detection**, **`Exhibit 21` subsidiary/offshore conduit bloat**, **Gunning Fog / 10-K bloat / distinct XBRL tag count / ASC 606 Principal-vs-Agent / Principal RPT / Poison Pill / SEC Item 408(a)** checks, **Discretionary (Non-10b5-1) Form 4 selling × Retail Attention**, and `NT 10-K/Q` / `8-K 4.01/4.02` / targeted `8-K 5.02` CFO/CAO exit parsing.

---

## 5. Real Public Alt-Data Discipline

All Alt-Data connectors use free, unauthenticated public/government APIs with local 24h caching (`ttl=86400`), bounded timeouts, and strict anti-hallucination rules:
- Generic single-word corporate names prone to noisy search overlap (e.g., `Apple`, `Block`, `Target`, `Visa`, `Meta`, `Oracle`) are explicitly skipped on full-text forums like Hacker News (`skipped_ambiguous`).
- Every active signal prints its exact data source, exact query string, date window, and raw observation count.

---

## 6. Vertical Sector Models, Real-Options & 2-Year 10-K Footnote Diffing

- **5-Sector Routing (`sector_models.py`)**: Checks `REIT` (`SIC 6798`) prior to `BANK_FINANCIAL` (`SIC 6000–6999`), then routes `SAAS_CYBER` (`737x`), `SEMI_AI_HARDWARE`, `BIOTECH_PHARMA`, and `GENERAL_CORPORATE`. Computes Rule-of-40 vs. Post-SBC Rule-of-40, `P/(FCF-SBC)`, `P/TBV`, `ROTCE`, `AOCI/TCE`, REIT `FFO/AFFO`, and Biotech OCF cash runway in quarters.
- **Unrecorded Real-Options & Break-Even Hurdles (`real_options.py`)**: Splits market value into Core Accounting Floor (max positive `4% GDP` or Base Lattice, with unlevered/book floor fallback) plus Embedded Option $O_{\text{mkt}} = (P_0 - V_{\text{core}}) \times N_{\text{shares}}$, solves required incremental NI and Revenue at horizon $T \in \{5,7,10\}$ years under $\text{ReqRev}_T = [O_{\text{mkt}}(1+r_E)^T / \text{PE}_{\text{exit}}] / \text{NM}$, and provides Black-Scholes / rNPV boundary pricing $p \cdot [S N(d_1) - K e^{-r_f T} N(d_2)]$.
- **2-Year Footnote Diff, HTML Table Parser (`SCT` / `ASC 280`), Proxy Audit, Concentration, Debt Wall, 8-Quarter Trajectory, Blind Interrogation & PIT Validation (`filing_diff.py`, `table_parser.py`, `proxy_audit.py`, `interrogation.py`, `pit_validator.py`)**: Isolates 9 key 10-K sections across 2 consecutive annual filings (with auditor-signature truncation on CAM blocks and customer/China-Taiwan concentration extraction), parses raw HTML tables directly for `ASC 280` Business Segment Disaggregation (flagging Hidden Segment Erosion) and `DEF 14A` Summary Compensation Table (`SCT`) CEO Pay-for-Non-Performance Divergence, compares `Exhibit 21` (and foreign `20-F Exhibit 8.1`) schedules, audits `DEF 14A` proxy statements (`share pledging status`, `entrenchment`, `Non-GAAP bonus metrics`, `Say-on-Pay < 75%`, `Item 404 RPT`), reconstructs 8 consecutive standalone quarters (with derived `Q4 = FY - 9M YTD`) to flag deceleration/margin-compression/DSO inflections, extracts 5Y contractual XBRL debt maturity walls (with `<= 45d` freshness guardrail), enforces `--as-of YYYY-MM-DD` zero-lookahead cutoffs (verifiable across historical cases via `pit_validator.py`), and tags dossiers with Atomic Provenance IDs (`[E#]`, `[D#]`, `[M#]`) under optional `--blind-mode` identifier anonymization.
- **Transaction-Cost-Aware Watchlist Implementation (`--sort-by implementable`)**: Damps raw anomaly priority by estimated `$10M` block market impact $\text{bps} = 10^4 (0.0005 + 0.5\,\sigma_d\sqrt{10^7 / \text{ADTV}_{20}})$ so liquid institutional opportunities outrank illiquid microcaps.
