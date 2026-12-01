import random
from datetime import datetime
from pathlib import Path

from rulechef import TaskType
from rulechef.evaluation import _get_entities, _match_entities

from benchmarks.create_md_report_rules import (
    _details_block,
    _write_table,
    append_false_negatives,
)
from benchmarks.io import collect_false_negatives
from clear_anonymization.evaluation.evaluator import classify_fp


def write_md_report(path, args, r, split_name, ds, apply_fn, top_n=50):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        f.write(f"# LLM Baseline Report — {args.model} ({split_name})\n\n")
        f.write(f"Generated on: {datetime.now().isoformat()}\n\n---\n\n")

        with _details_block(f, "Configuration"):
            _write_table(
                f,
                ["Parameter", "Value"],
                [[k, v] for k, v in sorted(vars(args).items())],
            )

        with _details_block(f, "Results"):
            _write_table(
                f,
                ["Metric", "Value"],
                [
                    ["Matching mode", args.eval_mode],
                    ["True Positives", r.total_tp],
                    ["False Positives", r.total_fp],
                    ["False Negatives", r.total_fn],
                    ["Total Gold Entities", r.total_tp + r.total_fn],
                    ["Micro Precision", f"{r.micro_precision:.1%}"],
                    ["Micro Recall", f"{r.micro_recall:.1%}"],
                    ["Micro F1", f"{r.micro_f1:.1%}"],
                    ["Macro F1", f"{r.macro_f1:.1%}"],
                ],
            )
        tp_records = []
        for ex in ds.examples:
            pred = _get_entities(
                apply_fn([], ex.input, TaskType.NER, "text"), TaskType.NER
            )
            gold = _get_entities(ex.expected_output, TaskType.NER)
            matched, _, _ = _match_entities(
                pred, gold, TaskType.NER, mode=args.eval_mode
            )
            if matched:
                tp_records.append((ex.input, matched, gold))
        n_tp = sum(len(m) for _, m, _ in tp_records)
        sample = random.Random(42).sample(tp_records, min(top_n, len(tp_records)))
        with _details_block(
            f,
            f"✅ True Positives ({n_tp} in {len(tp_records)} sentences, showing {len(sample)})",
        ):
            for i, (inp, matched, gold) in enumerate(sample):
                f.write(
                    f"**Example {i}** (doc_id: `{inp.get('doc_id', '')}`) (sent_id: `{inp.get('sent_id', '')}`)\n\n"
                )
                f.write(f"{inp['text']}\n\n")
                _write_table(
                    f,
                    ["Predicted", "Gold"],
                    [[f"`{p['text']}`", f"`{g['text']}`"] for p, g in matched],
                )
                matched_gold = {id(g) for _, g in matched}
                missed = [g for g in gold if id(g) not in matched_gold]
                if missed:
                    f.write("**Missed in this sentence (FN):**\n\n")
                    for g in missed:
                        f.write(f"- `{g['text']}` ({g.get('type', '')})\n")
                f.write("\n")
        fp_records = []
        for item in r.failures:
            pred = _get_entities(item["got"], TaskType.NER)
            gold = _get_entities(item["expected"], TaskType.NER)
            _, fp_list, _ = _match_entities(
                pred, gold, TaskType.NER, mode=args.eval_mode
            )
            if fp_list:
                fp_records.append((item["input"], fp_list, gold))
        sample = random.Random(42).sample(fp_records, min(top_n, len(fp_records)))
        n_fp = sum(len(fps) for _, fps, _ in fp_records)
        with _details_block(
            f,
            f"⚠️  False Positives ({n_fp} in {len(fp_records)} sentences, showing {len(sample)})",
        ):
            for i, (inp, fps, gold) in enumerate(sample):
                f.write(
                    f"**Example {i}** (doc_id: `{inp.get('doc_id', '')}`) (sent_id: `{inp.get('sent_id', '')}`)\n\n"
                )
                f.write(f"{inp['text']}\n\n**False Positives:**\n\n")
                for e in fps:
                    f.write(f"- `{e['text']}` — {classify_fp(e, gold)}\n")
                if gold:
                    f.write("\n**Gold Entities:**\n\n")
                    for g in gold:
                        f.write(f"- `{g['text']}` ({g.get('type', '')})\n")
                f.write("\n")

    fns = collect_false_negatives(r, TaskType.NER, targets=None)
    append_false_negatives(path, fns, top_n=top_n)
    print(f"Report saved to {path}")
