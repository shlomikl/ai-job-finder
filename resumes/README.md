# Candidate Resumes Folder (`resumes/`)

Drop your resume file directly into this folder.

## Supported Formats

- **`.docx`** — Parsed natively with Python standard library (`zipfile` + XML paragraphs & tables). Recommended if you don't install `pypdf`.
- **`.md`** — Markdown resume (UTF-8). Fast, clean, highest fidelity.
- **`.txt`** — Plain-text resume (UTF-8).
- **`.pdf`** — Supported when optional `pypdf` is installed (`pip install pypdf`).

## How Auto-Discovery Works

When you run `python -m job_finder run` without `--resume`, the engine automatically selects the **most recently modified** `.pdf`, `.docx`, `.md`, or `.txt` file in `resumes/` (ignoring this `README.md`).

> **Privacy Note:** All files placed in `resumes/` (except this `README.md`) are automatically ignored by `.gitignore` so your personal resume is never committed to Git.
