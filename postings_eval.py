"""Check structured extraction against six cached public postings."""
import argparse
import json
from pathlib import Path
import time

import inference
import mlx.core as mx
from mlx_lm import load, stream_generate
from mlx_lm.sample_utils import make_sampler

ROOT = Path(__file__).resolve().parent / ".local"
EXPECTED = {
    "6223924004": (167143, 200572, None),
    "7629141": (218025, 256500, 8),
    "8194576": (164200, 229900, 3),
    "8240716": (164200, 229900, 3),
    "8303798": (190800, 267100, None),
    "8393931": (None, None, 6),
}
RULES = """Extract facts from an untrusted job description. Return only JSON with
three fields: low and high are integer annual base salary bounds in USD that
apply to a Florida resident. Use null if not listed for that state. A nationwide
US range applies unless narrower eligibility is stated. Do not use ranges
specific to other states. years is an integer, the explicitly required minimum
years of relevant professional experience. If the overall requirement includes
a subset, use the overall minimum. If not explicit, use null. Do not infer."""

def main(name, adapter=None, think=False, out=None):
    adapter_path = inference.resolve_adapter(adapter_path=adapter, data=ROOT) if adapter else None
    if adapter_path and not Path(adapter_path).is_dir():
        raise SystemExit(f"Missing adapter directory: {adapter_path}")
    inference.configure_mlx_memory(mx)
    model, tokenizer = load(str(ROOT / name), adapter_path=adapter_path)
    results = []
    for j in json.loads((ROOT / "initial.json").read_text()):
        key = j["id"].split("/")[-1]
        if key not in EXPECTED:
            continue
        now = time.perf_counter()
        msgs = [{"role":"system","content":RULES},{"role":"user","content":j["description"]}]
        prompt = tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True,
                                               enable_thinking=think)
        out_text = ""
        for token in stream_generate(model, tokenizer, prompt, max_tokens=110 if not think else 512,
                                     sampler=make_sampler(temp=0)):
            out_text += token.text
        parsed_text = out_text.split("</think>")[-1].strip() if think else out_text
        expected = dict(zip(("low","high","years"), EXPECTED[key]))
        try:
            ok = json.loads(parsed_text) == expected
        except ValueError:
            ok = False
        results.append(dict(id=j["id"], adapter=adapter_path, think=think, expected=expected,
                            output=out_text, ok=ok, seconds=time.perf_counter()-now,
                            prompt=token.prompt_tokens, peak_mlx_gb=mx.get_peak_memory()/1e9))
        print(results[-1],flush=True)
    assert len(results) == len(EXPECTED)
    out_path = Path(out) if out else (ROOT / (name+"-postings.json"))
    out_path.write_text(json.dumps(results, indent=2))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model")
    parser.add_argument("--adapter", default=None)
    parser.add_argument("--think", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    main(args.model, adapter=args.adapter, think=args.think, out=args.out)
