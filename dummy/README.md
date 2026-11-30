# Local RAG with Ollama

A minimal "chat with your documents" script. It runs entirely on your machine using Ollama, with no vector database. All settings are in `.env`.

## Files

```
rag-ollama/
├── rag.py             the script
├── .env               your settings (Ollama address, models, folders, chunking...)
├── example.env        template with the default settings; copy it to .env
├── bench.py           benchmark all installed models
├── bench_questions.json  benchmark questions with expected answers
├── requirements.txt   Python packages
└── docs/              your documents (create this folder)
```

## How it works

1. Reads every matching file in `DOCS_DIR` and splits it into chunks of up to `CHUNK_SIZE` characters, with neighboring chunks sharing `CHUNK_OVERLAP` characters. Markdown files are split at headings first.
2. Turns each chunk into a vector with `EMBED_MODEL`.
3. For each question, finds the `TOP_K` most similar chunks, skipping any that score below `MIN_SCORE`.
4. Sends those chunks to `CHAT_MODEL`, with `SYSTEM_PROMPT` telling it to answer only from them and cite the file name.

## Requirements

- Python 3.9+
- Ollama running locally or in Docker
- About 3 GB of VRAM for the default models

## Setup

```bash
# 1. Pull the models (if Ollama runs in Docker: docker exec -it <container> ollama pull ...)
ollama pull nomic-embed-text
ollama pull granite4.2:3b

# 2. Install Python packages
pip install -r requirements.txt

# 3. Add your documents
mkdir docs
# copy .txt or .md files into docs/

# 4. Create your settings file, then check at least OLLAMA_HOST and DOCS_DIR
cp example.env .env          # Windows: copy example.env .env
```

## Usage

```bash
python rag.py
```

Type a question at the `Question:` prompt. Press `Ctrl+C` to quit. The script prints the answer, then the files the retrieved chunks came from.

## Settings (`.env`)

| Variable | Default | What it does |
|---|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama's address. Use `http://ollama:11434` (your service name) if the script runs in another container on the same Docker network. |
| `OLLAMA_TIMEOUT` | `120` | Seconds to wait for Ollama before giving up |
| `CHAT_MODEL` | `granite4.2:3b` | Model that writes the answer. Try `qwen3:4b` or `llama3.2:3b`. |
| `EMBED_MODEL` | `nomic-embed-text` | Model that embeds chunks and questions |
| `EMBED_DOC_PREFIX` / `EMBED_QUERY_PREFIX` | `"search_document: "` / `"search_query: "` | Prefixes required by `nomic-embed-text`. Set both to `""` for other embedding models such as `embeddinggemma-2`. |
| `DOCS_DIR` | `./docs` | Documents folder. Relative paths are resolved from the script's folder. |
| `FILE_EXTENSIONS` | `.txt,.md` | Comma-separated list of file types to load |
| `RECURSIVE` | `true` | Also read files in subfolders |
| `FILE_ENCODING` | `utf-8` | Text encoding of your files |
| `CHUNK_SIZE` | `800` | Characters per chunk |
| `CHUNK_OVERLAP` | `200` | Characters shared by neighboring chunks (must be smaller than `CHUNK_SIZE`) |
| `CHUNK_BY_HEADINGS` | `true` | For Markdown files: start a new chunk at every heading, and put the heading at the top of each chunk. Keeps tables and rules with their section. Long sections are still cut at `CHUNK_SIZE`. |
| `TOP_K` | `4` | Chunks sent to the model per question (3–5 suits a 6 GB GPU) |
| `MIN_SCORE` | `0.3` | Minimum similarity score; lower chunks are dropped. Set to `0` to keep all. |
| `EMBED_BATCH_SIZE` | `32` | Chunks sent to Ollama per embedding request |
| `NUM_CTX` | `8192` | Context window in tokens. Higher values use more VRAM. |
| `TEMPERATURE` | `0.2` | Lower values give more literal answers |
| `NUM_PREDICT` | `512` | Maximum answer length in tokens. Stops a model that gets stuck repeating itself. `-1` means no limit. |
| `SYSTEM_PROMPT` | answer only from context... | Instructions given to the chat model |
| `SHOW_SCORES` | `false` | Print each retrieved chunk with its similarity score |

Any of these can also be set for a single run on the command line, which overrides `.env`:

```bash
CHAT_MODEL=qwen3:4b TOP_K=3 python rag.py
```

## Benchmarking (`bench.py`)

