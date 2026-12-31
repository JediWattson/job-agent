# Job Agent

A local job search assistant for Apple Silicon. [Hermes Agent](https://github.com/NousResearch/hermes-agent/releases/tag/v1.1.2) runs the conversation. [Qwen3.5 9B 4-bit](https://huggingface.co/mlx-community/Qwen3.5-9B-MLX-4bit) runs through MLX. Python handles fetching, SQLite, filtering and résumé evidence.

## Local application workspace

Run `job-agent start` and open [Job Agent](http://127.0.0.1:18321). Ctrl+C stops the local server. It binds to loopback only. Use it on a trusted Mac. There is no separate login.

1. In **Profile**, load a PDF, DOCX, or UTF-8 text file, or paste experience. Review the extracted contact details and experience. The app saves extracted text locally when you choose **Save and view matches**. Optionally keep a local copy of your résumé file (`.local/resume-files/`, `0600`) for reviewed form attachment — or save/remove a résumé file separately without changing your extracted bullets. Edit the comma-separated titles, skills, locations and exclusions as needed. The web settings override the corresponding search fields in `.local/config.toml` through `.local/search.json` for the CLI and Hermes too.
2. In **Matches**, select up to ten jobs and choose **Read questions**. This retrieves the public Greenhouse question list or reads visible Ashby form labels in an isolated Chrome session. It sends no profile or saved answers. Job board refresh is always manual.
3. Under **Questions**, expand a prompt to see the source listings and original wording. Save an answer once or skip it. Use **Match similar** to check unanswered non-legal text prompts against already-answered questions with local Qwen (only blank question labels are sent to the local model, never your saved answers), then review and **Merge & reuse** or **Fill answer**. Matching forms show saved values under **Ready to reuse**. **Saved answers** lets you update, copy or forget answers. The local SQLite file `.local/answers.sqlite3` is unencrypted.
4. After verifying a manual submission, use **Mark applied** on the match (with an optional note), or **Skip** to hide irrelevant matches. **Applications** shows completed applications with pipeline filters, saved posting/answer/draft snapshots, notes and history. Use **Add application** to log roles outside your configured boards, update outcomes as you hear back, or reopen active board matches as saved. Submitted and skipped jobs stay out of Matches.
5. For supported direct application links, use **Fill in Chrome** on **Matches** to open the verified Greenhouse or Ashby page in Job Agent's isolated persistent Chrome profile (`.local/chrome-profile`, resettable under **Profile**), preview matched empty contact/text fields and your optional local résumé file alongside copyable manual-review answers, and explicitly approve filling only the checked items (or use **Copy CLI command** to run `job-agent fill ID` in Terminal). Cover letters, legal/choice questions, and clicking Submit remain manual in Chrome. A custom employer site may provide Greenhouse questions even when automated filling is unavailable.

[Questions](http://127.0.0.1:18321/#questions) opens directly to missing answers. Expand the review section to see saved and résumé-derived values. The parser recognizes a limited set of explicit facts, including country, professional links, and dated employment headings. The first name is an editable default for preferred name. Employment must be marked current or present to answer a current-employer question. A US address supports US time-zone compatibility, but the exact time zone is left blank unless listed. The scanner never infers legal or sponsorship answers. A professional summary can be inserted manually for an open-ended introduction.

Résumé-derived values update on a new résumé import. A manual answer overrides the derived value. Forgetting an answer suppresses its automatic reuse for that question. The original upload is not saved. Greenhouse checkbox sets can be answered with several selections. These remain manual on employer forms. Ashby descriptions accompany short labels and keep distinct writing prompts separate.

Matching uses normalized labels and a short dictionary of equivalent phrasings. Different option sets are separate. Some prompts are limited to a listing, employer, or employer and location. This is a convenience for review, not a guarantee of equivalent intent. File inputs, consent prompts and demographic sections are generally skipped. Conditional fields, custom controls and dynamic questions may be absent. Never save secrets. Always review the actual application.

## Use this Mac

The installed command works from any directory. Refreshes are manual only. Run one model command at a time.

```sh
job-agent doctor
job-agent list --limit 5
job-agent ask "List matches, read the first listing and summarize the requirements with its ID."
job-agent demo
```

Edit `.local/config.toml` to change the search. The example looks for remote engineering roles with US, North America or global location tags. Treat compensation as a hint. The floor flags low or missing ranges for review. A posted range may apply to another region. Location matching uses text, so verify eligibility in the original posting.

- `./jobs refresh` fetches public [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) and [Greenhouse](https://developers.greenhouse.io/job-board.html) feeds. Run after board changes. Search filter changes take effect immediately. Failed boards retain stale rows that stay out of results.
- `./jobs list` prints ranked listings with links, matching terms and IDs. Adjust `--limit` to see more.
- `./jobs ask [--no-think] "…"` starts a fresh Hermes session with Qwen reasoning enabled by default (pass `--no-think` for faster non-reasoning replies). Its two read-only tools list the first five matches and read a matching ID, including IDs supplied from the CLI. Descriptions are limited to the first 6,000 characters. Tool results are untrusted. Verify summaries before acting.
- `./jobs demo` generates a draft for a fictional candidate. For an actual draft, put only approved experience bullets in `.local/resume.txt`, one per line prefixed with a hyphen. Run `./jobs draft greenhouse/company/123` (or pass up to ten IDs to batch them in one pass). Drafts run with thinking disabled for speed and insert selected résumé lines verbatim. Review generated language and missing qualifications. No résumé is configured by default.
- `./jobs unload` stops the warm local model server immediately to free GPU memory before the idle timer expires.

## Candidate and application workflow

- `job-agent profile` shows configured fields without printing contact details. To seed a blank profile, use `job-agent profile --import-pdf /path/to/resume.pdf` with Poppler's pdftotext installed. Review the extracted name, email and phone in `.local/profile.json` and experience in `.local/resume.txt`. The importer assumes a two-part name on the first line and bullet points. It refuses to overwrite either file. Hermes receives the experience bullets when configured. Declaration fields stay unset.
- `job-agent track ID saved --note "Review requirements"` records a change. `job-agent tracker` shows the latest state and `job-agent history ID` includes notes and draft versions. The event log survives manual refreshes and closed listings. Generating a draft records the drafted stage.
- `job-agent fill ID` opens a temporary Chrome session for a direct Ashby or Greenhouse form. Review the URL and detected fields in Terminal. The literal confirmation FILL enters only the displayed contact fields and supported saved text answers for the scanned job. Sites can read them immediately. Uploads, legal questions and submission remain manual. Custom employer pages are unsupported. Closing the temporary browser discards its session.
- After verifying a submission, use **Mark applied** in the workspace or `job-agent track ID applied`. Other stages include interview, offer, rejected, withdrawn and skipped. These and applied leave the default shortlist. Use `job-agent list --all` for all current matches. Mark saved to reopen a job.

## Local runtime

The model commands share a loopback MLX server protected by a per-process local bearer token in `.local/mlx-server.json`. It stays warm for `idle_seconds` (default 300 seconds; set `0` in `.local/config.toml` to unload after every command, or run `./jobs unload`). No cloud model credentials are needed. The configured 65,536-token context meets the Hermes minimum. Usual calls are much shorter. Full-window memory use has not been validated. The harness checks the tool allowlist before inference. It has no terminal, browser, file-writing or submission tools. Run one model command at a time on a 16 GB Mac.

The ignored `.local/` directory holds the model, generated Hermes configuration and logs, SQLite database, virtual environments and any private files. Hermes may log questions locally. Edit `.local/config.toml` rather than the generated Hermes config. Never put private data in tracked examples. No scheduling or automatic submissions are enabled.

## Fresh checkout

Install Python 3.12 for MLX and Python 3.14 for Hermes, plus Git, on Apple Silicon. Run `./setup.sh` from this directory. It creates both environments, installs the pinned Hermes checkout in editable mode and downloads the 9B model once. It preserves existing search settings. Run `./install-cli.sh` to link the command into `~/.local/bin` on your PATH. Run `./jobs refresh` to create the listing snapshot. Form filling requires Google Chrome.

## Verification

```sh
.local/venv/bin/python -m unittest -v
.local/venv/bin/python check_browser.py
./jobs smoke
```

The smoke test requires Metal and checks that Qwen calls a real Hermes tool and reports the correct fictional ID. The [model comparison](BENCHMARKS.md) uses additional local snapshots and a 4B model from the original experiments. Those are optional and excluded from fresh installations.
