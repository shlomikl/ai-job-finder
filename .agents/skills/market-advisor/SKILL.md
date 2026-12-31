---
name: market-advisor
description: Analyze cross-platform job market demand, recurring skill gaps, competition/applicant intensity, and job opening freshness to generate prioritized Resume Improvement and search strategy proposals.
---

# Skill 5: Market Intelligence & Resume Advisor (`market-advisor`)

Use this skill when the user asks why certain roles scored lower, which skills have the highest ROI in the current market, or how to upgrade their resume to land more interviews.

## What the Market Analyzer Computes (`job_finder/market_analyzer.py`)

From every pipeline run (`reports/report_data.json` and `reports/market_insights.md`), the analyzer evaluates:

1. **Market Skill Demand**:
   - Frequency and % share of every skill appearing across deduplicated job postings.
   - Whether each high-demand skill is already matched on the candidate's resume.
   - Average match score on jobs requiring that skill.
2. **High-ROI Missing Skills**:
   - Skills frequently requested across the candidate's top-matching roles that are currently absent from the resume (e.g., `Terraform`, `Go`, `Spark`, `Snowflake`, `TypeScript`).
3. **Competition & Opening Age Signals**:
   - Average and median applicant counts across postings with LinkedIn applicant data.
   - Count of **low-competition** opportunities (`<= 25 applicants`) and **fresh** openings (`<= 3 days old`).
   - Work mode (`Remote` / `Hybrid` / `On-site`), seniority, location, and hiring company distributions.
4. **Prioritized Resume Improvement Proposals (`High` / `Medium` / `Low`)**:
   - **Keyword Gaps**: High-demand skills missing from the resume (only recommend adding skills the candidate genuinely has or building a quick proof-of-work project).
   - **Impact & Metrics**: Checks for quantified engineering outcomes (`%`, `x`, latency, throughput, cost savings, team/system scale).
   - **Structure & ATS**: Checks executive summary presence, GitHub/LinkedIn/portfolio links, and optimal resume word count.
   - **Positioning & Search Strategy**: Highlights high-match, low-competition, fresh jobs to prioritize first and suggests preference refinements if filtering is too narrow or too broad.

## How to Present Findings

1. Run `python -m job_finder run` (or `python -m job_finder demo` for samples) to refresh `reports/market_insights.md` and `reports/market-insights.html`.
2. Read `reports/market_insights.md` (with UTF-8 encoding) and present the top 3–5 concrete, honest, high-ROI recommendations tailored to the candidate's target roles.
3. Always remind the candidate: **never fabricate skills on a resume** — distinguish between *skills you already have but forgot to list* vs. *skills to brush up on or showcase via a small project*.
4. Include `"Jobs data: Goozali"` whenever citing Goozali market statistics.
