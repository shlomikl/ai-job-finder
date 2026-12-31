"""Resume auto-discovery, stdlib .docx/.md/.txt + optional .pdf parsing, and 120+ skill extractor."""

from __future__ import annotations

import re
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from job_finder.models import ResumeProfile

SUPPORTED_RESUME_EXTENSIONS = {".pdf", ".docx", ".md", ".txt"}
MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024  # 20 MiB guard against zip bombs

# Curated 125+ tech, data, AI, cloud, product, and engineering skills mapped to aliases
SKILL_CATALOG: dict[str, list[str]] = {
    # Programming Languages
    "Python": ["python", "py", "python3"],
    "SQL": ["sql", "t-sql", "pl/sql", "plsql"],
    "Go": ["golang", "go lang", "go"],
    "Java": ["java"],
    "JavaScript": ["javascript", "js", "ecmascript"],
    "TypeScript": ["typescript", "ts"],
    "Rust": ["rust", "rustlang"],
    "C++": ["c++", "cpp"],
    "C#": ["c#", "csharp"],
    "C": ["c lang"],
    "Scala": ["scala"],
    "Kotlin": ["kotlin"],
    "Ruby": ["ruby"],
    "PHP": ["php"],
    "Swift": ["swift"],
    "Bash": ["bash", "shell scripting", "shell"],
    "R": ["r language", "rstudio"],
    # Backend & APIs
    "FastAPI": ["fastapi"],
    "Django": ["django"],
    "Flask": ["flask"],
    "Node.js": ["node.js", "nodejs", "node js"],
    "Express": ["express.js", "expressjs"],
    "NestJS": ["nestjs", "nest.js"],
    "Spring Boot": ["spring boot", "springboot", "spring"],
    ".NET": [".net", "dotnet", "asp.net"],
    "GraphQL": ["graphql"],
    "REST API": ["rest api", "restful", "rest apis", "openapi", "swagger"],
    "gRPC": ["grpc", "protobuf", "protocol buffers"],
    "Microservices": ["microservices", "microservice"],
    "Asyncio": ["asyncio"],
    "Celery": ["celery"],
    "RabbitMQ": ["rabbitmq"],
    "WebSockets": ["websockets", "websocket"],
    # Frontend & Mobile
    "React": ["react", "reactjs", "react.js"],
    "Next.js": ["next.js", "nextjs"],
    "Vue.js": ["vue.js", "vuejs", "vue"],
    "Angular": ["angular"],
    "Tailwind CSS": ["tailwind", "tailwindcss", "tailwind css"],
    "HTML": ["html", "html5"],
    "CSS": ["css", "css3"],
    "React Native": ["react native"],
    "Flutter": ["flutter"],
    # Databases & Caching
    "PostgreSQL": ["postgresql", "postgres", "psql"],
    "MySQL": ["mysql"],
    "SQLite": ["sqlite"],
    "MongoDB": ["mongodb", "mongo"],
    "Redis": ["redis"],
    "Elasticsearch": ["elasticsearch", "elastic search", "opensearch"],
    "DynamoDB": ["dynamodb"],
    "Cassandra": ["cassandra"],
    "ClickHouse": ["clickhouse"],
    "Neo4j": ["neo4j"],
    "Oracle DB": ["oracle db", "oracle database"],
    "SQL Server": ["sql server", "mssql"],
    # Data Engineering & Analytics
    "Apache Kafka": ["apache kafka", "kafka"],
    "Apache Airflow": ["apache airflow", "airflow"],
    "Apache Spark": ["apache spark", "spark", "pyspark"],
    "Apache Flink": ["apache flink", "flink"],
    "Snowflake": ["snowflake"],
    "BigQuery": ["bigquery", "big query"],
    "Redshift": ["redshift", "amazon redshift"],
    "Databricks": ["databricks"],
    "dbt": ["dbt"],
    "ETL Pipelines": ["etl", "elt", "data pipelines", "data pipeline"],
    "Data Warehousing": ["data warehouse", "data warehousing"],
    "Pandas": ["pandas"],
    "NumPy": ["numpy"],
    "Polars": ["polars"],
    "Tableau": ["tableau"],
    "Power BI": ["power bi", "powerbi"],
    "Looker": ["looker"],
    # AI / ML / GenAI
    "LLMs": ["llms", "llm", "large language models", "large language model", "genai", "gen ai", "generative ai"],
    "RAG": ["rag", "retrieval augmented generation", "retrieval-augmented generation"],
    "Vector Databases": ["vector databases", "vector database", "vector db", "pinecone", "qdrant", "weaviate", "milvus", "pgvector", "faiss"],
    "PyTorch": ["pytorch"],
    "TensorFlow": ["tensorflow"],
    "Scikit-Learn": ["scikit-learn", "sklearn"],
    "Machine Learning": ["machine learning", "ml"],
    "Deep Learning": ["deep learning", "neural networks"],
    "NLP": ["nlp", "natural language processing"],
    "Computer Vision": ["computer vision", "opencv"],
    "LangChain": ["langchain", "langgraph"],
    "OpenAI API": ["openai", "openai api", "anthropic", "claude api"],
    "Hugging Face": ["hugging face", "huggingface", "transformers"],
    "Prompt Engineering": ["prompt engineering"],
    "Embeddings": ["embeddings", "embedding"],
    "MLOps": ["mlops"],
    "MLflow": ["mlflow"],
    "Ray": ["ray", "ray serve"],
    "Triton": ["triton", "triton inference server"],
    # Cloud & DevOps
    "AWS": ["aws", "amazon web services", "eks", "ec2", "s3", "sqs", "aws lambda", "rds"],
    "GCP": ["gcp", "google cloud", "google cloud platform", "gke"],
    "Azure": ["azure", "microsoft azure", "aks"],
    "Kubernetes": ["kubernetes", "k8s", "helm"],
    "Docker": ["docker", "containers", "containerized"],
    "Terraform": ["terraform", "infrastructure as code", "iac"],
    "Ansible": ["ansible"],
    "Pulumi": ["pulumi"],
    "CI/CD": ["ci/cd", "cicd", "continuous integration", "continuous delivery"],
    "GitHub Actions": ["github actions"],
    "GitLab CI": ["gitlab ci", "gitlab-ci"],
    "Jenkins": ["jenkins"],
    "ArgoCD": ["argocd", "argo cd"],
    "Prometheus": ["prometheus"],
    "Grafana": ["grafana"],
    "Datadog": ["datadog"],
    "OpenTelemetry": ["opentelemetry", "otel"],
    "Linux": ["linux", "ubuntu"],
    "Nginx": ["nginx"],
    "Git": ["git"],
    # Testing, Architecture & Security
    "Pytest": ["pytest"],
    "Jest": ["jest"],
    "Playwright": ["playwright"],
    "Cypress": ["cypress"],
    "Distributed Systems": ["distributed systems", "distributed architecture"],
    "System Design": ["system design"],
    "Event-Driven Architecture": ["event-driven", "event driven"],
    "Cloud Security": ["cloud security", "appsec", "devsecops", "iam", "oauth", "oauth2"],
    "Agile / Scrum": ["agile", "scrum"],
    "Product Management": ["product management", "roadmap"],
}

