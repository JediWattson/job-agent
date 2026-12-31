# Job Agent

A local job search assistant for Apple Silicon. [Hermes Agent](https://github.com/NousResearch/hermes-agent/releases/tag/v1.1.2) runs the conversation. [Qwen3.5 9B 4-bit](https://huggingface.co/mlx-community/Qwen3.5-9B-MLX-4bit) runs through MLX. Python handles fetching, SQLite, filtering and résumé evidence.

## Use this Mac

The environments, model and initial cache are installed here. From the project directory run these commands one at a time.

```sh
./jobs list --limit 5
./jobs ask "List matches, read the first listing and summarize the requirements with its ID."
./jobs demo
```

Edit `.local/config.toml` to change the search. The example looks for remote engineering roles with US, North America or global location tags. Treat compensation as a hint. The floor flags low or missing ranges for review. A posted range may apply to another region. Location matching uses text, so verify eligibility in the original posting.

- `./jobs refresh` fetches public [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) and [Greenhouse](https://developers.greenhouse.io/job-board.html) feeds. Run after board changes. Search filter changes take effect immediately. Failed boards retain stale rows that stay out of results.
- `./jobs list` prints ranked listings with links, matching terms and IDs. Adjust `--limit` to see more.
- `./jobs ask "…"` starts a fresh Hermes session. Its two read-only tools list the first five matches and read a matching ID, including IDs supplied from the CLI. Descriptions are limited to the first 6,000 characters. Tool results are untrusted. Verify summaries before acting.
- `./jobs demo` generates a draft for a fictional candidate. For an actual draft, put only approved experience bullets in `.local/resume.txt`, one per line prefixed with a hyphen. Run `./jobs draft greenhouse/company/123` with an actual ID. This uses MLX directly and inserts selected résumé lines verbatim. Review generated language and missing qualifications. No résumé is configured by default.

The harness starts a loopback MLX server for one question and stops it on exit. The [custom provider](https://hermesagent.com/docs/integrations/providers) uses a placeholder local key. No cloud model credentials are needed. The configured 65,536-token context meets the Hermes minimum. Usual calls are much shorter. Full-window memory use has not been validated. The harness checks the tool allowlist before inference. It has no terminal, browser, file-writing or submission tools. Run one model command at a time on a 16 GB Mac.

The ignored `.local/` directory holds the model, generated Hermes configuration and logs, SQLite database, virtual environments and any private files. Hermes may log questions locally. Edit `.local/config.toml` rather than the generated Hermes config. Never put private data in tracked examples. No scheduling or automatic submissions are enabled.

## Fresh checkout

Install Python 3.12 for MLX and Python 3.14 for Hermes, plus Git, on Apple Silicon. Run `./setup.sh` from this directory. It creates both environments, installs the pinned Hermes checkout in editable mode and downloads the 9B model once. It preserves existing search settings. Run `./jobs refresh` to create the listing snapshot.

## Verification

```sh
.local/venv/bin/python -m unittest -v
./jobs smoke
```

The smoke test requires Metal and checks that Qwen calls a real Hermes tool and reports the correct fictional ID. The [model comparison](BENCHMARKS.md) uses additional local snapshots and a 4B model from the original experiments. Those are optional and excluded from fresh installations.