`bench.py` runs the same questions on every installed chat model and compares speed and accuracy.

```bash
python bench.py
```

What it does:

1. Lists installed models from Ollama and skips embedding-only models such as `nomic-embed-text`.
2. Retrieves the document chunks once per question, so every model gets exactly the same prompt.
3. For each model: loads it (and records the load time), asks every question `BENCH_RUNS` times, then unloads it so the next model has the whole GPU.
4. Prints a summary table and saves three files to `results/`:
   - `bench-<time>-summary.csv`: one row per model
   - `bench-<time>-runs.csv`: one row per question and run
   - `bench-<time>-answers.md`: every model's answer to every question, side by side, with the chunks that were retrieved for it. If every model fails a question, check the retrieved chunks first.

| Column | Meaning |
|---|---|
| `gpu_%` | Share of the model in VRAM. Below 100 means part of it runs on the CPU, which is much slower. |
| `load_s` | Time to load the model into memory |
| `accuracy` | Questions answered correctly (keyword check, see below) |
| `gen_tok_s` | Generation speed in tokens per second (median) |
| `prompt_tok_s` | How fast the prompt and context are read (median, first run of each question only, because repeats reuse Ollama's prompt cache) |
| `first_token_s` | Time until the answer starts (median, first runs only) |
| `answer_s` | Total time per answer (median) |
| `max_answer_s` | Slowest single answer. A big gap from `answer_s` means the model sometimes rambles or reasons at length. |
| `answer_tokens` | Median answer length in tokens |
| `cut_off` | Answers stopped by `NUM_PREDICT`. More than zero means the model sometimes runs on or loops. |

Benchmark settings in `.env`:

| Variable | Default | What it does |
|---|---|---|
| `BENCH_QUESTIONS` | `bench_questions.json` | Questions file |
| `BENCH_RUNS` | `1` | Repeats per question. Use 3 or more for steadier speed numbers. |
| `BENCH_RAG` | `true` | `false` asks the bare question with no documents, to test general chat speed |
| `BENCH_THINK` | `false` | Turns thinking on for models that support it. Slower, sometimes more accurate. |
| `BENCH_MODELS` | empty (all) | Only test these, e.g. `qwen3:4b,gemma3` |
| `BENCH_SKIP` | empty | Leave these out |
| `BENCH_RESULTS_DIR` | `results` | Where reports are saved |

The other settings (`NUM_CTX`, `TEMPERATURE`, `TOP_K`, `SYSTEM_PROMPT`...) are shared with `rag.py`, so the benchmark tests the setup you actually use.

### Questions file

Each question lists the words a correct answer must contain. `expect` is a list of groups: the answer must match **every** group, and a group matches if **any** of its alternatives appears as a whole word or phrase (not case-sensitive).

```json
{"question": "What are the Zamalek branch opening hours during Ramadan?",
 "expect": [["9:00", "9 am", "9am"], ["11:00", "11 pm", "11pm"]]}
```

The keyword check is a quick guide, not a judge. A model can phrase a right answer in a way the check misses, or mention the right number in a wrong sentence. Read `answers.md` before deciding between close models.

Press `Ctrl+C` during a run to stop and still save the results for the models finished so far.

## Testing it

- Ask something that's clearly in your docs. The answer should come from them and name the right file.
- Ask something that isn't in your docs. The model should say it doesn't know.
- Set `SHOW_SCORES=true` to see how relevant the retrieved chunks are, and use that to tune `MIN_SCORE`.
- Compare chat models and chunk sizes on the same questions.

## Troubleshooting

- **`Can't reach Ollama`**: Ollama isn't running, or `OLLAMA_HOST` is wrong. If Ollama is in Docker, check that the container maps port `11434`.
- **`model not found`**: pull the model first with `ollama pull <name>`.
- **`No relevant passages found`**: lower `MIN_SCORE`, or check that the question matches what's in your documents.
- **`Documents folder not found`**: create the folder, or fix `DOCS_DIR`.
- **`Skipping <file>: not utf-8 text`**: the file uses a different encoding. Convert it or change `FILE_ENCODING`.
- **Slow answers**: run `ollama ps` and check that it shows `100% GPU`. If it doesn't, lower `NUM_CTX` or use a smaller model.

## Limitations

- All documents are re-embedded every time the script starts. That's fine for a few dozen files. For more, store the vectors in Chroma or sqlite-vec.
- Only plain text is supported. PDFs and Word files need converting to text first.