# Build fast case-insensitive canonical lookup
CANONICAL_SKILL_LOOKUP: dict[str, str] = {}
for _canonical, _aliases in SKILL_CATALOG.items():
    CANONICAL_SKILL_LOOKUP[_canonical.lower()] = _canonical
    for _alias in _aliases:
        CANONICAL_SKILL_LOOKUP[_alias.lower()] = _canonical

# Aliases that need case-sensitive or stricter boundary checks to avoid false positives
_STRICT_CASE_ALIASES = {"go", "py", "ts", "js", "ml", "r", "c"}

_KNOWN_LOCATIONS = [
    "Tel Aviv",
    "Herzliya",
    "Haifa",
    "Jerusalem",
    "Ra'anana",
    "Raanana",
    "Petah Tikva",
    "Ramat Gan",
    "Beer Sheva",
    "Rehovot",
    "Netanya",
    "Modiin",
    "Kfar Saba",
    "Hod Hasharon",
    "Yokneam",
    "Israel",
    "Remote",
    "New York",
    "San Francisco",
    "London",
    "Berlin",
]

_DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "Backend": ["backend", "back-end", "microservices", "distributed systems", "fastapi", "grpc", "rest api"],
    "Data": ["data platform", "data engineer", "airflow", "kafka", "spark", "snowflake", "etl", "dbt"],
    "AI / ML": ["llm", "llms", "rag", "ai platform", "machine learning", "pytorch", "genai", "vector database", "mlops"],
    "Platform": ["platform engineer", "kubernetes", "infrastructure", "observability", "sre"],
    "DevOps": ["devops", "terraform", "ci/cd", "helm", "argocd"],
    "Full-Stack": ["full-stack", "fullstack", "react", "typescript", "next.js"],
    "Security": ["security", "cybersecurity", "appsec", "devsecops", "siem"],
    "Fintech": ["fintech", "payments", "billing", "fraud"],
}


