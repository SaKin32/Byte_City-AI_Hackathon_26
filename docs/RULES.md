# Night Watch Project Rules

## COMMUNICATION RULES (apply to the whole project)
- Always talk to the user in Bangla, written in Bangla script. Code, file names, commands, code comments, commit messages and README stay in English.
- Before starting ANY phase or step, tell the user in Bangla: what will be done, which files will be created or changed, which commands will be run, and the estimated time. Then ask "শুরু করব?" and WAIT.
- Do not create, edit or delete files, run commands, install packages, commit or deploy until the user replies "হ্যাঁ" (or "yes").
- One approval covers only that one step. Ask again for the next one.
- If something goes wrong or the plan needs to change, stop and ask the user.

## PROJECT RULES
- Read every page of every file in `docs/`, including all tables. The PDFs are the highest authority; `docs/NIGHT_WATCH_SPEC.md` is the requirement checklist.
- Stack: Python 3.11+, FastAPI, `asyncio`, in-memory state, one process, one worker, Gemini API (key and model from env vars), Docker.
- Cover every checklist ID with code and a test. End each phase with a table: `ID | file | test | PASS/FAIL`. Never mark `PASS` without running the test.
- Never invent fraud logic or fields. No hardcoding of Night 0. No secrets in git.
- Report ambiguities instead of guessing.
- Re-read this file (`docs/RULES.md`) before every phase.
