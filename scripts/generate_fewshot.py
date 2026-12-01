import argparse
import json
import random
from pathlib import Path

from benchmarks.data import conll_to_sentences
from clear_anonymization.ner_datasets import load_ner_dataset_from_conll

SEED = 42


def sample_fewshots(train_file, classes, k, n_negatives=1, max_chars=300):
    sents = conll_to_sentences(load_ner_dataset_from_conll(train_file))
    rng = random.Random(SEED)

    def ents(s):
        return [e for e in s["entities"] if e["type"] in classes]

    def norm(text):
        return " ".join(text.lower().split())

    short = [s for s in sents if len(s["text"]) <= max_chars]
    positives = [s for s in short if ents(s)]
    negatives = [s for s in short if not ents(s)]
    rng.shuffle(positives)

    picked, seen_entities, seen_docs = [], set(), set()
    for s in positives:
        names = {norm(e["text"]) for e in ents(s)}
        if names & seen_entities or s.get("doc_id") in seen_docs:
            continue  # same organisation or same document as an earlier example
        picked.append(s)
        seen_entities |= names
        seen_docs.add(s.get("doc_id"))
        if len(picked) == k:
            break
    if len(picked) < k:
        raise ValueError(f"only {len(picked)} diverse examples found, need {k}")

    picked += rng.sample(negatives, n_negatives)
    rng.shuffle(picked)
    return [
        {"text": s["text"], "labels": {e["text"]: e["type"] for e in ents(s)}}
        for s in picked
    ]


def main(args):
    classes = {c.strip() for c in args.classes.split(",")}
    fewshots = sample_fewshots(Path(args.train_file), classes, args.k)

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(fewshots, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(fewshots)} examples (seed {SEED}) → {out}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--train-file", required=True, help="TRAIN .conllu (never dev/test)"
    )
    parser.add_argument("--classes", required=True, help="e.g. organisation")
    parser.add_argument(
        "--k", type=int, default=5, help="examples with entities (+1 without)"
    )
    parser.add_argument("--output", required=True)
    main(parser.parse_args())