def normalize_skill_name(skill: str) -> str:
    """Normalize a raw skill name into its canonical catalog spelling if recognized."""
    cleaned = skill.strip()
    if not cleaned:
        return ""
    return CANONICAL_SKILL_LOOKUP.get(cleaned.lower(), cleaned)


def _compile_alias_pattern(alias: str) -> re.Pattern[str]:
    escaped = re.escape(alias)
    # Use non-word lookarounds so C++, C#, .NET, Node.js, CI/CD match safely
    pattern = rf"(?<![A-Za-z0-9_+#.]){escaped}(?![A-Za-z0-9_+#])"
    flags = 0 if alias in _STRICT_CASE_ALIASES else re.IGNORECASE
    if alias == "go":
        # Match "Go" (capitalized) or "Go/" / "Go," / "Go " — avoid matching lowercase English "go"
        return re.compile(r"(?<![A-Za-z0-9_])Go(?![A-Za-z0-9_])")
    if alias == "py":
        return re.compile(r"(?<![A-Za-z0-9_])\.py(?![A-Za-z0-9_])", re.IGNORECASE)
    if alias == "ts":
        return re.compile(r"(?<![A-Za-z0-9_])TS(?![A-Za-z0-9_])")
    if alias == "js":
        return re.compile(r"(?<![A-Za-z0-9_])JS(?![A-Za-z0-9_])")
    if alias == "ml":
        return re.compile(r"(?<![A-Za-z0-9_])ML(?![A-Za-z0-9_])")
    return re.compile(pattern, flags)


_COMPILED_SKILL_PATTERNS: list[tuple[str, list[re.Pattern[str]]]] = [
    (canonical, [_compile_alias_pattern(alias) for alias in aliases])
    for canonical, aliases in SKILL_CATALOG.items()
]


