"""Bilingual (English LTR + Hebrew RTL) interview readiness plan generator for Top-5 job matches."""

from __future__ import annotations

import re

from job_finder.models import (
    InterviewPrepPlan,
    MatchedJob,
    PrepSectionContent,
    ResumeProfile,
)

# Tailored technical question banks (EN + HE) keyed by canonical skill
_TECH_QUESTIONS_EN: dict[str, tuple[str, str]] = {
    "Python": (
        "How do you diagnose and eliminate GIL contention, memory leaks, or event-loop blocking in high-throughput Python services?",
        "Discuss asyncio vs multiprocessing, profiling (py-spy, tracemalloc), offloading CPU work, and connection pooling.",
    ),
    "FastAPI": (
        "Design a resilient FastAPI gateway with async dependencies, request timeouts, structured retries, and per-tenant rate limiting.",
        "Cover sync vs async endpoint pitfalls, ASGI workers (Uvicorn/Gunicorn), Pydantic v2 validation overhead, and backpressure.",
    ),
    "PostgreSQL": (
        "How do you optimize slow PostgreSQL queries under heavy concurrent writes without causing lock contention or table bloat?",
        "Walk through EXPLAIN (ANALYZE, BUFFERS), composite/partial/GIN indexes, MVCC vacuum tuning, and connection pooling (PgBouncer).",
    ),
    "Apache Kafka": (
        "Design an idempotent Kafka ingestion pipeline handling 100M+ daily events with ordering guarantees, dead-letter queues, and schema evolution.",
        "Discuss partition key strategy, consumer group rebalancing, at-least-once vs exactly-once semantics, and backpressure handling.",
    ),
    "Kubernetes": (
        "Walk through zero-downtime deployments, HPA/KEDA autoscaling, pod disruption budgets, and debugging CrashLoopBackOff or OOMKilled pods in EKS.",
        "Highlight readiness vs liveness probes, resource requests/limits, graceful SIGTERM draining, and observability.",
    ),
    "AWS": (
        "How do you architect a multi-AZ AWS production platform balancing high availability, IAM least-privilege security, and FinOps cost efficiency?",
        "Cover VPC/EKS networking, S3/RDS/SQS failure modes, Spot vs On-Demand capacity, and CloudWatch/Prometheus alerting.",
    ),
    "LLMs": (
        "How do you evaluate, observe, and control latency, hallucinations, and token cost in a production LLM orchestration platform?",
        "Discuss offline golden datasets, LLM-as-a-judge, semantic caching, streaming responses, fallback routing, and guardrails.",
    ),
    "RAG": (
        "Design a hybrid RAG retrieval architecture combining dense vector search, BM25 keyword search, reranking, and strict multi-tenant ACL filtering.",
        "Explain chunking tradeoffs, metadata pre-filtering vs post-filtering, recall@k vs precision@k, and freshness indexing.",
    ),
    "Vector Databases": (
        "Compare HNSW vs IVF indexing tradeoffs in vector databases for latency, memory footprint, and real-time document updates.",
        "Address quantization, filtering selectivity, index rebuild cost, and sharding by tenant.",
    ),
    "PyTorch": (
        "How do you optimize PyTorch model serving throughput and GPU utilization in production?",
        "Mention dynamic batching, FP16/BF16/INT8 quantization, torch.compile/ONNX/TensorRT, and cold-start mitigation.",
    ),
    "Redis": (
        "How do you prevent cache stampedes, hot-key saturation, and stale reads when using Redis in front of PostgreSQL?",
        "Discuss probabilistic early expiration, request coalescing, TTL jitter, eviction policies, and atomic Lua scripts.",
    ),
    "Terraform": (
        "How do you structure reusable Terraform modules, remote state locking, and safe plan/apply CI workflows across multiple environments?",
        "Cover S3+DynamoDB state locking, blast-radius isolation, drift detection, and policy-as-code checks.",
    ),
    "Go": (
        "Contrast Go's goroutine/channel concurrency model with Python asyncio for network-bound and CPU-bound microservices.",
        "Focus on context cancellation, bounded worker pools, memory efficiency, and profiling with pprof.",
    ),
    "Apache Spark": (
        "How do you troubleshoot data skew, shuffle spill, and OOM executors in large-scale Spark jobs?",
        "Discuss salting skewed keys, broadcast joins, AQE (Adaptive Query Execution), and partitioning strategy.",
    ),
    "Snowflake": (
        "How do you optimize Snowflake warehouse sizing, clustering keys, and incremental dbt models to control compute credits?",
        "Highlight micro-partition pruning, merge vs insert-overwrite, auto-suspend settings, and query profile inspection.",
    ),
    "Apache Airflow": (
        "How do you design idempotent, backfill-safe Airflow DAGs that scale reliably without overloading the scheduler or metadata DB?",
        "Mention dynamic task mapping, avoiding heavy top-level DAG parsing, deferrable operators, and SLA alerting.",
    ),
    "gRPC": (
        "When would you choose gRPC over REST/JSON between internal microservices, and how do you handle backward-compatible Protobuf evolution?",
        "Cover HTTP/2 multiplexing, deadlines/cancellation propagation, load balancing L7 vs L4, and field numbering rules.",
    ),
    "Rust": (
        "Where does Rust provide the highest leverage in a telemetry or ingestion pipeline, and how do ownership/lifetimes prevent production concurrency bugs?",
        "Discuss zero-cost abstractions, predictable tail latency (no GC pauses), Tokio async runtime, and FFI/PyO3 bridges.",
    ),
    "TypeScript": (
        "How do you enforce end-to-end type safety across API contracts, database schemas, and client state in a TypeScript/Python stack?",
        "Cover OpenAPI/GraphQL codegen, runtime schema validation (Zod/Pydantic), and strict compiler settings.",
    ),
}

