import argparse
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import yaml
from rulechef import Task, TaskType
from rulechef.evaluation import evaluate_dataset

from benchmarks.create_md_report_llm import write_md_report
from benchmarks.data import conll_to_sentences, make_dataset
from benchmarks.schemas import NEROutput
from clear_anonymization.extractors.llm import LLMExtractor, NERMode, PromptConfig
from clear_anonymization.ner_datasets import load_ner_dataset_from_conll


def _load_config(path):
    with open(path) as f:
        raw = yaml.safe_load(f)
    return SimpleNamespace(**{k.replace("-", "_"): v for k, v in raw.items()})


def make_run_dir(cfg, model, classes) -> Path:
    dataset = getattr(cfg, "dataset_name", None) or cfg.train_name
    classes_str = "_".join(sorted(c.replace(" ", "") for c in classes))
    base_dir = (
        Path("reports")
        / "llm_baseline"
        / dataset
        / model.replace("/", "_")
        / classes_str
    )
    base_name = datetime.now().strftime("%Y-%m-%d")

    run_dir = base_dir / base_name
    version = 1
    while run_dir.exists():
        run_dir = base_dir / f"{base_name}_v{version}"
        version += 1
    run_dir.mkdir(parents=True)
    return run_dir


def main(args):
    cfg = _load_config(args.config)
    model = args.model or cfg.model

    data_key = f"{args.split}_dir"
    if not getattr(cfg, data_key, None):
        raise ValueError(
            f"config has no '{data_key.replace('_', '-')}' for --split {args.split}"
        )
    if not getattr(cfg, "classes", None):
        raise ValueError("config needs 'classes' (e.g. classes: organisation)")

    data_file = Path(getattr(cfg, data_key))
    classes = {c.strip() for c in cfg.classes.split(",")}
    print(f"Loading {args.split}: {data_file}")
    all_sents = conll_to_sentences(load_ner_dataset_from_conll(data_file))

    task = Task(
        name="German Legal Named Entity Recognition",
        description="LLM baseline",
        input_schema={"text": "str"},
        output_schema=NEROutput,
        type=TaskType.NER,
        text_field="text",
    )
    prompts_dir = Path(__file__).parent.parent / "clear_anonymization" / "prompts"
    exp_dir = (
        Path("reports")
        / "llm_baseline"
        / cfg.train_name
        / model.replace("/", "_")
        / "_".join(sorted(classes))
    )
    cache_file = args.cache_file or exp_dir / "cache.jsonl"

    fewshot_path = Path(args.fewshot_path) if args.fewshot_path else None
    if fewshot_path is not None and not fewshot_path.exists():
        raise FileNotFoundError(f"few-shot file not found: {fewshot_path}")

    extractor = LLMExtractor(
        model=model,
        dataset=cfg.train_name,
        zero_shot=fewshot_path is None,
        mode=NERMode(args.mode),
        fewshot_path=fewshot_path,
        prompts=PromptConfig(
            one_step=prompts_dir / "ner_task.txt",
            span=prompts_dir / "ner_extract_spans.txt",
            label=prompts_dir / "ner_label_spans.txt",
        ),
        cache_file=cache_file,
        allowed_classes=",".join(sorted(classes)),
        base_url=args.base_url or getattr(cfg, "base_url", None),
    )

    name = args.split
    sents = all_sents
    if args.limit:
        sents = sents[: args.limit]
    sents = [
        {**s, "entities": [e for e in s["entities"] if e["type"] in classes]}
        for s in sents
    ]
    ds = make_dataset(f"{cfg.train_name}_{name}", sents, task)

    texts = sorted({s["text"] for s in sents})
    print(f"\n{name}: predicting {len(texts)} unique sentences ...")
    t0 = time.time()
    preds = dict(zip(texts, extractor.predict_batch(texts)))
    t_pred = time.time() - t0

    def llm_apply(rules_, input_data, task_type=None, text_field=None):
        return {
            "entities": [
                {
                    "text": e["text"],
                    "start": e["start"],
                    "end": e["end"],
                    "type": e["class"],
                }
                for e in preds.get(input_data["text"], [])
                if e["class"] in classes
            ]
        }

    r = evaluate_dataset(
        [],
        ds,
        llm_apply,
        mode=args.eval_mode,
        iou_threshold=1,
        scope_to_rule_labels=True,
        target_labels=sorted(classes),
    )
    print(
        f"{name}: P {r.micro_precision:.1%}  R {r.micro_recall:.1%}  "
        f"F1 {r.micro_f1:.1%}  (failures: {len(extractor.failures)})"
    )

    run_dir = make_run_dir(cfg, model, classes)
    out_path = run_dir / f"results_llm_{name}.json"
    out = {
        "config": {
            "rule_config": str(args.config),
            "model": model,
            "mode": args.mode,
            "zero_shot": fewshot_path is None,
            "fewshot_path": args.fewshot_path,
            "fewshot_file": str(fewshot_path) if fewshot_path else None,
            "fewshot_sha256": hashlib.sha256(fewshot_path.read_bytes()).hexdigest()[:16]
            if fewshot_path
            else None,
            "eval_mode": args.eval_mode,
            "classes": sorted(classes),
            "limit": args.limit,
            "temperature": extractor.temperature,
        },
        "data": {
            "split": name,
            "file": str(data_file.resolve()),
            "file_sha256": hashlib.sha256(data_file.read_bytes()).hexdigest()[:16],
            "n_sentences": len(sents),
            "n_gold_entities": sum(len(s["entities"]) for s in sents),
        },
        f"results_{name}": {
            "accuracy": r.exact_match,
            "micro_precision": r.micro_precision,
            "micro_recall": r.micro_recall,
            "micro_f1": r.micro_f1,
            "macro_f1": r.macro_f1,
            "total_tp": r.total_tp,
            "total_fp": r.total_fp,
            "total_fn": r.total_fn,
            "eval_time_s": round(t_pred, 1),
            "per_query_ms": round(t_pred / len(texts) * 1000, 2),
        },
        f"per_class_{name}": [
            {
                "label": cm.label,
                "precision": cm.precision,
                "recall": cm.recall,
                "f1": cm.f1,
                "tp": cm.tp,
                "fp": cm.fp,
                "fn": cm.fn,
            }
            for cm in (r.per_class or [])
        ],
        "predictions": preds,
        "n_failures": len(extractor.failures),
        "failures": extractor.failures[:50],
    }

    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    with open(run_dir / "config.yaml", "w") as f:
        yaml.safe_dump(
            {
                "model": model,
                "mode": args.mode,
                "zero_shot": fewshot_path is None,
                "fewshot_file": str(fewshot_path) if fewshot_path else None,
                "eval_mode": args.eval_mode,
                "classes": sorted(classes),
                "limit": args.limit,
                "temperature": extractor.temperature,
            },
            f,
            sort_keys=False,
        )
    write_md_report(
        out_path.with_name(out_path.stem + "_report.md"),
        args,
        r,
        name,
        ds,
        llm_apply,
        top_n=50,
    )
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="LLM NER baseline, scored exactly like benchmarks/benchmark.py"
    )
    parser.add_argument(
        "--config", required=True, help="config.yaml of the rule run to compare with"
    )
    parser.add_argument("--model", default=None, help="default: model from the config")
    parser.add_argument(
        "--base_url", default=None, help="default: base-url from the config"
    )
    parser.add_argument("--mode", default="one_step", help="one_step or two_step")
    parser.add_argument("--fewshot_path", default=None)
    parser.add_argument("--cache_file", default=None)
    parser.add_argument("--split", default="dev", choices=["dev", "test"])
    parser.add_argument("--eval_mode", default="exact", help="exact (as benchmark)")
    parser.add_argument(
        "--limit", type=int, default=None, help="first N sentences only (smoke test)"
    )
    main(parser.parse_args())