def extract_skills_from_text(text: str) -> list[str]:
    """Extract normalized canonical skills from arbitrary resume or job text."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for canonical, patterns in _COMPILED_SKILL_PATTERNS:
        if canonical in seen:
            continue
        for pat in patterns:
            if pat.search(text):
                found.append(canonical)
                seen.add(canonical)
                break
    return found


_COVER_LETTER_RE = re.compile(r"\b(?:cover[\s_\-]*letter|motivation[\s_\-]*letter)\b", re.IGNORECASE)
_NON_NAME_HEADING_RE = re.compile(
    r"^(?:dear\b|to whom\b|hello\b|hi\b|cover[\s_\-]*letter\b|curriculum vitae\b|resume\b|cv\b)",
    re.IGNORECASE,
)


def discover_latest_resume(resumes_dir: str | Path = "resumes") -> Path | None:
    """Find the most recently modified supported resume file in resumes/, ignoring README.md and cover letters."""
    directory = Path(resumes_dir)
    if not directory.exists() or not directory.is_dir():
        return None

    candidates: list[Path] = []
    for item in directory.iterdir():
        if not item.is_file():
            continue
        if item.name.lower() == "readme.md":
            continue
        if _COVER_LETTER_RE.search(item.stem):
            continue
        if item.suffix.lower() in SUPPORTED_RESUME_EXTENSIONS:
            candidates.append(item)

    if not candidates:
        return None

    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _extract_docx_text(path: Path) -> str:
    """Extract paragraphs and table cells from a .docx file using stdlib zipfile + XML."""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError(f"Invalid .docx file (missing word/document.xml): {path}")
        info = zf.getinfo("word/document.xml")
        if info.file_size > MAX_ZIP_ENTRY_BYTES:
            raise ValueError(
                f"Refusing to read oversized .docx entry ({info.file_size} bytes > {MAX_ZIP_ENTRY_BYTES} bytes): {path}"
            )
        xml_bytes = zf.read(info)

    root = ET.fromstring(xml_bytes)
    lines: list[str] = []
    for para in root.findall(".//w:p", ns):
        texts = [node.text for node in para.findall(".//w:t", ns) if node.text]
        joined = "".join(texts).strip()
        if joined:
            lines.append(joined)
    return "\n".join(lines)


def _extract_pdf_text(path: Path) -> str:
    """Extract text from .pdf using optional pypdf, or raise an actionable RuntimeError."""
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            f"Cannot parse PDF resume '{path}' because optional dependency 'pypdf' is not installed. "
            "Either install it with `pip install pypdf`, or export/save your resume as .docx, .md, or .txt "
            "(all supported natively with Python stdlib)."
        ) from exc

    reader = PdfReader(str(path))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    return "\n".join(p for p in pages if p)


def read_resume_text(path: str | Path) -> str:
    """Read raw text from a .md, .txt, .docx, or .pdf resume file."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Resume file not found: {file_path}")

    ext = file_path.suffix.lower()
    if ext in {".md", ".txt"}:
        return file_path.read_text(encoding="utf-8")
    if ext == ".docx":
        return _extract_docx_text(file_path)
    if ext == ".pdf":
        return _extract_pdf_text(file_path)

    raise ValueError(
        f"Unsupported resume format '{ext}'. Supported extensions: {', '.join(sorted(SUPPORTED_RESUME_EXTENSIONS))}"
    )


def _extract_candidate_name(text: str) -> str:
    for line in text.splitlines():
        cleaned = re.sub(r"^[#*>\-\s]+", "", line).strip()
        cleaned = re.sub(r"[*_`]+", "", cleaned).strip()
        if not cleaned:
            continue
        if "@" in cleaned or "http" in cleaned.lower():
            continue
        if _NON_NAME_HEADING_RE.search(cleaned):
            continue
        words = cleaned.split()
        if 1 <= len(words) <= 5 and len(cleaned) <= 60:
            return cleaned
    return "Candidate"


def _extract_titles(text: str) -> list[str]:
    title_pattern = re.compile(
        r"\b((?:Principal|Staff|Lead|Senior|Sr\.?|Junior|Jr\.?|Head of|VP of|Engineering)?\s*"
        r"(?:Backend|Back-End|Frontend|Front-End|Full[- ]?Stack|Data|AI|ML|Machine Learning|"
        r"Software|Platform|DevOps|Cloud|Site Reliability|SRE|Distributed Systems|Security)"
        r"(?:\s*(?:&|/|and)\s*(?:AI|ML|Data|Backend|Platform|Distributed Systems|Cloud))*"
        r"\s*(?:Platform\s+)?(?:Engineer|Developer|Architect|Lead|Manager|Scientist))\b",
        re.IGNORECASE,
    )
    titles: list[str] = []
    seen: set[str] = set()
    for match in title_pattern.finditer(text):
        candidate = re.sub(r"\s+", " ", match.group(1)).strip()
        key = candidate.lower()
        if key not in seen and len(candidate) >= 6:
            titles.append(candidate)
            seen.add(key)
        if len(titles) >= 8:
            break
    return titles


def _extract_years_experience(text: str) -> int | None:
    explicit = re.findall(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:hands-on\s+)?(?:experience|exp)", text, re.IGNORECASE)
    if explicit:
        vals = [int(v) for v in explicit if 0 < int(v) <= 45]
        if vals:
            return max(vals)

    # Fallback: span between earliest and latest work years
    current_year = datetime.now().year
    year_ranges = re.findall(r"(20[0-3]\d)\s*[–\-—]\s*(Present|Current|20[0-3]\d)", text, re.IGNORECASE)
    if year_ranges:
        starts = [int(s) for s, _ in year_ranges]
        ends = [current_year if e.lower() in {"present", "current"} else int(e) for _, e in year_ranges]
        span = max(ends) - min(starts)
        if 0 < span <= 40:
            return span
    return None