_TECH_QUESTIONS_HE: dict[str, tuple[str, str]] = {
    "Python": (
        "כיצד תאתר ותפתור חסימות ב-Event Loop, מגבלות GIL או דליפות זיכרון בשירותי Python בעומס גבוה?",
        "פרט על ההבדלים בין asyncio ל-multiprocessing, כלי profiling כמו py-spy ו-tracemalloc, ניהול connection pools והרצת עומסי CPU מחוץ ל-loop.",
    ),
    "FastAPI": (
        "תכנן שירות FastAPI עמיד בפרודקשן הכולל תלויות אסינכרוניות, timeouts, מנגנוני retry בטוחים ו-rate limiting לפי לקוח.",
        "התייחס למלכודות של endpoints סינכרוניים מול אסינכרוניים, תצורת Uvicorn/Gunicorn, עלויות Pydantic וניהול backpressure.",
    ),
    "PostgreSQL": (
        "כיצד תשפר שאילתות PostgreSQL איטיות תחת עומס כתיבות מקבילי מבלי לגרום לנעילות או bloat?",
        "עבור על EXPLAIN (ANALYZE, BUFFERS), אינדקסים מורכבים וחלקיים (partial/GIN), כוונון MVCC/autovacuum ושימוש ב-PgBouncer.",
    ),
    "Apache Kafka": (
        "תכנן צינור Kafka אידמפוטנטי המטפל ב-100M+ אירועים ביום תוך שמירה על סדר הודעות, Dead-Letter Queues ואבולוציית סכמות.",
        "הסבר אסטרטגיית partition keys, התמודדות עם consumer rebalancing, סמנטיקת at-least-once מול exactly-once וניהול backpressure.",
    ),
    "Kubernetes": (
        "תאר תהליך Zero-Downtime Deployment, אוטוסקיילינג עם HPA/KEDA, ודיבוג של CrashLoopBackOff או OOMKilled ב-EKS.",
        "הדגש readiness מול liveness probes, הגדרת requests/limits, סגירה מבוקרת ב-SIGTERM ומעקב עם Prometheus/Grafana.",
    ),
    "AWS": (
        "איך תתכנן ארכיטקטורת פרודקשן מרובת-AZ ב-AWS שמאזנת בין זמינות גבוהה, אבטחת IAM מינימלית וחיסכון בעלויות FinOps?",
        "התייחס ל-VPC/EKS, תרחישי כשל ב-RDS/S3/SQS, שילוב Spot מול On-Demand והתראות SLO.",
    ),
    "LLMs": (
        "כיצד בונים מערך הערכה (Evaluation), ניטור ושליטה ב-latency, הזיות ועלויות טוקנים בפלטפורמת LLM בפרודקשן?",
        "דבר על golden datasets, שימוש ב-LLM-as-a-judge, semantic caching, הזרמת תשובות (streaming), ניתוב fallback ו-guardrails.",
    ),
    "RAG": (
        "תכנן מערכת RAG היברידית המשלבת חיפוש וקטורי, BM25, מנגנון reranking ואכיפת הרשאות Multi-Tenant קפדנית.",
        "הסבר שיקולי chunking, סינון metadata לפני/אחרי שליפה, איזון recall@k מול precision@k ועדכניות אינדקס.",
    ),
    "Vector Databases": (
        "השווה בין אינדקסי HNSW ל-IVF במסדי נתונים וקטוריים מבחינת latency, צריכת זיכרון ועדכונים בזמן אמת.",
        "התייחס ל-quantization, השפעת סינון metadata, עלויות בניית אינדקס וחלוקה לפי tenants.",
    ),
    "PyTorch": (
        "כיצד ממקסמים תפוקה (throughput) וניצולת GPU בהרצת מודלים של PyTorch בפרודקשן?",
        "ציין dynamic batching, קוונטיזציה (FP16/BF16/INT8), שימוש ב-TensorRT/ONNX/torch.compile וצמצום cold starts.",
    ),
    "Redis": (
        "כיצד מונעים Cache Stampede, עומס על מפתחות חמים (Hot Keys) וקריאות מיושנות בשימוש ב-Redis מול PostgreSQL?",
        "פרט על TTL jitter, request coalescing, מדיניות eviction ופעולות אטומיות עם Lua scripts.",
    ),
    "Terraform": (
        "איך מארגנים מודולים לשימוש חוזר ב-Terraform, נעילת remote state וזרימת CI בטוחה ל-plan/apply בין סביבות?",
        "הסבר נעילת S3+DynamoDB, בידוד blast radius, זיהוי drift ובדיקות policy-as-code.",
    ),
    "Go": (
        "השווה בין מודל ה-goroutines וה-channels של Go לבין Python asyncio עבור מיקרו-שירותים עתירי I/O ו-CPU.",
        "התמקד ב-context cancellation, הגבלת worker pools, יעילות זיכרון ושימוש ב-pprof.",
    ),
    "Apache Spark": (
        "כיצד מאתרים ופותרים בעיות Data Skew, shuffle spill ו-OOM ב-executors בעבודות Spark בקנה מידה גדול?",
        "דבר על salting, broadcast joins, הפעלת AQE (Adaptive Query Execution) ואסטרטגיית partitioning.",
    ),
    "Snowflake": (
        "איך מבצעים אופטימיזציה לגודל מחסן הנתונים ב-Snowflake, ל-clustering keys ולמודלים אינקרמנטליים ב-dbt לצמצום עלויות?",
        "הדגש micro-partition pruning, בחירה בין merge ל-insert-overwrite, auto-suspend וניתוח Query Profile.",
    ),
    "Apache Airflow": (
        "כיצד בונים DAGs אידמפוטנטיים ומוכנים ל-backfill ב-Airflow מבלי להעמיס על ה-Scheduler או מסד המטא-דאטה?",
        "הזכר dynamic task mapping, הימנעות מקוד כבד ב-top-level parsing, deferrable operators והתראות SLA.",
    ),
    "gRPC": (
        "מתי תעדיף gRPC על פני REST/JSON בין מיקרו-שירותים פנימיים, ואיך שומרים על תאימות לאחור בסכמות Protobuf?",
        "כסה HTTP/2 multiplexing, הפצת deadlines, איזון עומסים L7 מול L4 וכללי מספור שדות.",
    ),
    "Rust": (
        "היכן Rust מעניק את הערך הגבוה ביותר בצנרת הזרמת נתונים, וכיצד מערכת ה-ownership מונעת באגי מקביליות בפרודקשן?",
        "דבר על tail latency צפוי ללא עצירות GC, סביבת Tokio אסינכרונית ושילוב עם Python דרך PyO3.",
    ),
    "TypeScript": (
        "איך מבטיחים type safety מקצה לקצה בין חוזי API, סכמות מסד נתונים וקוד צד-לקוח בסביבת TypeScript ו-Python?",
        "הזכר יצירת קוד אוטומטית מ-OpenAPI/GraphQL, אימות בזמן ריצה (Zod/Pydantic) והגדרות קומפיילר קפדניות.",
    ),
}


