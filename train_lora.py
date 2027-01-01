"""Drop-in MLX LoRA post-trainer for job-agent powered by zgng.mlx_lora.

Supports matched-config A/B runs across:
- adamw      (mlx.optimizers.AdamW with bias_correction=True baseline)
- kfac       (KFACLoRAOptimizer, exact custom-VJP tempered K-FAC Spectral-Zeta)
- polar_kfac (KFACLoRAOptimizer with 5-step Newton-Schulz Polar-KFAC)
- riemannian (KFACLoRAOptimizer hook-free ScaledGD / Riemannian LoRA)
- shampoo    (KFACLoRAOptimizer hook-free Kronecker gradient Shampoo)

Also supports continual post-training / anti-forgetting via EWCState
(gauge-invariant function-space kfac_func or post-polar proximal kfac_param)
and writes 100% mlx-lm-compatible adapters.safetensors + adapter_config.json
for direct use with inference.py, evaluate.py, postings_eval.py, and posttrain_eval.py.
"""
import argparse
import json
import math
import os
from pathlib import Path
import random
import time

import inference  # sets offline HF env vars before mlx_lm import
import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten, tree_map
from mlx_lm import load as mlx_load
from mlx_lm.tuner.trainer import grad_checkpoint as apply_grad_checkpoint
from mlx_lm.tuner.utils import linear_to_lora_layers
from zgng.mlx_lora import EWCState, KFACLoRAOptimizer, consolidate_ewc, save_adapters

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".local"
OPTIMIZERS = ("adamw", "kfac", "polar_kfac", "riemannian", "shampoo")


def load_jsonl(path):
    rows = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def encode_chat_example(tokenizer, messages, *, max_seq_length=1536, enable_thinking=False):
    """Encode a chat record identically to inference-time prompt formatting.

    Uses add_generation_prompt=True on the prompt prefix + raw assistant text + EOS
    so models whose chat templates inject empty <think> blocks on full conversations
    (e.g. Qwen3-4B-Instruct-2507) train on the exact non-thinking inference format.
    Returns (input_ids, prompt_len) where assistant tokens start at prompt_len.
    """
    if not isinstance(messages, list) or len(messages) < 2 or messages[-1].get("role") != "assistant":
        raise ValueError("Each record must end with an assistant message")
    prompt_text = tokenizer.apply_chat_template(
        messages[:-1],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=enable_thinking,
    )
    answer_text = str(messages[-1].get("content") or "")
    prompt_ids = tokenizer.encode(prompt_text, add_special_tokens=False)
    answer_ids = tokenizer.encode(answer_text, add_special_tokens=False)
    eos_id = tokenizer.eos_token_id
    if eos_id is not None and (not answer_ids or answer_ids[-1] != eos_id):
        answer_ids = answer_ids + [int(eos_id)]
    if not answer_ids:
        return None
    if len(prompt_ids) + len(answer_ids) > max_seq_length:
        # Preserve the full assistant answer whenever possible; trim excess prompt tail
        # or drop the example if even the answer doesn't fit cleanly.
        keep_prompt = max_seq_length - len(answer_ids)
        if keep_prompt < 32:
            return None
        prompt_ids = prompt_ids[:keep_prompt]
    return prompt_ids + answer_ids, len(prompt_ids)


def prepare_examples(tokenizer, records, *, max_seq_length=1536, enable_thinking=False):
    encoded = []
    skipped = 0
    for rec in records:
        item = encode_chat_example(
            tokenizer, rec["messages"],
            max_seq_length=max_seq_length,
            enable_thinking=enable_thinking,
        )
        if item is None:
            skipped += 1
        else:
            encoded.append(item)
    return encoded, skipped