def _extract_seniority(text: str, titles: list[str], years: int | None) -> str:
    head = " ".join(titles[:3]) + " " + "\n".join(text.splitlines()[:12])
    low = head.lower()
    if any(k in low for k in ("principal", "distinguished", "vp ", "director", "head of")):
        return "Principal"
    if "staff" in low:
        return "Staff"
    if any(k in low for k in ("team lead", "tech lead", "engineering manager", "lead ")):
        return "Lead"
    if any(k in low for k in ("senior", "sr.", "sr ")):
        return "Senior"
    if any(k in low for k in ("junior", "jr.", "intern", "entry")):
        return "Junior"
    if years is not None:
        if years >= 9:
            return "Staff"
        if years >= 5:
            return "Senior"
        if years >= 2:
            return "Mid"
        return "Junior"
    return "Mid"


def _extract_domains(text: str, skills: list[str]) -> list[str]:
    blob = (text + " " + " ".join(skills)).lower()
    scores: list[tuple[int, str]] = []
    for domain, kws in _DOMAIN_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in blob)
        if hits >= 2:
            scores.append((hits, domain))
    scores.sort(key=lambda item: item[0], reverse=True)
    return [d for _, d in scores[:4]]


def _extract_locations(text: str) -> list[str]:
    # Inspect top header lines first, then full text
    header = "\n".join(text.splitlines()[:20])
    found: list[str] = []
    for loc in _KNOWN_LOCATIONS:
        if re.search(rf"(?<![A-Za-z]){re.escape(loc)}(?![A-Za-z])", header, re.IGNORECASE):
            if loc not in found and loc != "Remote":
                found.append(loc)
    if not found:
        for loc in _KNOWN_LOCATIONS:
            if loc != "Remote" and re.search(rf"(?<![A-Za-z]){re.escape(loc)}(?![A-Za-z])", text, re.IGNORECASE):
                found.append(loc)
                if len(found) >= 3:
                    break
    return found


def _extract_work_modes(text: str) -> list[str]:
    modes: list[str] = []
    header = "\n".join(text.splitlines()[:25]).lower()
    if "hybrid" in header:
        modes.append("Hybrid")
    if "remote" in header:
        modes.append("Remote")
    if "on-site" in header or "onsite" in header:
        modes.append("On-site")
    return modes


def parse_resume_text(text: str, source_file: str = "<memory>") -> ResumeProfile:
    """Parse raw resume text into a structured ResumeProfile."""
    skills = extract_skills_from_text(text)
    titles = _extract_titles(text)
    years = _extract_years_experience(text)
    seniority = _extract_seniority(text, titles, years)
    domains = _extract_domains(text, skills)
    locations = _extract_locations(text)
    work_modes = _extract_work_modes(text)

    has_metrics = bool(
        re.search(
            r"(\d+\s*%|\b\d+(?:\.\d+)?x\b|\$\s*\d+|\d+\s*[KMB]\+|\d+\s*ms\b|99\.\d+%)",
            text,
            re.IGNORECASE,
        )
    )
    has_summary = bool(
        re.search(r"(^|\n)#*\s*(executive\s+)?(summary|profile|about\s+me|objective)\b", text, re.IGNORECASE)
    )
    has_links = bool(re.search(r"(https?://|github\.com|linkedin\.com)", text, re.IGNORECASE))
    word_count = len(re.findall(r"\b\w+\b", text))

    return ResumeProfile(
        source_file=str(source_file),
        candidate_name=_extract_candidate_name(text),
        raw_text=text,
        skills=skills,
        titles=titles,
        seniority=seniority,
        years_experience=years,
        domains=domains,
        locations=locations,
        work_modes=work_modes,
        has_metrics=has_metrics,
        has_summary=has_summary,
        has_links=has_links,
        word_count=word_count,
    )


def parse_resume_file(path: str | Path) -> ResumeProfile:
    """Read and parse a resume file from disk."""
    file_path = Path(path)
    text = read_resume_text(file_path)
    return parse_resume_text(text, source_file=str(file_path))