def make_ascii_slug(company: str, title: str, max_len: int = 40) -> str:
    """Create a deterministic, safe ASCII [a-z0-9-] slug capped at max_len characters."""
    raw = f"{company}-{title}".lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "role"


def _build_en_content(matched: MatchedJob, resume: ResumeProfile) -> PrepSectionContent:
    job = matched.job
    matched_skills = matched.matched_skills
    missing_skills = matched.missing_skills

    top_matched_str = ", ".join(matched_skills[:5]) if matched_skills else "core backend engineering"
    comp_note = (
        f"Competition signal: {job.applicants_text}."
        if job.applicants_text
        else "Applicant count not published; move early while the opening is active."
    )
    age_note = f"Opened: {job.job_age_label}." if job.job_age_label else ""

    executive_summary = (
        f"You are a {matched.match_score}% match for {job.title} at {job.company} "
        f"({job.location or 'Israel'} · {job.work_mode}). Your strongest overlap is in {top_matched_str}. "
        f"{comp_note} {age_note}".strip()
    )

    years_phrase = f"{resume.years_experience}+ years" if resume.years_experience else "deep hands-on experience"
    match_pitch = (
        f"\"I'm a {resume.seniority} engineer with {years_phrase} building production systems in {top_matched_str}. "
        f"What excites me about {job.company}'s {job.title} role is the opportunity to bring proven latency, reliability, "
        f"and scale impact directly to your {job.field or 'engineering'} platform while quickly ramping up on "
        f"{', '.join(missing_skills[:2]) if missing_skills else 'your domain architecture'}.\""
    )

    strengths: list[str] = []
    if matched_skills:
        strengths.append(
            f"Direct stack alignment ({len(matched_skills)}/{len(matched_skills) + len(missing_skills)} skills): "
            f"Lead with concrete production war stories involving {', '.join(matched_skills[:4])}."
        )
    if job.is_ai and any(s in matched_skills for s in ("LLMs", "RAG", "PyTorch", "Vector Databases")):
        strengths.append(
            "Production AI/LLM delivery: Emphasize evaluation harnesses, latency budgets, and measurable precision lifts rather than toy prototypes."
        )
    if any(s in matched_skills for s in ("Apache Kafka", "PostgreSQL", "Redis", "Kubernetes", "AWS")):
        strengths.append(
            "High-scale distributed systems reliability: Highlight concrete SLOs, P99 latency reductions, and fault-tolerant data ingestion."
        )
    if resume.has_metrics:
        strengths.append(
            "Quantified engineering impact: Rehearse 3 crisp numbers from your resume (scale, latency %, and cloud cost savings) to anchor technical answers."
        )
    if not strengths:
        strengths.append(
            f"Strong foundational engineering fit for {job.company}; connect your recent system ownership directly to the team's roadmap."
        )

    gap_plan: list[dict[str, str]] = []
    for skill in missing_skills[:4]:
        gap_plan.append(
            {
                "skill": skill,
                "topic": f"Core {skill} architecture, tradeoffs, and production idioms",
                "study_action": f"Spend 45–60 minutes reviewing {skill} best practices, common production failure modes, and how it integrates with {matched_skills[0] if matched_skills else 'your stack'}.",
                "talking_point": f"Be transparent: state that your primary production depth is in {matched_skills[0] if matched_skills else 'adjacent tools'}, explain the analogous concepts you've owned at scale, and show how quickly you ramp on {skill}.",
            }
        )
    if not gap_plan:
        gap_plan.append(
            {
                "skill": "Domain Scale & Edge Cases",
                "topic": f"{job.company}-specific architecture and scale bottlenecks",
                "study_action": f"Research {job.company}'s engineering blog, product architecture, and recent launches.",
                "talking_point": "Since your technical stack matches cleanly, differentiate through system design depth, cost awareness, and cross-team ownership.",
            }
        )

    technical_questions: list[dict[str, str]] = []
    ordered_skills = list(matched_skills[:4]) + list(missing_skills[:2])
    for skill in ordered_skills:
        if skill in _TECH_QUESTIONS_EN and len(technical_questions) < 5:
            q, hint = _TECH_QUESTIONS_EN[skill]
            technical_questions.append({"topic": skill, "question": q, "hint": hint})
    # Ensure at least 4 rich technical questions
    if len(technical_questions) < 4:
        technical_questions.append(
            {
                "topic": "System Design",
                "question": f"Design a core high-availability service for {job.company}'s {job.field or 'platform'} handling 10x traffic spikes with strict SLOs.",
                "hint": "Clarify scale & SLA first, draw data flow, identify bottlenecks, discuss caching/queuing, observability, and graceful degradation.",
            }
        )

    is_senior_lead = job.is_managerial or (job.seniority or "").lower() in {"staff", "lead", "principal"}
    if is_senior_lead:
        behavioral_questions = [
            {
                "competency": "Technical Strategy & Cross-Team Influence",
                "question": "Tell me about an architectural decision you championed across multiple teams where stakeholders initially disagreed.",
                "star_tip": "Use STAR: frame the business risk, data-backed RFC tradeoffs, how you built alignment, and the long-term operational outcome.",
            },
            {
                "competency": "Mentorship & Raising Engineering Bar",
                "question": "Describe how you leveled up engineers on your team or improved reliability/velocity across a broader organization.",
                "star_tip": "Highlight repeatable mechanisms (design reviews, SLO dashboards, CI automation) and measurable before/after metrics.",
            },
            {
                "competency": "Production Incident Leadership",
                "question": "Walk me through the highest-severity production outage you led through resolution and what systemic changes followed.",
                "star_tip": "Emphasize calm triage, customer communication, blameless postmortem, and permanent architectural fixes.",
            },
        ]
    else:
        behavioral_questions = [
            {
                "competency": "Ownership & End-to-End Delivery",
                "question": "Tell me about a complex backend or data system you owned from design through production launch under tight constraints.",
                "star_tip": "Detail the hardest engineering tradeoff you made, how you validated reliability, and the quantified impact after launch.",
            },
            {
                "competency": "Debugging Ambiguous Production Issues",
                "question": "Describe a subtle performance or data-integrity bug in production that took real detective work to isolate.",
                "star_tip": "Walk through hypotheses, telemetry/profiling signals used, root cause, and the safeguard added so it could not recur.",
            },
            {
                "competency": "Collaboration & Feedback",
                "question": "Share a time you received tough technical feedback in a design or code review and how it changed your solution.",
                "star_tip": "Show low ego, strong engineering judgment, and focus on user/system quality.",
            },
        ]

    questions_for_interviewer = [
        f"What is the single biggest scaling or reliability bottleneck the {job.title} hire will tackle in the first 90 days at {job.company}?",
        f"How does the team balance shipping new {job.field or 'product'} features with paying down technical debt and maintaining SLOs?",
        f"What separates someone who is merely good in this role from someone who creates outsized impact in the first year?",
        "How are architectural decisions made and reviewed across engineering squads here?",
    ]

    readiness_checklist = [
        {"id": f"r{matched.rank}-en-1", "day": "Day 1", "category": "Research", "task": f"Study {job.company}'s product, recent engineering blog posts, and funding/growth context."},
        {"id": f"r{matched.rank}-en-2", "day": "Day 1", "category": "Storytelling", "task": "Practice your 60-second tailored pitch out loud and verify 3 quantified resume metrics."},
        {"id": f"r{matched.rank}-en-3", "day": "Day 2", "category": "Core Stack", "task": f"Deep-dive review on top matched skills: {', '.join(matched_skills[:3]) or 'core backend stack'}."},
        {"id": f"r{matched.rank}-en-4", "day": "Day 2", "category": "Gap Closure", "task": f"Complete focused primer & honest framing for missing skills: {', '.join(missing_skills[:2]) or 'domain scale edge cases'}."},
        {"id": f"r{matched.rank}-en-5", "day": "Day 3", "category": "System Design", "task": f"Whiteboard a 45-minute end-to-end architecture relevant to {job.company}'s {job.field or 'platform'}."},
        {"id": f"r{matched.rank}-en-6", "day": "Day 3", "category": "Behavioral", "task": "Prepare 4 crisp STAR stories (scale win, outage, conflict/tradeoff, mentorship/ownership)."},
        {"id": f"r{matched.rank}-en-7", "day": "Day 4", "category": "Mock & Polish", "task": "Run a 30-minute timed coding/design dry run and finalize your 3–4 questions for the interviewer."},
    ]

    return PrepSectionContent(
        language="en",
        direction="ltr",
        executive_summary=executive_summary,
        match_pitch=match_pitch,
        strengths=strengths,
        gap_plan=gap_plan,
        technical_questions=technical_questions,
        behavioral_questions=behavioral_questions,
        questions_for_interviewer=questions_for_interviewer,
        readiness_checklist=readiness_checklist,
    )


