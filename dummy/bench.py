"""Benchmark every installed Ollama chat model on the same questions.

Speed numbers come from Ollama's own timings (eval_count / eval_duration, etc.).
Accuracy is a simple keyword check against bench_questions.json.
Settings are read from .env (see README.md, "Benchmarking").
"""
import csv
import json
import re
import statistics as st
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

import rag  # reuses .env loading, the Ollama client, chunking and embedding
from rag import env

HERE = Path(__file__).parent
QUESTIONS_FILE = HERE / env("BENCH_QUESTIONS", "bench_questions.json")
RUNS = env("BENCH_RUNS", 1, int)                    # repeats per question (speed averages)
USE_RAG = env("BENCH_RAG", "true", bool)            # false = ask the bare question, no documents
THINK = env("BENCH_THINK", "false", bool)           # thinking on/off for models that support it
ONLY = [m.strip() for m in env("BENCH_MODELS", "").split(",") if m.strip()]   # empty = all
SKIP = [m.strip() for m in env("BENCH_SKIP", "").split(",") if m.strip()]
RESULTS_DIR = HERE / env("BENCH_RESULTS_DIR", "results")
NS = 1e9
client = rag.client


def g(obj, key, default=None):
    """Read a field from an ollama response object or dict."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def chat_models():
    models = []
    for m in g(client.list(), "models", []):
        name = g(m, "model") or g(m, "name")
        if ONLY and name not in ONLY and name.split(":")[0] not in ONLY:
            continue
        if name in SKIP or name.split(":")[0] in SKIP:
            continue
        caps = set(g(client.show(name), "capabilities", None) or [])
        if caps and "completion" not in caps:
            print(f"  skipping {name} (embedding-only)")
            continue
        size_gb = (g(m, "size", 0) or 0) / 1e9
        models.append((name, caps, size_gb))
    return models


def passed(answer, expect):
    """Every group must match; a group matches if any alternative appears as a whole word/phrase."""
    a = answer.lower().replace("’", "'")
    hit = lambda alt: re.search(r"(?<!\w)" + re.escape(alt.lower().strip()) + r"(?!\w)", a)
    return all(any(hit(alt) for alt in group) for group in expect)


def build_prompts(questions):
    """Retrieve context once per question so every model gets identical input."""
    if not USE_RAG:
        return [[{"role": "user", "content": q["question"]}] for q in questions], None
    chunks = rag.load_chunks()
    print(f"Embedding {len(chunks)} chunks with {rag.EMBED_MODEL}...")
    vecs = rag.embed([rag.DOC_PREFIX + c for _, c in chunks])
    prompts, hits = [], []
    for q in questions:
        scores = vecs @ rag.embed([rag.QUERY_PREFIX + q["question"]])[0]
        top = [i for i in np.argsort(scores)[::-1][:rag.TOP_K] if scores[i] >= rag.MIN_SCORE]
        context = "\n\n".join(f"[{chunks[i][0]}]\n{chunks[i][1]}" for i in top) or "(no matching passages)"
        hits.append(", ".join(f"{chunks[i][0]} › {chunks[i][1].splitlines()[0].split(' > ')[-1][:50]} ({scores[i]:.2f})" for i in top) or "none")
        prompts.append([
            {"role": "system", "content": rag.SYSTEM_PROMPT},
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {q['question']}"},
        ])
    return prompts, hits


def gpu_share(name):
    for m in g(client.ps(), "models", []):
        if (g(m, "model") or g(m, "name")) == name:
            size, vram = g(m, "size", 0) or 0, g(m, "size_vram", 0) or 0
            return round(100 * vram / size) if size else None
    return None


def bench_model(name, caps, questions, prompts):
    opts = {"num_ctx": rag.NUM_CTX, "temperature": rag.TEMPERATURE, "num_predict": rag.NUM_PREDICT}
    extra = {"think": THINK} if "thinking" in caps else {}

    t = time.perf_counter()
    # load with the same num_ctx as the questions; a different num_ctx would force a reload
    warm = client.generate(model=name, prompt="", keep_alive="5m", options=opts)
    load_s = (g(warm, "load_duration", 0) or 0) / NS or (time.perf_counter() - t)
    gpu = gpu_share(name)

    rows = []
    for qi, (q, msgs) in enumerate(zip(questions, prompts)):
        for run in range(RUNS):
            try:
                r = client.chat(model=name, messages=msgs, options=opts, **extra)
            except Exception as e:
                print(f"    Q{qi + 1} error: {e}")
                rows.append({"model": name, "q": qi + 1, "run": run + 1, "error": str(e)})
                continue
            answer = g(g(r, "message"), "content", "") or ""
            ev, ev_d = g(r, "eval_count", 0) or 0, (g(r, "eval_duration", 0) or 0) / NS
            pe, pe_d = g(r, "prompt_eval_count", 0) or 0, (g(r, "prompt_eval_duration", 0) or 0) / NS
            rows.append({
                "model": name, "q": qi + 1, "run": run + 1,
                "correct": passed(answer, q["expect"]),
                "gen_tokens": ev, "gen_tok_s": round(ev / ev_d, 1) if ev_d else None,
                "prompt_tokens": pe, "prompt_tok_s": round(pe / pe_d, 1) if pe_d else None,
                "first_token_s": round(pe_d + (g(r, "load_duration", 0) or 0) / NS, 2),
                "total_s": round((g(r, "total_duration", 0) or 0) / NS, 2),
                "answer": answer.strip(),
            })
            rows[-1]["hit_limit"] = rag.NUM_PREDICT > 0 and ev >= rag.NUM_PREDICT
            mark = "✓" if rows[-1]["correct"] else "✗"
            if rows[-1]["hit_limit"]:
                mark += " (cut off at NUM_PREDICT)"
            print(f"    Q{qi + 1:<2} {mark}  {rows[-1]['gen_tok_s'] or '-':>6} tok/s  {rows[-1]['total_s']:>6}s")

    client.generate(model=name, prompt="", keep_alive=0)               # unload to free VRAM
    return rows, round(load_s, 2), gpu


def summarize(name, size_gb, rows, load_s, gpu, n_questions):
    ok = [r for r in rows if "error" not in r]
    def med(k, rows_=None):
        vals = [r[k] for r in (rows_ if rows_ is not None else ok) if r[k] is not None]
        return round(st.median(vals), 2) if vals else None
    # repeat runs reuse Ollama's cached prompt, which makes prompt speed look unrealistically high
    first = [r for r in ok if r["run"] == 1]
    # a question counts as correct if the majority of its runs were correct
    by_q = {}
    for r in ok:
        by_q.setdefault(r["q"], []).append(r["correct"])
    correct = sum(1 for v in by_q.values() if sum(v) > len(v) / 2)
    return {
        "model": name, "size_gb": round(size_gb, 1), "gpu_%": gpu, "load_s": load_s,
        "accuracy": f"{correct}/{n_questions}", "acc_pct": round(100 * correct / n_questions),
        "gen_tok_s": med("gen_tok_s"), "prompt_tok_s": med("prompt_tok_s", first),
        "first_token_s": med("first_token_s", first), "answer_s": med("total_s"),
        "answer_tokens": med("gen_tokens"), "max_answer_s": max((r["total_s"] for r in ok), default=None),
        "cut_off": sum(1 for r in ok if r.get("hit_limit")),
        "errors": len(rows) - len(ok),
    }


def print_table(summary):
    cols = ["model", "size_gb", "gpu_%", "load_s", "accuracy", "gen_tok_s", "prompt_tok_s", "first_token_s", "answer_s", "max_answer_s", "answer_tokens", "cut_off", "errors"]
    w = {c: max(len(c), *(len(str(s[c])) for s in summary)) for c in cols}
    print("\n" + "  ".join(c.ljust(w[c]) for c in cols))
    print("  ".join("-" * w[c] for c in cols))
    for s in summary:
        print("  ".join(str(s[c]).ljust(w[c]) for c in cols))


def write_reports(summary, all_rows, questions, hits, stamp):
    RESULTS_DIR.mkdir(exist_ok=True)
    base = RESULTS_DIR / f"bench-{stamp}"

    with open(f"{base}-summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0].keys()))
        w.writeheader(); w.writerows(summary)

    fields = ["model", "q", "run", "correct", "gen_tokens", "gen_tok_s", "prompt_tokens",
              "prompt_tok_s", "first_token_s", "total_s", "hit_limit", "error", "answer"]
    with open(f"{base}-runs.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader(); w.writerows(all_rows)

    lines = [f"# Benchmark {stamp}", "",
             f"Mode: {'RAG' if USE_RAG else 'plain chat'} · runs per question: {RUNS} · "
             f"num_ctx: {rag.NUM_CTX} · num_predict: {rag.NUM_PREDICT} · temperature: {rag.TEMPERATURE} · thinking: {THINK}", "",
             "| Model | Accuracy | Gen tok/s | First token (s) | Answer time (s) | Slowest answer (s) | Answer tokens | GPU % |",
             "|---|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['model']} | {s['accuracy']} | {s['gen_tok_s']} | {s['first_token_s']} | {s['answer_s']} | {s['max_answer_s']} | {s['answer_tokens']} | {s['gpu_%']} |")
    for qi, q in enumerate(questions, 1):
        lines += ["", f"## Q{qi}. {q['question']}"]
        if hits:
            lines.append(f"_Retrieved: {hits[qi - 1]}_")
        for r in all_rows:
            if r["q"] == qi and r["run"] == 1:
                runs = [x for x in all_rows if x["model"] == r["model"] and x["q"] == qi and "error" not in x]
                mark = "error" if "error" in r else f"{sum(x['correct'] for x in runs)}/{len(runs)} runs correct"
                text = r.get("answer") or r.get("error", "")
                lines.append(f"\n**{r['model']}** {mark}\n\n> " + text.replace("\n", "\n> "))
    Path(f"{base}-answers.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return base


def main():
    try:
        client.list()
    except Exception as e:
        sys.exit(f"Can't reach Ollama at {rag.OLLAMA_HOST} ({e}). Check OLLAMA_HOST in .env.")
    questions = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))

    print("Installed chat models:")
    models = chat_models()
    for name, caps, size in models:
        print(f"  {name:<28} {size:4.1f} GB  {', '.join(sorted(caps - {'completion'})) or '-'}")
    if not models:
        sys.exit("No chat models found (check BENCH_MODELS / BENCH_SKIP in .env).")

    prompts, hits = build_prompts(questions)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    summary, all_rows = [], []
    for i, (name, caps, size) in enumerate(models, 1):
        print(f"\n[{i}/{len(models)}] {name}")
        try:
            rows, load_s, gpu = bench_model(name, caps, questions, prompts)
        except KeyboardInterrupt:
            print("\nStopped. Writing results so far...")
            break
        except Exception as e:
            print(f"  failed: {e}")
            continue
        all_rows += rows
        summary.append(summarize(name, size, rows, load_s, gpu, len(questions)))

    if not summary:
        sys.exit("No results.")
    summary.sort(key=lambda s: (-s["acc_pct"], -(s["gen_tok_s"] or 0)))
    print_table(summary)
    base = write_reports(summary, all_rows, questions, hits, stamp)
    print(f"\nSaved: {base}-summary.csv, {base}-runs.csv, {base}-answers.md")


if __name__ == "__main__":
    main()