def make_batch(items, pad_id=0, *, mask_prompt=True):
    """Collate (tokens, prompt_len) tuples into (inputs, targets, loss_mask, valid_mask)."""
    batch_size = len(items)
    max_len = max(len(toks) for toks, _ in items)
    seq_len = max_len - 1  # causal next-token prediction shift
    inputs = [[pad_id] * seq_len for _ in range(batch_size)]
    targets = [[0] * seq_len for _ in range(batch_size)]
    loss_mask = [[0.0] * seq_len for _ in range(batch_size)]
    valid_mask = [[0.0] * seq_len for _ in range(batch_size)]

    for i, (toks, prompt_len) in enumerate(items):
        n = len(toks) - 1
        inputs[i][:n] = toks[:-1]
        targets[i][:n] = toks[1:]
        for pos in range(n):
            valid_mask[i][pos] = 1.0
            # Position pos predicts token pos+1; assistant tokens have index >= prompt_len.
            if (not mask_prompt) or (pos + 1 >= prompt_len):
                loss_mask[i][pos] = 1.0

    in_arr = mx.array(inputs, dtype=mx.int32)
    tgt_arr = mx.array(targets, dtype=mx.int32)
    lmask = mx.array(loss_mask, dtype=mx.float32)
    # Only pass valid_mask to K-FAC capture when padding exists.
    has_pad = any(len(toks) != max_len for toks, _ in items)
    vmask = mx.array(valid_mask, dtype=mx.float32) if has_pad else None
    return in_arr, tgt_arr, lmask, vmask


def loss_start_index(items, *, mask_prompt=True):
    """Earliest causal position carrying non-zero loss weight for a collated batch."""
    if not mask_prompt or not items:
        return 0
    return max(0, min(int(prompt_len) - 1 for _, prompt_len in items))


def _forward_tail_logits(model, inputs, start_idx=0):
    """Project only hidden[:, start_idx:, :] through lm_head when supported.

    Skips materializing (B, prompt_len, vocab) logits and gradients on zero-weight
    prompt positions, cutting peak training memory by ~1.5-2.5 GB on Qwen3/3.5.
    """
    if start_idx <= 0:
        return model(inputs)
    lm = getattr(model, "language_model", model)
    backbone = getattr(lm, "model", None)
    args = getattr(lm, "args", None)
    if backbone is None or args is None:
        return model(inputs)[:, start_idx:, :]
    tie = bool(getattr(args, "tie_word_embeddings", False))
    if tie and hasattr(backbone, "embed_tokens") and hasattr(backbone.embed_tokens, "as_linear"):
        hidden = backbone(inputs)[:, start_idx:, :]
        return backbone.embed_tokens.as_linear(hidden)
    lm_head = getattr(lm, "lm_head", None)
    if not tie and lm_head is not None:
        hidden = backbone(inputs)[:, start_idx:, :]
        return lm_head(hidden)
    return model(inputs)[:, start_idx:, :]


def sft_loss(model, inputs, targets, loss_mask, start_idx=0):
    logits = _forward_tail_logits(model, inputs, start_idx=start_idx)
    if start_idx > 0:
        targets = targets[:, start_idx:]
        loss_mask = loss_mask[:, start_idx:]
    ce = nn.losses.cross_entropy(logits, targets, reduction="none")
    denom = mx.maximum(mx.sum(loss_mask), mx.array(1.0, dtype=mx.float32))
    return mx.sum(ce * loss_mask) / denom


def resolve_lora_keys(model, spec):
    """Resolve --lora-keys ('all', 'attn', or comma-separated) against model.layers."""
    available = set()
    for layer in model.layers:
        for name, mod in layer.named_modules():
            if name and isinstance(mod, (nn.Linear, nn.QuantizedLinear)):
                available.add(name)
    if spec == "all":
        return sorted(available)
    if spec == "attn":
        keys = sorted(k for k in available if "attn" in k)
        if not keys:
            raise ValueError(f"No attention linear keys found in {sorted(available)}")
        return keys
    requested = [k.strip() for k in spec.split(",") if k.strip()]
    missing = [k for k in requested if k not in available]
    if missing:
        raise ValueError(f"Unknown lora keys {missing}; available: {sorted(available)}")
    return requested


