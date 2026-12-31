"""Check structured extraction against six cached public postings."""
import json
from pathlib import Path
import sys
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

def main(name):
    model, tokenizer = load(str(ROOT / name))
    results = []
    for j in json.loads((ROOT / "initial.json").read_text()):
        key = j["id"].split("/")[-1]
        if key not in EXPECTED:
            continue
        now = time.perf_counter()
        msgs = [{"role":"system","content":RULES},{"role":"user","content":j["description"]}]
        prompt = tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True,
                                               enable_thinking=False)
        out = ""
        for token in stream_generate(model, tokenizer, prompt, max_tokens=110,
                                     sampler=make_sampler(temp=0)):
            out += token.text
        expected = dict(zip(("low","high","years"), EXPECTED[key]))
        try:
            ok = json.loads(out) == expected
        except ValueError:
            ok = False
        results.append(dict(id=j["id"], expected=expected, output=out, ok=ok, seconds=time.perf_counter()-now,
                            prompt=token.prompt_tokens, peak_mlx_gb=mx.get_peak_memory()/1e9))
        print(results[-1],flush=True)
    assert len(results) == len(EXPECTED)
    (ROOT / (name+"-postings.json")).write_text(json.dumps(results, indent=2))

if __name__ == "__main__":
    main(sys.argv[1])
