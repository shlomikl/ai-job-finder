---
name: interview-prep
description: Generate deeply tailored bilingual English (LTR) and Hebrew (RTL) interview readiness plans for the Top 5 matched jobs, linked directly from the main job matches table.
---

# Skill 6: Bilingual Top-5 Interview Readiness Generator (`interview-prep`)

Use this skill to generate, review, or customize interview preparation plans for the candidate's Top 5 job matches in **both English (LTR) and Hebrew (RTL — עברית)**.

## How Bilingual Prep Generation Works (`job_finder/interview_prep.py`)

For each of the Top 5 ranked `MatchedJob` entries, the engine builds an `InterviewPrepPlan` containing two complete, idiomatic language editions (`en` and `he`):

- **Output Paths** (deterministic ASCII slugs, max 40 chars):
  - English (LTR): `reports/prep/job-{rank}-{slug}-en.html` (`<html lang="en" dir="ltr">`)
  - Hebrew (RTL): `reports/prep/job-{rank}-{slug}-he.html` (`<html lang="he" dir="rtl">`)
- **Cross-Linking**:
  - The main table in `reports/index.html` links directly to both **EN** and **HE** prep pages for Ranks #1–#5.
  - Each EN prep page links cleanly to its matching HE page (and vice versa), plus a back-link to `../index.html`.

## Required Sections in Every Prep Plan (Both EN & HE)

1. **Executive Summary & Fit Diagnosis**: Match %, company, location/work mode, competition (`applicants_text`), and opening age (`job_age_label`).
2. **60-Second Tailored Pitch (`match_pitch`)**: How the candidate's exact background connects to this specific role.
3. **Key Strengths to Highlight (`strengths`)**: Grounded directly in the job's `matched_skills` and candidate's experience.
4. **Skill Gap Mitigation Plan (`gap_plan`)**: Concrete study topics and honest framing/talking points for each `missing_skills` item.
5. **Role-Specific Technical & System Design Questions (`technical_questions`)**: Tailored to the job's actual `tech_stack`, seniority, and domain (with focused preparation hints).
6. **Behavioral & Leadership Questions (`behavioral_questions`)**: STAR-method prompts adapted to IC vs. Staff/Lead/Manager roles.
7. **Smart Questions to Ask the Interviewer (`questions_for_interviewer`)**: Signal seniority, product sense, and engineering maturity.
8. **Interactive Readiness Checklist (`readiness_checklist`)**: 6–8 concrete day-by-day preparation steps with unique IDs persisted in browser `localStorage`.

## Quality & Encoding Standards

- **UTF-8 everywhere**: Always read and write Hebrew HTML/JSON files with `encoding="utf-8"`.
- **Natural Israeli High-Tech Hebrew**: Keep technical terms natural (e.g., Kubernetes, Kafka, FastAPI, System Design, Production) integrated cleanly inside fluent, idiomatic Hebrew sentences with `dir="rtl"`.
- **Re-generating**: Run `python -m job_finder run --top-prep 5` (or `python -m job_finder demo`) to rebuild all Top-5 bilingual prep pages.