def _build_he_content(matched: MatchedJob, resume: ResumeProfile) -> PrepSectionContent:
    job = matched.job
    matched_skills = matched.matched_skills
    missing_skills = matched.missing_skills

    top_matched_str = ", ".join(matched_skills[:5]) if matched_skills else "פיתוח Backend ומערכות מבוזרות"
    mode_he = {"Remote": "עבודה מרחוק", "Hybrid": "היברידי", "On-site": "מהמשרד"}.get(job.work_mode, job.work_mode)
    comp_note = (
        f"רמת תחרות: {job.applicants_text}."
        if job.applicants_text
        else "נתון מועמדים לא פורסם — מומלץ להגיש מוקדם כל עוד המשרה פעילה."
    )
    age_note = f"גיל המשרה: {job.job_age_label}." if job.job_age_label else ""

    executive_summary = (
        f"התאמה של {matched.match_score}% למשרת {job.title} בחברת {job.company} "
        f"({job.location or 'ישראל'} · {mode_he}). החפיפה החזקה ביותר שלך היא ב-{top_matched_str}. "
        f"{comp_note} {age_note}".strip()
    )

    years_phrase = f"למעלה מ-{resume.years_experience} שנות ניסיון" if resume.years_experience else "ניסיון מעשי נרחב"
    gap_focus_he = ", ".join(missing_skills[:2]) if missing_skills else "הארכיטקטורה והסקייל של הצוות"
    match_pitch = (
        f"\"אני מהנדס/ת {resume.seniority} עם {years_phrase} בבניית מערכות פרודקשן ב-{top_matched_str}. "
        f"מה שמושך אותי במיוחד במשרת {job.title} ב-{job.company} הוא ההזדמנות להביא ניסיון מוכח בשיפור latency, "
        f"אמינות וסקייל ישירות לצוות ה-{job.field or 'הנדסה'} שלכם, תוך כניסה מהירה ומעמיקה ל-{gap_focus_he}.\""
    )

    strengths: list[str] = []
    if matched_skills:
        strengths.append(
            f"חפיפה טכנולוגית גבוהה ({len(matched_skills)}/{len(matched_skills) + len(missing_skills)} מיומנויות): "
            f"מומלץ לפתוח בדוגמאות פרודקשן אמיתיות עם {', '.join(matched_skills[:4])}."
        )
    if job.is_ai and any(s in matched_skills for s in ("LLMs", "RAG", "PyTorch", "Vector Databases")):
        strengths.append(
            "ניסיון מעשי ב-AI/LLM בפרודקשן: כדאי להדגיש בניית מערכי Evaluation, עמידה בתקציבי latency ושיפור מדיד בדיוק התשובות."
        )
    if any(s in matched_skills for s in ("Apache Kafka", "PostgreSQL", "Redis", "Kubernetes", "AWS")):
        strengths.append(
            "אמינות במערכות מבוזרות בקנה מידה גדול: כדאי להביא מספרים ברורים על SLOs, ירידה ב-P99 latency והזרמת אירועים יציבה."
        )
    if resume.has_metrics:
        strengths.append(
            "השפעה עסקית והנדסית מדידה: מומלץ לתרגל מראש 3 מדדים חדים מקורות החיים (נפח תעבורה, שיפור ביצועים באחוזים וחיסכון בענן)."
        )
    if not strengths:
        strengths.append(
            f"בסיס הנדסי חזק המתאים ל-{job.company}; כדאי לקשר את תחומי האחריות האחרונים ישירות ליעדי הצוות."
        )

    gap_plan: list[dict[str, str]] = []
    for skill in missing_skills[:4]:
        anchor = matched_skills[0] if matched_skills else "כלים מקבילים מהניסיון שלך"
        gap_plan.append(
            {
                "skill": skill,
                "topic": f"עקרונות ליבה, ארכיטקטורה ודפוסי פרודקשן ב-{skill}",
                "study_action": f"הקדש 45–60 דקות לחזרה על Best Practices ב-{skill}, תרחישי כשל נפוצים ואינטגרציה עם {anchor}.",
                "talking_point": f"שמור על שקיפות וביטחון: ציין שהעומק המרכזי שלך הוא ב-{anchor}, חבר למושגים המקבילים שניהלת בפרודקשן והדגם למידה מהירה של {skill}.",
            }
        )
    if not gap_plan:
        gap_plan.append(
            {
                "skill": "אתגרי סקייל ודומיין",
                "topic": f"הארכיטקטורה וצווארי הבקבוק הייחודיים של {job.company}",
                "study_action": f"עבור על הבלוג ההנדסי של {job.company}, עדכוני מוצר אחרונים ואתגרי התשתית בתחום.",
                "talking_point": "מאחר שהסטאק שלך תואם כמעט במלואו, התמקד בבידול דרך עומק ב-System Design, ראייה עסקית והובלת איכות.",
            }
        )

    technical_questions: list[dict[str, str]] = []
    ordered_skills = list(matched_skills[:4]) + list(missing_skills[:2])
    for skill in ordered_skills:
        if skill in _TECH_QUESTIONS_HE and len(technical_questions) < 5:
            q, hint = _TECH_QUESTIONS_HE[skill]
            technical_questions.append({"topic": skill, "question": q, "hint": hint})
    if len(technical_questions) < 4:
        technical_questions.append(
            {
                "topic": "System Design",
                "question": f"תכנן שירות ליבה בזמינות גבוהה עבור צוות ה-{job.field or 'תשתית'} של {job.company} המתמודד עם קפיצת עומס של פי 10 תחת SLO מחמיר.",
                "hint": "התחל בהבהרת דרישות ו-SLA, שרטט זרימת נתונים, זהה צווארי בקבוק, ופרט על Caching, תורים, ניטור ו-Graceful Degradation.",
            }
        )

    is_senior_lead = job.is_managerial or (job.seniority or "").lower() in {"staff", "lead", "principal"}
    if is_senior_lead:
        behavioral_questions = [
            {
                "competency": "הובלה טכנולוגית והשפעה רוחבית",
                "question": "ספרו על החלטה ארכיטקטונית שהובלתם מול מספר צוותים כשהיו חילוקי דעות בתחילת הדרך.",
                "star_tip": "שימוש בשיטת STAR: להציג את הסיכון העסקי, ניתוח חלופות מבוסס נתונים ב-RFC, בניית הסכמה והתוצאה ארוכת הטווח.",
            },
            {
                "competency": "מנטורינג והעלאת הרף ההנדסי",
                "question": "תארו איך עזרתם למהנדסים בצוות לצמוח או איך העליתם את רמת האמינות ומהירות הפיתוח בארגון.",
                "star_tip": "להדגיש מנגנונים ברי-קיימא (Design Reviews, לוחות SLO, אוטומציית CI) ומדדי לפני/אחרי ברורים.",
            },
            {
                "competency": "ניהול תקלת פרודקשן קריטית",
                "question": "שתפו בתקלת הפרודקשן המורכבת ביותר שהובלתם לפתרון ומהם השינויים המערכתיים שהוטמעו בעקבותיה.",
                "star_tip": "להדגיש קור רוח, תעדוף, תקשורת ללקוחות/הנהלה, Postmortem נטול אשמה ותיקון שורשי.",
            },
        ]
    else:
        behavioral_questions = [
            {
                "competency": "אחריות מקצה לקצה (Ownership)",
                "question": "ספרו על מערכת Backend או דאטה מורכבת שלקחתם עליה אחריות מלאה משלב התכנון ועד העלייה לפרודקשן.",
                "star_tip": "לפרט את ההחלטה ההנדסית המורכבת ביותר, אופן אימות האמינות והתוצאה המדידה לאחר ההשקה.",
            },
            {
                "competency": "דיבוג תקלה עמומה בפרודקשן",
                "question": "תארו באג ביצועים או שלמות נתונים חמקמק בפרודקשן שדרש חקירה מעמיקה עד לזיהוי הסיבה השורשית.",
                "star_tip": "להציג השערות, כלי ניטור ופרופיילינג שנעשה בהם שימוש, סיבת השורש ומנגנון המניעה שהתווסף.",
            },
            {
                "competency": "שיתוף פעולה ופידבק הנדסי",
                "question": "שתפו במקרה שבו קיבלתם ביקורת טכנית מאתגרת ב-Design Review או Code Review וכיצד היא שיפרה את הפתרון.",
                "star_tip": "להפגין פתיחות, שיקול דעת הנדסי ומיקוד באיכות המערכת והמוצר.",
            },
        ]

    questions_for_interviewer = [
        f"מהו אתגר הסקייל או האמינות המשמעותי ביותר שמי שייכנס לתפקיד {job.title} ב-{job.company} יפגוש ב-90 הימים הראשונים?",
        f"איך הצוות מאזן בין פיתוח פיצ'רים חדשים לבין טיפול בחוב טכני ושמירה על SLOs?",
        "מה מבדיל בעיניכם בין מועמד טוב בתפקיד הזה לבין מי שמייצר השפעה יוצאת דופן בשנה הראשונה?",
        "איך מתקבלות ומבוקרות החלטות ארכיטקטורה בין הצוותים ההנדסיים בחברה?",
    ]

    readiness_checklist = [
        {"id": f"r{matched.rank}-he-1", "day": "יום 1", "category": "מחקר חברה", "task": f"למידה על המוצר של {job.company}, הבלוג ההנדסי, לקוחות מרכזיים ואתגרי הצמיחה."},
        {"id": f"r{matched.rank}-he-2", "day": "יום 1", "category": "הצגה עצמית", "task": "תרגול בקול של הפיץ' (60 שניות) ואימות 3 מדדים כמותיים חדים מקורות החיים."},
        {"id": f"r{matched.rank}-he-3", "day": "יום 2", "category": "חוזקות ליבה", "task": f"רענון עומק בטכנולוגיות הליבה החופפות: {', '.join(matched_skills[:3]) or 'סטאק Backend מרכזי'}."},
        {"id": f"r{matched.rank}-he-4", "day": "יום 2", "category": "סגירת פערים", "task": f"מעבר ממוקד והכנת מסגור כנה לפערים: {', '.join(missing_skills[:2]) or 'אתגרי סקייל ודומיין'}."},
        {"id": f"r{matched.rank}-he-5", "day": "יום 3", "category": "System Design", "task": f"תרגול לוח של 45 דקות על ארכיטקטורה רלוונטית לצוות ה-{job.field or 'תשתית'} של {job.company}."},
        {"id": f"r{matched.rank}-he-6", "day": "יום 3", "category": "ראיון התנהגותי", "task": "הכנת 4 סיפורי STAR חדים (הצלחת סקייל, תקלת פרודקשן, דילמה טכנית, הובלה/מנטורינג)."},
        {"id": f"r{matched.rank}-he-7", "day": "יום 4", "category": "סימולציה וליטוש", "task": "הרצת סימולציה קצובה של 30 דקות וניסוח סופי של 3–4 שאלות חכמות למראיין."},
    ]

    return PrepSectionContent(
        language="he",
        direction="rtl",
        executive_summary=executive_summary,
        match_pitch=match_pitch,
        strengths=strengths,
        gap_plan=gap_plan,
        technical_questions=technical_questions,
        behavioral_questions=behavioral_questions,
        questions_for_interviewer=questions_for_interviewer,
        readiness_checklist=readiness_checklist,
    )


