"""Minimal local RAG with Ollama. All settings come from .env (see README.md)."""
import os
import sys
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from ollama import Client

load_dotenv(Path(__file__).with_name(".env"))


def env(name, default, cast=str):
    value = os.getenv(name, default)
    if cast is bool:
        return str(value).strip().lower() in ("1", "true", "yes", "on")
    try:
        return cast(value)
    except ValueError:
        sys.exit(f"Invalid value for {name} in .env: {value!r}")


OLLAMA_HOST = env("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_TIMEOUT = env("OLLAMA_TIMEOUT", 120, float)
CHAT_MODEL = env("CHAT_MODEL", "granite4.2:3b")
EMBED_MODEL = env("EMBED_MODEL", "nomic-embed-text")
DOC_PREFIX = os.getenv("EMBED_DOC_PREFIX", "search_document: ")
QUERY_PREFIX = os.getenv("EMBED_QUERY_PREFIX", "search_query: ")
DOCS_DIR = Path(env("DOCS_DIR", "./docs"))
EXTENSIONS = {e.strip().lower() for e in env("FILE_EXTENSIONS", ".txt,.md").split(",") if e.strip()}
RECURSIVE = env("RECURSIVE", "true", bool)
ENCODING = env("FILE_ENCODING", "utf-8")
CHUNK_SIZE = env("CHUNK_SIZE", 800, int)
CHUNK_OVERLAP = env("CHUNK_OVERLAP", 200, int)
TOP_K = env("TOP_K", 4, int)
MIN_SCORE = env("MIN_SCORE", 0.3, float)
BATCH = env("EMBED_BATCH_SIZE", 32, int)
NUM_CTX = env("NUM_CTX", 8192, int)
TEMPERATURE = env("TEMPERATURE", 0.2, float)
SYSTEM_PROMPT = env(
    "SYSTEM_PROMPT",
    "Answer ONLY from the provided context. If the answer is not in the context, "
    "say you don't know. Cite the file name for each fact.",
)
SHOW_SCORES = env("SHOW_SCORES", "false", bool)

if CHUNK_OVERLAP >= CHUNK_SIZE:
    sys.exit("CHUNK_OVERLAP must be smaller than CHUNK_SIZE in .env")

if not DOCS_DIR.is_absolute():
    DOCS_DIR = (Path(__file__).parent / DOCS_DIR).resolve()

client = Client(host=OLLAMA_HOST, timeout=OLLAMA_TIMEOUT)


def load_chunks():
    if not DOCS_DIR.is_dir():
        sys.exit(f"Documents folder not found: {DOCS_DIR} (set DOCS_DIR in .env)")
    files = DOCS_DIR.rglob("*") if RECURSIVE else DOCS_DIR.glob("*")
    chunks = []
    step = CHUNK_SIZE - CHUNK_OVERLAP
    for path in sorted(p for p in files if p.is_file() and p.suffix.lower() in EXTENSIONS):
        try:
            text = path.read_text(encoding=ENCODING)
        except UnicodeDecodeError:
            print(f"Skipping {path.name}: not {ENCODING} text")
            continue
        name = str(path.relative_to(DOCS_DIR))
        for i in range(0, max(len(text) - CHUNK_OVERLAP, 1), step):
            piece = text[i:i + CHUNK_SIZE].strip()
            if piece:
                chunks.append((name, piece))
    if not chunks:
        sys.exit(f"No {', '.join(sorted(EXTENSIONS))} files with text found in {DOCS_DIR}")
    return chunks


def embed(texts):
    out = []
    for i in range(0, len(texts), BATCH):
        out.extend(client.embed(model=EMBED_MODEL, input=texts[i:i + BATCH])["embeddings"])
    v = np.array(out, dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def main():
    try:
        client.list()
    except Exception as e:
        sys.exit(f"Can't reach Ollama at {OLLAMA_HOST} ({e}). Check OLLAMA_HOST in .env.")

    chunks = load_chunks()
    files = len({c[0] for c in chunks})
    print(f"Embedding {len(chunks)} chunks from {files} file(s) with {EMBED_MODEL}...")
    vecs = embed([DOC_PREFIX + c for _, c in chunks])
    print(f"Ready. Chat model: {CHAT_MODEL}. Ctrl+C to quit.")

    while True:
        try:
            q = input("\nQuestion: ").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            break
        if not q:
            continue

        scores = vecs @ embed([QUERY_PREFIX + q])[0]
        top = [i for i in np.argsort(scores)[::-1][:TOP_K] if scores[i] >= MIN_SCORE]
        if not top:
            print("\nNo relevant passages found in your documents (try lowering MIN_SCORE).")
            continue

        context = "\n\n".join(f"[{chunks[i][0]}]\n{chunks[i][1]}" for i in top)
        r = client.chat(
            model=CHAT_MODEL,
            options={"num_ctx": NUM_CTX, "temperature": TEMPERATURE},
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {q}"},
            ],
        )
        print("\n" + r["message"]["content"])
        if SHOW_SCORES:
            print("\nRetrieved:")
            for i in top:
                print(f"  {scores[i]:.3f}  {chunks[i][0]}")
        else:
            print("\nSources:", ", ".join(dict.fromkeys(chunks[i][0] for i in top)))


if __name__ == "__main__":
    main()