def make_lr_schedule(base_lr, total_steps, warmup_steps=0, min_lr_ratio=0.1):
    base_lr = float(base_lr)
    total_steps = max(int(total_steps), 1)
    warmup_steps = max(0, min(int(warmup_steps), total_steps - 1))
    min_lr = base_lr * float(min_lr_ratio)

    def schedule(step):
        s = step.astype(mx.float32) if isinstance(step, mx.array) else float(step)
        if warmup_steps > 0:
            warm = base_lr * ((s + 1.0) / float(warmup_steps))
            progress = mx.minimum(
                mx.maximum((s - float(warmup_steps)) / float(max(total_steps - warmup_steps, 1)), 0.0),
                1.0,
            )
            cosine = min_lr + 0.5 * (base_lr - min_lr) * (1.0 + mx.cos(math.pi * progress))
            return mx.where(s < float(warmup_steps), warm, cosine)
        progress = mx.minimum(mx.maximum(s / float(total_steps), 0.0), 1.0)
        return min_lr + 0.5 * (base_lr - min_lr) * (1.0 + mx.cos(math.pi * progress))

    return schedule


def build_optimizer(
    kind,
    model,
    *,
    lr_schedule,
    weight_decay=0.01,
    s=0.5,
    adaptive=False,
    damping=0.05,
    factor_mode="hybrid",
    max_factor_dim=2560,
    cov_freq=2,
    eig_freq=50,
    loraplus_ratio=1.0,
    ewc=None,
    ewc_placement="auto",
):
    if kind not in OPTIMIZERS:
        raise ValueError(f"Unknown optimizer {kind!r}; expected one of {OPTIMIZERS}")
    if kind == "adamw":
        if ewc is not None:
            raise ValueError("EWC consolidation requires a KFACLoRAOptimizer mode (kfac/polar_kfac/riemannian/shampoo)")
        return optim.AdamW(
            learning_rate=lr_schedule,
            weight_decay=weight_decay,
            bias_correction=True,
        )

    polar_orth = kind == "polar_kfac"
    mode = "kfac" if kind in ("kfac", "polar_kfac") else kind
    placement = ("proximal" if polar_orth else "gradient") if ewc_placement == "auto" else ewc_placement
    return KFACLoRAOptimizer(
        learning_rate=lr_schedule,
        model=model,
        mode=mode,
        s=s,
        adaptive=adaptive,
        damping=damping,
        factor_mode=factor_mode,
        max_factor_dim=max_factor_dim,
        cov_freq=cov_freq,
        eig_freq=eig_freq,
        weight_decay=weight_decay,
        loraplus_ratio=loraplus_ratio,
        polar_orth=polar_orth,
        ewc=ewc,
        ewc_placement=placement,
    )


def evaluate_loss(model, examples, *, batch_size=1, pad_id=0, mask_prompt=True, max_batches=32, ctx=None):
    if not examples:
        return None
    losses = []
    n_batches = min(max_batches, math.ceil(len(examples) / batch_size))
    for b in range(n_batches):
        chunk = examples[b * batch_size : (b + 1) * batch_size]
        inputs, targets, lmask, _ = make_batch(chunk, pad_id=pad_id, mask_prompt=mask_prompt)
        start_idx = loss_start_index(chunk, mask_prompt=mask_prompt)
        if ctx is not None:
            with ctx.capture(enabled=False):
                loss = sft_loss(model, inputs, targets, lmask, start_idx)
        else:
            loss = sft_loss(model, inputs, targets, lmask, start_idx)
        mx.eval(loss)
        losses.append(float(loss.item()))
    mx.clear_cache()
    return sum(losses) / len(losses) if losses else None


def save_mlx_lm_adapter(model, out_dir, *, num_layers, lora_cfg, extra_metadata=None):
    """Save adapters with both num_layers and lora_parameters so mlx_lm.load works drop-in."""
    adapter_cfg = {
        "fine_tune_type": "lora",
        "num_layers": int(num_layers),
        "lora_parameters": dict(lora_cfg),
    }
    return save_adapters(
        model,
        out_dir,
        config=adapter_cfg,
        extra_metadata=extra_metadata,
        lora_only=True,
    )


