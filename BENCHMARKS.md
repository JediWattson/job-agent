# Local job agent model selection

Use [Qwen3.5 9B MLX 4-bit](https://huggingface.co/mlx-community/Qwen3.5-9B-MLX-4bit) for assisted shortlisting and drafting on this M5 with 16 GB of unified memory. The prototype runs text inference offline, one request at a time. It has no browser control or submission capability.

## Try it on this Mac

From the repository root in Terminal, generate a draft from the fictional sample profile and a cached job posting.

```sh
cd job_agent
.local/venv/bin/python inference.py < .local/benchmark.json
```

Input is JSON with string fields `company`, `title`, `description` and `resume`. Use a separate line starting with a bullet or hyphen for each résumé accomplishment. The model selects evidence IDs. Python inserts those lines verbatim and returns an assessment, draft and evidence for review. Check generated statements before use. No answer is transmitted to an employer. The model is unloaded when the process exits.

## Local measurements

| Trial | [Qwen3 4B Instruct 2507](https://huggingface.co/mlx-community/Qwen3-4B-Instruct-2507-4bit) | Qwen3.5 9B |
| --- | ---: | ---: |
| Weight files, GB | 2.26 | 5.95 |
| Peak process footprint, GB | 3.94 | 7.31 |
| Peak MLX allocation, GB | 3.17 | 6.46 |
| Median extraction time, loaded | 1.64 s | 3.05 s |
| Sample draft generation, loaded | 3.64 s | 7.27 s |
| Screening decisions | 7/10 | 7/10 |
| Application answers | 6/6 | 6/6 |
| Résumé evidence selection | 4/6 | 5/6 |
| Exact extraction from real postings | 3/6 | 5/6 |

Small, hand-scored sample with greedy decoding, thinking disabled, MLX 0.33.0 and MLX-LM 0.32.2. The 22 synthetic checks require an exact JSON object. Six separate employer postings require all three fields correct together, covering minimum years and both ends of the base pay range applicable to a Florida resident. These are test assumptions. No actual user salary floor or work eligibility was configured. The full-posting tests used about 1,000 to 1,900 prompt tokens. The peak footprint comes from macOS `/usr/bin/time -l`. MLX allocation overlaps with process memory. Do not add the two measurements.

Both models passed a case with unknown work authorization, confused total and base pay and missed an alternative to a degree. Both cited mentoring for management experience. Both missed an explicit mobile experience minimum on a role labeled frontend. The 9B model correctly withheld a salary listed only for other states. This sample supports assisted use, with limited evidence on generalization.

### Repeat the checks

The ignored `.local` directory contains the installed Python 3.12 environment, models, public posting snapshot, fictional test data and run reports. Commands below use these assets from the current checkout. The two model directories correspond to the linked models above, with revisions `50d427756c6b1b2fe0c0a10f67fbda1fc8e82c1b` (4B) and `938d8919941c6e7efd3c7150eff7fe9d12afa631` (9B).

```sh
for model in model qwen35-9b; do
  /usr/bin/time -l .local/venv/bin/python evaluate.py "$model"
  /usr/bin/time -l .local/venv/bin/python postings_eval.py "$model"
done
```
