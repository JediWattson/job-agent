"""Tests for posttrain_data.py and train_lora.py (zgng.mlx_lora drop-in integration)."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten
from mlx_lm.tuner.utils import linear_to_lora_layers, load_adapters as mlx_lm_load_adapters
from zgng.mlx_lora import EWCState, consolidate_ewc

import jobs
import posttrain_data as pd
import posttrain_eval as pe
import train_lora as tl


class _TinyBlock(nn.Module):
    def __init__(self, d=32, d_ff=64):
        super().__init__()
        self.q_proj = nn.Linear(d, d, bias=False)
        self.o_proj = nn.Linear(d, d, bias=False)
        self.up_proj = nn.Linear(d, d_ff, bias=False)
        self.down_proj = nn.Linear(d_ff, d, bias=False)

    def __call__(self, x):
        h = self.o_proj(nn.gelu(self.q_proj(x)))
        x = x + h
        return x + self.down_proj(nn.gelu(self.up_proj(x)))


class _TinyLM(nn.Module):
    def __init__(self, vocab=48, d=32, d_ff=64, n_layers=3):
        super().__init__()
        self.embed = nn.Embedding(vocab, d)
        self.layers = [_TinyBlock(d, d_ff) for _ in range(n_layers)]
        self.lm_head = nn.Linear(d, vocab, bias=False)

    def __call__(self, x):
        h = self.embed(x)
        for layer in self.layers:
            h = layer(h)
        return self.lm_head(h)


class _StubTokenizer:
    eos_token_id = 2
    pad_token_id = 0

    def apply_chat_template(self, messages, *, tokenize=False, add_generation_prompt=True, enable_thinking=False):
        parts = [f"<{m['role']}>{m['content']}</{m['role']}>" for m in messages]
        if add_generation_prompt:
            parts.append("<assistant>")
        return "".join(parts)

    def encode(self, text, add_special_tokens=False):
        return [3 + (ord(ch) % 40) for ch in text]


class PosttrainDataTests(unittest.TestCase):
    def test_zero_eval_leakage_and_all_tasks_verified(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            out = Path(tmp) / "out"
            data.mkdir()

            # Seed fake DB with both an EVAL_BOARDS employer and a train employer.
            eval_source = sorted(pe.EVAL_BOARDS)[0]
            eval_marker = "SECRET_EVAL_BOARD_PROSE_MUST_NOT_APPEAR"
            train_marker = "TRAIN_BOARD_PROSE_FOR_LONG_CONTEXT"
            rows = [
                {
                    "id": f"{eval_source}/1",
                    "source": eval_source,
                    "company": "EvalCorp",
                    "title": "Senior Engineer",
                    "location": "Remote US",
                    "url": "https://example.com/1",
                    "description": (eval_marker + " ") * 40,
                    "pay": "",
                    "ceiling": 0,
                    "date": "2026-04-01",
                },
                {
                    "id": "greenhouse/traincorp/2",
                    "source": "greenhouse/traincorp",
                    "company": "TrainCorp",
                    "title": "Senior Backend Engineer",
                    "location": "Remote US",
                    "url": "https://example.com/2",
                    "description": ("We build developer tooling and reliable storage systems across distributed teams. " + train_marker + " ") * 12,
                    "pay": "",
                    "ceiling": 0,
                    "date": "2026-04-01",
                },
            ]
            jobs.save(rows, data / "jobs.sqlite3")

            manifest = pd.build_datasets(out, data=data, seed=7)
            self.assertGreater(manifest["train_count"], 200)
            self.assertGreater(manifest["valid_count"], 20)
            self.assertGreater(manifest["calib_count"], 20)
            self.assertEqual(manifest["train_postings_used"], 1)
            self.assertEqual(
                set(manifest["tasks"].keys()),
                {"screen", "answer", "evidence", "extract", "match_questions", "verify_form", "draft", "agent_fill"},
            )
            # Profile keys must be strictly disjoint from held-out eval profiles.
            self.assertTrue(set(pd.TRAIN_PROFILES).isdisjoint(set(pe.PROFILES)))

            all_text = (out / "train.jsonl").read_text() + (out / "valid.jsonl").read_text()
            self.assertNotIn(eval_marker, all_text)
            self.assertIn(train_marker, all_text)


class TrainLoraTests(unittest.TestCase):
    def test_encode_and_prompt_masking(self):
        tok = _StubTokenizer()
        msgs = [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "U"},
            {"role": "assistant", "content": "OK"},
        ]
        toks, prompt_len = tl.encode_chat_example(tok, msgs, max_seq_length=256)
        self.assertEqual(toks[-1], tok.eos_token_id)
        # Assistant tokens are 'O', 'K', EOS -> 3 tokens
        self.assertEqual(len(toks) - prompt_len, 3)

        inputs, targets, lmask, vmask = tl.make_batch([(toks, prompt_len)], pad_id=0, mask_prompt=True)
        self.assertIsNone(vmask)  # unpadded batch_size=1
        self.assertEqual(int(mx.sum(lmask).item()), 3)
        # All prompt target positions must have weight 0
        self.assertEqual(float(mx.sum(lmask[0, : prompt_len - 1]).item()), 0.0)
        # Assistant target positions must have weight 1
        self.assertEqual(float(mx.sum(lmask[0, prompt_len - 1 :]).item()), 3.0)
        self.assertEqual(int(targets[0, -1].item()), tok.eos_token_id)

    def test_all_optimizers_step_freeze_base_and_roundtrip_mlx_lm(self):
        mx.random.seed(0)
        batch_x = mx.random.randint(1, 48, shape=(2, 12))
        batch_y = mx.random.randint(1, 48, shape=(2, 12))
        lmask = mx.concatenate([mx.zeros((2, 6)), mx.ones((2, 6))], axis=1)

        for opt_kind in tl.OPTIMIZERS:
            with self.subTest(optimizer=opt_kind), TemporaryDirectory() as tmp:
                mx.random.seed(123)
                model = _TinyLM()
                mx.eval(model.parameters())
                base_embed_before = mx.array(model.embed.weight)
                base_q0_before = mx.array(model.layers[0].q_proj.weight)

                model.freeze()
                lora_cfg = {"rank": 4, "scale": 8.0, "dropout": 0.0, "keys": ["q_proj", "o_proj", "up_proj", "down_proj"]}
                num_layers = 2
                linear_to_lora_layers(model, num_layers, lora_cfg)

                lr_sched = tl.make_lr_schedule(5e-3, total_steps=6, warmup_steps=1)
                opt = tl.build_optimizer(
                    opt_kind,
                    model,
                    lr_schedule=lr_sched,
                    factor_mode="hybrid",
                    max_factor_dim=32,  # forces 64-dim MLP factor to degrade to I like d_ff on Qwen
                    cov_freq=1,
                    eig_freq=2,
                )
                ctx = getattr(opt, "ctx", None)
                loss_and_grad = nn.value_and_grad(model, tl.sft_loss)

                losses = []
                for step in range(1, 7):
                    if ctx is not None:
                        with ctx.capture(enabled=opt.should_capture(step)):
                            loss, grads = loss_and_grad(model, batch_x, batch_y, lmask)
                    else:
                        loss, grads = loss_and_grad(model, batch_x, batch_y, lmask)
                    grads, _ = optim.clip_grad_norm(grads, 1.0)
                    opt.update(model, grads)
                    mx.eval(loss, model.trainable_parameters(), opt.state)
                    losses.append(float(loss.item()))

                self.assertTrue(all(mx.isfinite(mx.array(losses)).tolist()))
                self.assertLess(losses[-1], losses[0], f"{opt_kind} did not reduce loss: {losses}")
                # Frozen base weights must remain untouched
                self.assertTrue(bool(mx.array_equal(model.embed.weight, base_embed_before).item()))
                self.assertTrue(bool(mx.array_equal(model.layers[0].q_proj.weight, base_q0_before).item()))

                # Save adapter and verify mlx_lm.tuner.utils.load_adapters() loads it cleanly
                # and reproduces identical logits!
                out_dir = Path(tmp) / f"adapter_{opt_kind}"
                tl.save_mlx_lm_adapter(model, out_dir, num_layers=num_layers, lora_cfg=lora_cfg)
                if ctx is not None:
                    with ctx.capture(enabled=False):
                        trained_logits = model(batch_x)
                else:
                    trained_logits = model(batch_x)
                mx.eval(trained_logits)

                mx.random.seed(123)
                fresh = _TinyLM()
                mx.eval(fresh.parameters())
                mlx_lm_load_adapters(fresh, str(out_dir))
                reloaded_logits = fresh(batch_x)
                mx.eval(reloaded_logits)
                max_diff = float(mx.max(mx.abs(trained_logits - reloaded_logits)).item())
                self.assertLess(max_diff, 1e-5, f"{opt_kind} reload logit mismatch: {max_diff}")

    def test_continual_ewc_gradient_and_post_polar_proximal(self):
        mx.random.seed(5)
        calib_x = [mx.random.randint(1, 48, shape=(2, 10)) for _ in range(3)]
        train_x = mx.random.randint(1, 48, shape=(2, 10))
        train_y = mx.random.randint(1, 48, shape=(2, 10))
        lmask = mx.ones((2, 10))

        for opt_kind, ewc_mode, placement in (
            ("kfac", "kfac_func", "gradient"),
            ("polar_kfac", "kfac_param", "proximal"),
        ):
            with self.subTest(opt_kind=opt_kind, ewc_mode=ewc_mode), TemporaryDirectory() as tmp:
                mx.random.seed(99)
                model = _TinyLM()
                model.freeze()
                linear_to_lora_layers(model, 2, {"rank": 4, "scale": 8.0, "dropout": 0.0, "keys": ["q_proj", "o_proj"]})

                ewc = consolidate_ewc(
                    model,
                    calib_x,
                    logits_fn=lambda m, b: m(b),
                    mode=ewc_mode,
                    lam=25.0,
                    factor_mode="hybrid",
                    max_factor_dim=32,
                )
                ewc_file = Path(tmp) / "stage1_ewc.safetensors"
                ewc.save(ewc_file)
                loaded_ewc = EWCState.load(ewc_file, lam=25.0)

                opt = tl.build_optimizer(
                    opt_kind,
                    model,
                    lr_schedule=tl.make_lr_schedule(1e-3, total_steps=4),
                    ewc=loaded_ewc,
                    ewc_placement="auto",
                    cov_freq=1,
                    eig_freq=2,
                )
                self.assertEqual(opt.ewc_placement, placement)
                loss_and_grad = nn.value_and_grad(model, tl.sft_loss)
                for step in range(1, 5):
                    with opt.ctx.capture(enabled=opt.should_capture(step)):
                        loss, grads = loss_and_grad(model, train_x, train_y, lmask)
                    opt.update(model, grads)
                    mx.eval(loss, model.trainable_parameters(), opt.state)
                    self.assertTrue(bool(mx.isfinite(loss).item()))

    def test_tail_sliced_logits_match_full_loss_and_gradients(self):
        class _Backbone(nn.Module):
            def __init__(self, vocab=48, d=16):
                super().__init__()
                self.embed_tokens = nn.Embedding(vocab, d)
                self.proj = nn.Linear(d, d, bias=False)

            def __call__(self, x):
                return self.proj(self.embed_tokens(x))

        class _TiedQwenStyle(nn.Module):
            def __init__(self):
                super().__init__()
                self.args = type("Args", (), {"tie_word_embeddings": True})()
                self.model = _Backbone()

            def __call__(self, x):
                return self.model.embed_tokens.as_linear(self.model(x))

        class _UntiedQwen35Style(nn.Module):
            def __init__(self):
                super().__init__()
                inner = nn.Module()
                inner.args = type("Args", (), {"tie_word_embeddings": False})()
                inner.model = _Backbone()
                inner.lm_head = nn.Linear(16, 48, bias=False)
                self.language_model = inner

            def __call__(self, x):
                return self.language_model.lm_head(self.language_model.model(x))

        mx.random.seed(7)
        x = mx.random.randint(1, 48, shape=(1, 16))
        y = mx.random.randint(1, 48, shape=(1, 16))
        start_idx = 11
        lmask = mx.concatenate([mx.zeros((1, start_idx)), mx.ones((1, 16 - start_idx))], axis=1)

        for cls in (_TiedQwenStyle, _UntiedQwen35Style):
            with self.subTest(model=cls.__name__):
                m = cls()
                mx.eval(m.parameters())
                vg = nn.value_and_grad(m, tl.sft_loss)
                loss_full, grads_full = vg(m, x, y, lmask, 0)
                loss_tail, grads_tail = vg(m, x, y, lmask, start_idx)
                mx.eval(loss_full, loss_tail, grads_full, grads_tail)
                self.assertAlmostEqual(float(loss_full.item()), float(loss_tail.item()), places=4)
                gf = dict(tree_flatten(grads_full))
                gt = dict(tree_flatten(grads_tail))
                self.assertEqual(set(gf), set(gt))
                for k in gf:
                    diff = float(mx.max(mx.abs(gf[k] - gt[k])).item())
                    self.assertLess(diff, 1e-4, f"{cls.__name__}.{k} grad diff={diff}")

    def test_configure_mlx_memory_respects_headroom(self):
        import inference
        calls = {}

        class _FakeMX:
            def device_info(self):
                return {
                    "memory_size": 16 * (1024 ** 3),
                    "max_recommended_working_set_size": 12 * (1024 ** 3),
                }

            def set_cache_limit(self, n):
                calls["cache"] = n

            def set_wired_limit(self, n):
                calls["wired"] = n

            def set_memory_limit(self, n):
                calls["mem"] = n

        applied = inference.configure_mlx_memory(_FakeMX(), cache_limit_mb=256, reserve_gb=7.0, memory_limit_gb=8.0)
        self.assertEqual(calls["cache"], 256 * 1024 * 1024)
        self.assertEqual(calls["wired"], 9 * (1024 ** 3))
        self.assertEqual(calls["mem"], 8 * (1024 ** 3))
        self.assertEqual(applied["wired_limit_bytes"], 9 * (1024 ** 3))


if __name__ == "__main__":
    unittest.main()