def generate_single_prep_plan(
    matched: MatchedJob,
    resume: ResumeProfile,
) -> InterviewPrepPlan:
    """Generate a bilingual EN + HE interview readiness plan for a single matched job."""
    slug = make_ascii_slug(matched.job.company, matched.job.title, max_len=40)
    en_filename = f"prep/job-{matched.rank}-{slug}-en.html"
    he_filename = f"prep/job-{matched.rank}-{slug}-he.html"

    matched.prep_en_path = en_filename
    matched.prep_he_path = he_filename

    return InterviewPrepPlan(
        rank=matched.rank,
        slug=slug,
        job_id=matched.job.id,
        job_title=matched.job.title,
        company=matched.job.company,
        match_score=matched.match_score,
        source=matched.job.source,
        en_filename=en_filename,
        he_filename=he_filename,
        en=_build_en_content(matched, resume),
        he=_build_he_content(matched, resume),
    )


def generate_top_prep_plans(
    matched_jobs: list[MatchedJob],
    resume: ResumeProfile,
    top_n: int = 5,
) -> list[InterviewPrepPlan]:
    """Generate bilingual EN + HE interview readiness plans for the Top N matched jobs."""
    limit = max(0, top_n)
    return [generate_single_prep_plan(matched, resume) for matched in matched_jobs[:limit]]