def train(args):
    mx.random.seed(args.seed)
    rng = random.Random(args.seed)
    mem_limits = inference.configure_mlx_memory(
        mx,
        cache_limit_mb=args.cache_limit_mb,
        reserve_gb=args.os_reserve_gb,
        memory_limit_gb=args.memory_limit_gb,
    )
    mx.reset_peak_memory()
    start = time.perf_counter()

    model_path = Path(args.model)
    if not model_path.is_dir():
        model_path = Path(args.data_dir) / args.model
    if not model_path.is_dir():
        raise SystemExit(f"Missing model directory: {model_path}")

    resume_path = None
    if args.resume_adapter:
        resume_path = inference.resolve_adapter(adapter_path=args.resume_adapter, data=Path(args.data_dir))
        if not Path(resume_path).is_dir():
            raise SystemExit(f"Missing resume adapter directory: {resume_path}")

    model, tokenizer = mlx_load(str(model_path), adapter_path=resume_path)
    model.freeze()

    if resume_path is not None:
        resumed_cfg = json.loads((Path(resume_path) / "adapter_config.json").read_text())
        eff_num_layers = int(resumed_cfg["num_layers"])
        lora_cfg = dict(resumed_cfg["lora_parameters"])
        # Unfreeze only the existing adapter leaves (lora_a / lora_b)
        for _, mod in model.named_modules():
            if hasattr(mod, "lora_a") and hasattr(mod, "lora_b"):
                mod.unfreeze(keys=["lora_a", "lora_b"], recurse=False)
    else:
        total_layers = len(model.layers)
        eff_num_layers = total_layers if args.num_layers <= 0 else min(args.num_layers, total_layers)
        keys = resolve_lora_keys(model, args.lora_keys)
        lora_cfg = {
            "rank": int(args.rank),
            "scale": float(args.scale),
            "dropout": float(args.dropout),
            "keys": keys,
        }
        linear_to_lora_layers(model, eff_num_layers, lora_cfg)

    if args.grad_checkpoint:
        apply_grad_checkpoint(model.layers[0])

    trainable_params = sum(v.size for _, v in tree_flatten(model.trainable_parameters()))
    pad_id = tokenizer.pad_token_id if tokenizer.pad_token_id is not None else (tokenizer.eos_token_id or 0)

    train_records = load_jsonl(args.train)
    valid_records = load_jsonl(args.valid) if args.valid and Path(args.valid).is_file() else []
    train_examples, train_skipped = prepare_examples(
        tokenizer, train_records, max_seq_length=args.max_seq_length, enable_thinking=args.think,
    )
    valid_examples, valid_skipped = prepare_examples(
        tokenizer, valid_records, max_seq_length=args.max_seq_length, enable_thinking=args.think,
    )
    if not train_examples:
        raise SystemExit("No usable training examples after tokenization/length filtering.")

    ewc = None
    if args.ewc_in:
        ewc = EWCState.load(args.ewc_in, lam=args.ewc_lam)

    lr_schedule = make_lr_schedule(args.lr, args.iters, warmup_steps=args.warmup_steps)
    optimizer = build_optimizer(
        args.optimizer,
        model,
        lr_schedule=lr_schedule,
        weight_decay=args.weight_decay,
        s=args.s,
        adaptive=args.adaptive,
        damping=args.damping,
        factor_mode=args.factor_mode,
        max_factor_dim=args.max_factor_dim,
        cov_freq=args.cov_freq,
        eig_freq=args.eig_freq,
        loraplus_ratio=args.loraplus_ratio,
        ewc=ewc,
        ewc_placement=args.ewc_placement,
    )
    ctx = getattr(optimizer, "ctx", None)

    loss_and_grad = nn.value_and_grad(model, sft_loss)
    mask_prompt = not args.no_mask_prompt
    grad_accum = max(1, int(args.grad_accum))

    init_val = evaluate_loss(
        model, valid_examples, batch_size=args.batch_size, pad_id=pad_id,
        mask_prompt=mask_prompt, max_batches=args.val_batches, ctx=ctx,
    )
    print(
        f"model={args.model} optimizer={args.optimizer} trainable={trainable_params:,} "
        f"layers={eff_num_layers} train={len(train_examples)} valid={len(valid_examples)} "
        f"init_val={init_val:.4f}" if init_val is not None else
        f"model={args.model} optimizer={args.optimizer} trainable={trainable_params:,} "
        f"layers={eff_num_layers} train={len(train_examples)}",
        flush=True,
    )

    order = list(range(len(train_examples)))
    rng.shuffle(order)
    cursor = 0

    def next_microbatch():
        nonlocal cursor
        chosen = []
        for _ in range(args.batch_size):
            if cursor >= len(order):
                rng.shuffle(order)
                cursor = 0
            chosen.append(train_examples[order[cursor]])
            cursor += 1
        return (*make_batch(chosen, pad_id=pad_id, mask_prompt=mask_prompt),
                loss_start_index(chosen, mask_prompt=mask_prompt))

    step_history = []
    val_history = ([{"step": 0, "val_loss": round(init_val, 6)}] if init_val is not None else [])
    train_start = time.perf_counter()

    for step in range(1, args.iters + 1):
        should_cap = bool(ctx is not None and optimizer.should_capture(step))
        accum_grads = None
        step_loss = 0.0

        for micro in range(grad_accum):
            inputs, targets, lmask, vmask, start_idx = next_microbatch()
            if ctx is not None:
                # Capture K-FAC covariances on micro-step 0 only (amortizes cost cleanly).
                cap_now = should_cap and (micro == 0)
                with ctx.capture(enabled=cap_now, token_mask=vmask):
                    loss, grads = loss_and_grad(model, inputs, targets, lmask, start_idx)
            else:
                loss, grads = loss_and_grad(model, inputs, targets, lmask, start_idx)

            if accum_grads is None:
                accum_grads = grads
            else:
                accum_grads = tree_map(lambda a, b: a + b, accum_grads, grads)
            mx.eval(loss, accum_grads)
            step_loss += float(loss.item())

        if grad_accum > 1:
            inv_ga = 1.0 / float(grad_accum)
            accum_grads = tree_map(lambda g: g * inv_ga, accum_grads)
            step_loss *= inv_ga

        if args.grad_clip > 0.0:
            accum_grads, grad_norm = optim.clip_grad_norm(accum_grads, args.grad_clip)
        else:
            grad_norm = mx.array(0.0)

        optimizer.update(model, accum_grads)
        mx.eval(model.trainable_parameters(), optimizer.state, grad_norm)
        if args.clear_cache_every > 0 and (step % args.clear_cache_every == 0):
            mx.clear_cache()

        elapsed = time.perf_counter() - train_start
        entry = {
            "step": step,
            "train_loss": round(step_loss, 6),
            "grad_norm": round(float(grad_norm.item()), 4),
            "elapsed_s": round(elapsed, 3),
        }
        if hasattr(optimizer, "last_stats") and optimizer.last_stats:
            entry["kfac_stats"] = {k: round(float(v), 6) for k, v in optimizer.last_stats.items()}
        step_history.append(entry)

        if step == 1 or step % args.report_every == 0 or step == args.iters:
            peak_gb = mx.get_peak_memory() / 1e9
            print(
                f"step {step:4d}/{args.iters} loss={step_loss:.4f} grad_norm={entry['grad_norm']:.3f} "
                f"peak={peak_gb:.2f}GB elapsed={elapsed:.1f}s",
                flush=True,
            )

        if valid_examples and args.eval_every > 0 and (step % args.eval_every == 0 or step == args.iters):
            val_loss = evaluate_loss(
                model, valid_examples, batch_size=args.batch_size, pad_id=pad_id,
                mask_prompt=mask_prompt, max_batches=args.val_batches, ctx=ctx,
            )
            if val_loss is not None:
                val_history.append({"step": step, "val_loss": round(val_loss, 6)})
                print(f"  -> step {step:4d} val_loss={val_loss:.4f}", flush=True)

    train_seconds = time.perf_counter() - train_start
    peak_gb = mx.get_peak_memory() / 1e9

    ewc_saved = None
    if args.ewc_out:
        if args.ewc_calib and Path(args.ewc_calib).is_file():
            calib_records = load_jsonl(args.ewc_calib)
            calib_examples, _ = prepare_examples(
                tokenizer, calib_records, max_seq_length=args.max_seq_length, enable_thinking=args.think,
            )
            calib_batches = []
            for i in range(0, len(calib_examples), args.batch_size):
                chunk = calib_examples[i : i + args.batch_size]
                in_arr, _, _, _ = make_batch(chunk, pad_id=pad_id, mask_prompt=mask_prompt)
                calib_batches.append((in_arr, loss_start_index(chunk, mask_prompt=mask_prompt)))

            def _calib_logits(m, batch):
                in_arr, s_idx = batch
                return _forward_tail_logits(m, in_arr, start_idx=s_idx)

            ewc_state = consolidate_ewc(
                model,
                calib_batches,
                logits_fn=_calib_logits,
                mode=args.ewc_mode,
                lam=args.ewc_lam,
                factor_mode=args.factor_mode,
                max_factor_dim=args.max_factor_dim,
                ctx=ctx,
                max_batches=args.ewc_calib_batches,
            )
            mx.clear_cache()
        elif hasattr(optimizer, "snapshot_ewc"):
            ewc_state = optimizer.snapshot_ewc(model, mode=args.ewc_mode, lam=args.ewc_lam)
        else:
            raise SystemExit("--ewc-out with adamw requires --ewc-calib")
        ewc_saved = str(ewc_state.save(args.ewc_out))
        print(f"saved EWC state ({args.ewc_mode}) -> {ewc_saved}", flush=True)

    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = Path(args.data_dir) / out_dir

    metrics = {
        "model": args.model,
        "resume_adapter": resume_path,
        "optimizer": args.optimizer,
        "seed": args.seed,
        "iters": args.iters,
        "batch_size": args.batch_size,
        "grad_accum": grad_accum,
        "max_seq_length": args.max_seq_length,
        "mask_prompt": mask_prompt,
        "lr": args.lr,
        "warmup_steps": args.warmup_steps,
        "weight_decay": args.weight_decay,
        "num_layers": eff_num_layers,
        "lora_parameters": lora_cfg,
        "trainable_params": trainable_params,
        "kfac": {
            "s": args.s,
            "adaptive": args.adaptive,
            "damping": args.damping,
            "factor_mode": args.factor_mode,
            "max_factor_dim": args.max_factor_dim,
            "cov_freq": args.cov_freq,
            "eig_freq": args.eig_freq,
            "loraplus_ratio": args.loraplus_ratio,
        },
        "ewc_in": args.ewc_in,
        "ewc_out": ewc_saved,
        "grad_checkpoint": bool(args.grad_checkpoint),
        "memory_limits": mem_limits,
        "train_examples": len(train_examples),
        "train_skipped": train_skipped,
        "valid_examples": len(valid_examples),
        "valid_skipped": valid_skipped,
        "train_seconds": round(train_seconds, 2),
        "sec_per_step": round(train_seconds / max(args.iters, 1), 3),
        "total_seconds": round(time.perf_counter() - start, 2),
        "peak_mlx_gb": round(peak_gb, 3),
        "init_val_loss": val_history[0]["val_loss"] if val_history else None,
        "final_val_loss": val_history[-1]["val_loss"] if val_history else None,
        "final_train_loss": step_history[-1]["train_loss"] if step_history else None,
        "val_history": val_history,
        "step_history": step_history,
    }

    os.umask(0o077)
    save_mlx_lm_adapter(
        model,
        out_dir,
        num_layers=eff_num_layers,
        lora_cfg=lora_cfg,
        extra_metadata={
            "optimizer": args.optimizer,
            "lr": args.lr,
            "iters": args.iters,
            "seed": args.seed,
            "final_val_loss": metrics["final_val_loss"],
        },
    )
    (out_dir / "train_metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
    print(json.dumps({
        "out": str(out_dir),
        "optimizer": args.optimizer,
        "train_seconds": metrics["train_seconds"],
        "sec_per_step": metrics["sec_per_step"],
        "peak_mlx_gb": metrics["peak_mlx_gb"],
        "init_val_loss": metrics["init_val_loss"],
        "final_val_loss": metrics["final_val_loss"],
    }, indent=2))
    return metrics


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", help="Local model name under .local/ (e.g. model or qwen35-9b) or path")
    parser.add_argument("--train", required=True, help="Path to train.jsonl")
    parser.add_argument("--valid", default=None, help="Path to valid.jsonl")
    parser.add_argument("--out", required=True, help="Output adapter directory (relative to .local/ or absolute)")
    parser.add_argument("--data-dir", default=str(DATA))
    parser.add_argument("--resume-adapter", default=None, help="Existing adapter dir to continue training from")
    parser.add_argument("--optimizer", choices=OPTIMIZERS, default="kfac")
    parser.add_argument("--iters", type=int, default=120)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--grad-accum", type=int, default=4)
    parser.add_argument("--max-seq-length", type=int, default=1280)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--warmup-steps", type=int, default=10)
    parser.add_argument("--weight-decay", type=float, default=0.01)
    parser.add_argument("--grad-clip", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--num-layers", type=int, default=16, help="Last N layers to LoRA-wrap (<=0 for all)")
    parser.add_argument("--lora-keys", default="all", help="'all', 'attn', or comma-separated layer keys")
    parser.add_argument("--rank", type=int, default=8)
    parser.add_argument("--scale", type=float, default=20.0)
    parser.add_argument("--dropout", type=float, default=0.0)
    parser.add_argument("--grad-checkpoint", action=argparse.BooleanOptionalAction, default=True,
                        help="Enable activation checkpointing (default: on for 16 GB safety)")
    parser.add_argument("--cache-limit-mb", type=int, default=inference.DEFAULT_CACHE_LIMIT_MB,
                        help="Cap MLX Metal buffer cache size in MB (default: 256)")
    parser.add_argument("--os-reserve-gb", type=float, default=inference.DEFAULT_OS_RESERVE_GB,
                        help="Reserve this much RAM for macOS/desktop apps when capping wired memory")
    parser.add_argument("--memory-limit-gb", type=float, default=None,
                        help="Optional soft MLX memory limit in GB")
    parser.add_argument("--clear-cache-every", type=int, default=1,
                        help="Call mx.clear_cache() every N steps (default: 1)")
    parser.add_argument("--no-mask-prompt", action="store_true")
    parser.add_argument("--think", action="store_true")
    # K-FAC Spectral-Zeta options (zgng.mlx_lora)
    parser.add_argument("--s", type=float, default=0.5)
    parser.add_argument("--adaptive", action="store_true")
    parser.add_argument("--damping", type=float, default=0.05)
    parser.add_argument("--factor-mode", choices=("full", "hybrid", "bottleneck"), default="bottleneck")
    parser.add_argument("--max-factor-dim", type=int, default=2560)
    parser.add_argument("--cov-freq", type=int, default=2)
    parser.add_argument("--eig-freq", type=int, default=50)
    parser.add_argument("--loraplus-ratio", type=float, default=1.0)
    # Continual post-training / anti-forgetting (EWCState)
    parser.add_argument("--ewc-in", default=None, help="Load EWCState .safetensors for continual consolidation")
    parser.add_argument("--ewc-out", default=None, help="Save EWCState .safetensors after training")
    parser.add_argument("--ewc-calib", default=None, help="Calibration JSONL for predictive-KL consolidate_ewc")
    parser.add_argument("--ewc-calib-batches", type=int, default=16)
    parser.add_argument("--ewc-mode", choices=("diag", "kfac_param", "kfac_func"), default="kfac_func")
    parser.add_argument("--ewc-lam", type=float, default=20.0)
    parser.add_argument("--ewc-placement", choices=("auto", "gradient", "proximal"), default="auto")
    # Logging / eval
    parser.add_argument("--report-every", type=int, default=10)
    parser.add_argument("--eval-every", type=int, default=30)
    parser.add_argument("--val-batches", type=int, default=24)
    return parser


def main():
    args = build_parser().parse_args()
    train(args)


if __name__ == "__main__":
    main()
