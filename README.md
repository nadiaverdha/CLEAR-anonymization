# CLEAR-anonymization
## CLEAR: Comprehensible Learning for Entity Anonymization and Recognition 
![Alt text](assets/logo.png)


CLEAR learns interpretable regex-based extraction rules for Named Entity Recognition (NER) in German legal documents. It builds upon [RuleChef](https://github.com/KRLabsOrg/rulechef), an LLM-powered rule synthesis framework with an iterative refinement loop to produce rules that are human-readable, auditable, and accurate.


## How it works
1. **Synthesis** — given a batch of annotated sentences, an LLM generates regex rules covering the observed entity patterns
2. **Refinement** — rules are evaluated on a held-out set and iteratively improved based on false positives / false negatives
3. **Transfer** (optional) — rules learned on one dataset can be used as basis rules for training on a second dataset
### Installation
```bash
pip install -e .
```

Requires Python ≥ 3.10. Key dependencies: `rulechef`, `openai`, `pydantic`, `stanza`, `spacy`.

---
## Data

### LER Dataset

To download the LER dataset from HuggingFace in a json format inside the `data` folder:
```bash
python clear_anonymization/preprocess/preprocess_ler.py \
 --repository_id elenanereiss/german-ler \
 --output_dir data/ler/ler_data.json
```

### Other Datasets (Musterfall, FinDok)

| Split | File | Use |
|---|---|---|
| train | `{dataset}_train.conllu` | rule learning |
| dev | `{dataset}_val.conllu` | tuning, best batch selection, human feedback |
| test | `{dataset}_test.conllu` | final reporting only, never tuned on |

To store the dataset in a ConLL format inside the `data` folder. 

```bash
python clear_anonymization/preprocess/preprocess_data.py \
  --input_dir {datasetname}_TRAIN.zip \
  --output_dir data/{datasetname}/{datasetname}_train.conllu \
  --split train \
  --verbose
```

**or** the parallel version:
```bash
python clear_anonymization/preprocess/preprocess_with_workers.py \
  --input-path {datasetname}_TRAIN.zip \
  --output-path data/{datasetname}/{datasetname}_train.conllu \
  --split val \
  --num-workers 2 \
  --verbose
```

### Relations
To attach relation annotations onto an existing CoNLL-U file as as `Rel=` MISC entries.

Each token's Rel= field can carry multiple relation entries, separated by ";" if that token is the governor or dependent of more than one relation.

```bash
  python clear_anonymization/preprocess/preprocess_relations.py \
  --input-path {datasetname}_curated-docs.zip \
  --conllu-path data/{datasetname}/{datasetname}_train.conllu \
  --output-path data/{datasetname}/{datasetname}_including_relations.conllu
```
---

## Running the benchmark

First, serve a model with [vLLM](https://docs.vllm.ai/):
```bash
vllm serve Qwen/Qwen3.5-35B-A3B \
  --port 8000 \
  --max-model-len 64000 \
  --reasoning-parser qwen3 \
  --language-model-only \
  --default-chat-template-kwargs '{"enable_thinking": false}'
```

Then run with a config file (recommended; CLI flags override config values):
```bash
python benchmarks/benchmark.py --config reports/config.yaml
```

or with flags:

```bash
python -m benchmarks.benchmark \
  --train-dir data/{datasetname}/{datasetname}_train.conllu \
  --dev-dir data/{datasetname}/{datasetname}_val.conllu \
  --test-dir data/{datasetname}/{datasetname}_test.conllu \
  --dataset-name findok \
  --classes organisation \
  --model Qwen/Qwen3.5-35B-A3B \
  --base-url http://localhost:8000/v1 \
  --frequency-penalty 0.1 \
  --output results_findok.json
```

### Key arguments


| Argument | Default | Description |
|---|---|---|
| `--train-dir` | — | CoNLL-U training data |
| `--dev-dir` | — | CoNLL-U dev data: best batch selection and human feedback |
| `--test-dir` | — | CoNLL-U test data: reporting only |
| `--transfer-train-dir` | — | CoNLL-U transfer train data |
| `--transfer-dev-dir` | — | CoNLL-U transfer dev data, falls back to phase 1 dev set |
| `--transfer-test-dir` | — | CoNLL-U transfer test data, falls back to phase 1 test set |
| `--dataset-name` | `findok` | Dataset name; defaults to train name |
| `--classes` | all | Comma-separated entity classes to learn |
| `--model` | `Qwen/Qwen3.5-35B-A3B` | vLLM model name |
| `--base-url` | `http://localhost:8000/v1` | OpenAI-compatible endpoint |
| `--max-rules` | 10 | Maximum number of rules per LLM call |
| `--batch-size` | 20 | Training sentences per batch |
| `--max-iterations` | 3 | Refinement iterations after synthesis |
| `--refine-every` | 5 | Run refinement every N batches |
| `--pool-size` | — | Number of training documents to sample from |
| `--sampling-strategy` | `balanced` | How to sample training examples |
| `--neg-ratio` | — | Share of negative (entity-free) sentences in training |
| `--eval-neg-ratio` | — | Share of negative sentences in the eval set |
| `--frequency-penalty` | — | LLM frequency penalty; 0.1 avoids repetition loops |
| `--seed` | 42 | Random seed |
| `--rules-json` | — | Seed training with existing rules; outputs get a `_refined` suffix |
| `--skip-synthesis` | false | Skip synthesis, only run refinement |
| `--agentic` | false | Enable agentic LLM feedback loop |
| `--enable-critic` | false | Enable LLM-based rule critique |
| `--feedback` | — | Human feedback JSON; requires `--rules-json` and `--skip-synthesis` |
| `--holdout-fraction` | 0.0 | Fraction of validation data held out during refinement |
| `--no-mdreport` | false | Skip generating the Markdown report |
| `--config` | — | YAML config file; CLI flags override its values |
| `--output` | `results_findok.json` | Name of the results file inside the run folder |
| `--task` | `ner` | `ner` or `relation` |
| `--train-name` | `findok` | Name of the training dataset |
| `--num-classes` | — | Learn the N most frequent classes (alternative to `--classes`) |
| `--train-ratio` | 0.8 | Share of training documents used for training; the rest becomes the eval set for refinement |
| `--format` | `regex` | Rule format: `regex`, `code` or `spacy` |
| `--context-window` | 64000 | LLM context size (vLLM `--max-model-len`); rulechef shrinks prompts to fit |
| `--concise-reasoning` | true | Ask the LLM for a short 1–2 sentence analysis; `--no-concise-reasoning` turns it off |
| `--resume-from` | — | Run folder to resume from its checkpoint (see below) |
| `--max-samples` | 50 | Max. failures sampled per refinement step |
| `--max-rules-per-class` | 5 | Max. rules per class |
| `--max-counter-examples` | 10 | Max. negative examples shown during synthesis |
| `--past-batches` | 2 | Number of past batches considered for patch refinement |
| `--synthesis-strategy` | `bulk` | How rules are synthesized |
| `--no-grex` | false | Disable grex-based regex generation |
| `--enable-prune` | false | Let the agentic coordinator prune rules (needs `--agentic`) |
| `--critic-interval` | 0 | Critic frequency (needs `--agentic` and `--enable-critic`) |
| `--audit-interval` | 0 | Rule audit frequency (needs `--agentic`) |
| `--max-patch-f1-drop` | — | Reject batch patches that drop F1 by more than this (not used in the main experiments) |


### Resuming after a crash

If a run is interrupted, resume from the last completed batch:
```bash
python  benchmarks/benchmark.py \
  --resume-from reports/findok/Qwen_Qwen3.5-35B-A3B/organisation/{folder_you_want_to_resume_experiment}/
```

The checkpoint file (`checkpoint.json`) is written after every batch and deleted on clean completion. The output directory already contains `config.yaml` with all original settings, so no other flags are needed.

---

## Transfer learning

Train on a source dataset, then continue on a target dataset seeded with the learned rules:
```bash
python  benchmarks/benchmark.py \
  --train-dir data/ler/split/train.conllu \
  --test-dir data/ler/split/dev.conllu \
  --dataset-name ler \
  --transfer-train-dir data/findok/split/train.conllu \
  --transfer-dev-dir data/findok/split/test.conllu \
  --transfer-test-dir data/findok/split/dev.conllu \
  --transfer-name findok \
  --transfer-continuation synthesize_and_refine \
  --model Qwen/Qwen3.5-35B-A3B
```

`--transfer-continuation` choices: `synthesize_and_refine` (default) or `refine_only` (adapt existing rules without synthesizing new ones).

---

## Outputs

Results are written to `reports/{dataset}/{model}/{classes}/{date}[_vN]/`:

| File | Contents |
|---|---|
| `results_findok.json` | Metrics, per-class breakdown, learned rules |
| `results_findok.rules_report_dev.md` | Rule evaluation report on the dev set |
| `results_findok.rules_report_test.md` | Rule evaluation report on the test set |
| `results_findok.training.jsonl` | Per-iteration training log |
| `phase1_findok.png` | Metrics per batch (dev, test) and per refinement iteration |
| `phase1_findok_sentences.png` | Same, per sentences seen |
| `config.yaml` | Exact config used for this run |
| `session_summary.json` | Full training history across all phases |

---

## LLM baseline
Runs an LLM directly as a NER baseline, evaluated exactly like the rule benchmark
(same data loading, rulechef `evaluate_dataset`, exact mode).

```bash
python -m benchmarks.llm_baseline --config <config.yaml>
```
- `--split dev|test`: evaluates on `dev-dir` or `test-dir` from the config (only that key is needed)
- `--fewshot_path`: few-shot examples; without it the run is zero-shot
- `--limit N`: first N sentences only (smoke test)

Results: `reports/llm_baseline/{dataset}/{model}/{classes}/{date}[_vN]/`
(`results_llm_{split}.json`, Markdown report, `config.yaml`, copy of the given config).

LLM answers are cached in `reports/llm_baseline/{dataset}/{model}/{classes}/cache.jsonl`;
reruns with the same prompt reuse them. Rerun until `n_failures` is 0 before reporting.

---


## License

Apache 2.0
