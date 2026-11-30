import json
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from rulechef.core import Correction, Dataset, Example, Feedback

from clear_anonymization.ner_datasets import load_ner_dataset_from_conll
from clear_anonymization.ner_datasets.util import build_relation_examples
from clear_anonymization.preprocess.create_train_dev_split import (
    label_distribution_sent,
    print_distribution,
)
from clear_anonymization.preprocess.sampling import (
    sample_relation_stratified,
    sample_train_eval,
)


def make_dataset(dataset_name, data, task):
    """Wrap NER sentences ({"text", "entities", ...}) in a rulechef Dataset."""
    dataset = Dataset(name=dataset_name, task=task)
    for ex in data:
        dataset.examples.append(
            Example(
                id=str(uuid.uuid4())[:8],
                input={
                    "doc_id": ex.get("doc_id", ""),
                    "sent_id": ex.get("sent_id", ""),
                    "text": ex["text"],
                    "sentences": ex.get("sentences", []),
                },
                expected_output={"entities": ex["entities"]},
                source=dataset_name,
            )
        )
    return dataset


def make_relation_dataset(dataset_name, examples, task):
    """Wrap relation examples (marked text + label) in a rulechef Dataset."""
    dataset = Dataset(name=dataset_name, task=task)
    for ex in examples:
        dataset.examples.append(
            Example(
                id=str(uuid.uuid4())[:8],
                input={
                    "text": ex["text"],
                    "display_text": ex["display_text"],
                    "doc_id": ex["doc_id"],
                    "gov_sent_id": ex["gov_sent_id"],
                    "dep_sent_id": ex["dep_sent_id"],
                },
                expected_output={"label": ex["label"]},
                source=dataset_name,
            )
        )
    return dataset


def _n_annotations(examples):
    """Count annotations: entities for NER examples, 1 per relation example."""
    return sum(len(s["entities"]) if "entities" in s else 1 for s in examples)


def conll_to_sentences(dataset) -> list[dict]:
    """Flatten a CoNLL dataset into one dict per sentence (doc_id, sent_id, text, entities)."""
    return [
        {
            "doc_id": s.doc_id,
            "sent_id": sent.sent_id,
            "text": sent.text,
            "entities": list(sent.labels),
        }
        for s in dataset.samples
        for sent in s.sentences
    ]


@dataclass
class DataSplit:
    """Sampled, train/eval/dev-split data ready for a learning phase."""

    name: str
    train: list
    eval: list
    dev: list
    test: list
    counter_examples: list
    selected_classes: set
    n_train_docs: int
    n_eval_docs: int
    n_dev_docs: int
    n_test_docs: int


@dataclass
class BenchmarkRun:
    """Everything needed to save and report one finished benchmark run."""

    args: Any
    train_data: list
    eval_data: list
    test_data: list
    train_size: int
    eval_size: int
    dev_size: int
    test_size: int
    train_sentences: int
    eval_sentences: int
    dev_sentences: int
    test_sentences: int
    iteration_metrics: list
    batch_test_metrics: list
    eval_results: Any
    test_eval_results: Any
    t_learn: float
    t_eval: float
    rules: list
    selected_classes: set[str] | list[str]
    metadata: dict = field(default_factory=dict)


def prepare_split(
    args,
    *,
    name: str,
    train_dir: str,
    dev_dir: str | None = None,
    test_dir: str | None = None,
    classes: str | None = None,
    fallback_dev: list | None = None,
    fallback_test: list | None = None,
) -> DataSplit:
    """Load one dataset and sample it into a DataSplit.

    train/eval are sampled from train_dir (pool_size, train_ratio, neg ratios);
    eval is a part of the training docs used for refinement.
    dev and test come from their own folders (or the fallbacks from phase 1).
    """
    print(f"\nLoading {name} dataset...")

    train_all = load_ner_dataset_from_conll(train_dir)

    dev_all = load_ner_dataset_from_conll(dev_dir) if dev_dir else None

    test_all = load_ner_dataset_from_conll(test_dir) if test_dir else None

    class_list = [c.strip() for c in classes.split(",")] if classes else None

    (
        train,
        eval_,
        counter_examples,
        selected_classes,
        n_train_docs,
        n_eval_docs,
    ) = sample_train_eval(
        train_data=train_all.samples,
        seed=args.seed,
        num_classes=args.num_classes,
        classes=class_list,
        pool_size=args.pool_size,
        train_ratio=args.train_ratio,
        neg_ratio=getattr(args, "neg_ratio", None),
        eval_neg_ratio=getattr(args, "eval_neg_ratio", None),
    )

    if dev_all:
        dev = conll_to_sentences(dev_all)
        n_dev_docs = len(dev_all.samples)
        dev_label = f"{n_dev_docs} source docs"
    elif fallback_dev is not None:
        dev = fallback_dev
        n_dev_docs = len({s["doc_id"] for s in dev})
        dev_label = "reusing phase 1 dev"
    else:
        raise ValueError(f"prepare_split({name!r}): provide dev_dir or fallback_dev")

    if test_all:
        test = conll_to_sentences(test_all)
        n_test_docs = len(test_all.samples)
        test_label = f"{n_test_docs} source docs"
    elif fallback_test is not None:
        test = fallback_test
        n_test_docs = len({s["doc_id"] for s in test})
        test_label = "reusing phase 1 test"
    else:
        raise ValueError(f"prepare_split({name!r}): provide test_dir or fallback_test")

    print(f"{'─' * 70}")
    print(
        f"Source docs — train: {len(train_all.samples)}, dev: {dev_label}, test: {test_label}"
    )
    print(f"Sampled     — train docs: {n_train_docs}, eval docs: {n_eval_docs}")
    n_eval_neg = sum(1 for s in eval_ if not s["entities"])
    n_train_neg = sum(1 for s in train if not s["entities"])
    print(
        f"Negatives   — train: {n_train_neg}, eval: {n_eval_neg} "
        f"(neg_ratio={getattr(args, 'neg_ratio', None)}, "
        f"eval_neg_ratio={getattr(args, 'eval_neg_ratio', None)})"
    )

    print(
        f"Sentences   — train: {len(train)}, eval: {len(eval_)}, dev: {len(dev)}, test: {len(test)}"
    )
    print()
    print_distribution(train, "TRAIN", fn=label_distribution_sent)
    print_distribution(eval_, "EVAL", fn=label_distribution_sent)
    print(
        f"Classes     — {len(selected_classes)}: {', '.join(sorted(selected_classes))}"
    )
    print(f"{'─' * 70}")

    return DataSplit(
        name=name,
        train=train,
        eval=eval_,
        dev=dev,
        test=test,
        counter_examples=counter_examples,
        selected_classes=selected_classes,
        n_train_docs=n_train_docs,
        n_eval_docs=n_eval_docs,
        n_dev_docs=n_dev_docs,
        n_test_docs=n_test_docs,
    )


def prepare_relation_split(
    args,
    *,
    name: str,
    train_dir: str,
    dev_dir: str | None = None,
    test_dir: str | None = None,
    classes: str | None = None,
    fallback_dev: list | None = None,
    fallback_test: list | None = None,
) -> DataSplit:
    """Relation version of prepare_split.

    train/eval are sampled per relation label (shots_per_class); dev/test
    contain all relation examples with these labels from dev_dir/test_dir.
    """

    print(f"\nLoading {name} relation dataset...")
    print(f"\nLoading {name} dataset...")

    train_all = load_ner_dataset_from_conll(train_dir)

    dev_all = load_ner_dataset_from_conll(dev_dir) if dev_dir else None

    test_all = load_ner_dataset_from_conll(test_dir) if test_dir else None

    class_list = [c.strip() for c in classes.split(",")] if classes else None

    train, eval_, labels = sample_relation_stratified(
        train_data=train_all.samples,
        shots_per_class=args.shots,
        seed=args.seed,
        num_classes=args.num_classes,
        classes=class_list,
    )

    def _examples(dataset):
        return [
            ex
            for doc in dataset.samples
            for ex in build_relation_examples(doc)
            if ex["label"] in labels
        ]

    dev, test = _examples(dev_all), _examples(test_all)
    print(f"{'─' * 70}")
    print(f"Source docs — train: {len(train_all.samples)}")
    print(
        f"Sentences   — train: {len(train)}, eval: {len(eval_)}, dev: {len(dev)}, test: {len(test)}"
    )
    print(f"{'─' * 70}")

    return DataSplit(
        name=name,
        train=train,
        eval=eval_,
        dev=dev,
        test=test,
        counter_examples=[],
        selected_classes=labels,
        n_train_docs=len({e["doc_id"] for e in train}),
        n_eval_docs=len({e["doc_id"] for e in eval_}),
        n_dev_docs=len(dev_all.samples),
        n_test_docs=len(test_all.samples),
    )


def load_human_feedback(feedback_path, eval_dataset, learner, rules=None):
    """Load human feedback items from a JSON file into the learner.

    level "correction": added to learner.dataset.corrections.
    level "task"/"rule": added as feedback; rule-level items whose rule_id is
    not in `rules` fall back to task-level.
    Also copied to eval_dataset.structured_feedback (if given), so refinement sees it.
    """
    feedback_items = json.loads(Path(feedback_path).read_text())
    print(f"  Loading {len(feedback_items)} human feedback items")

    for i, fb in enumerate(feedback_items):
        level = fb.get("level", "task")
        if level not in ("task", "rule", "correction"):
            raise ValueError(f"Feedback item {i}: unknown level '{level}'")
        if level == "correction":
            correction = Correction(
                id=str(uuid.uuid4())[:8],
                input=fb["input"],
                model_output=fb.get("model_output", {}),
                expected_output=fb["expected_output"],
                feedback=fb.get("text"),
            )
            learner.dataset.corrections.append(correction)
            print("✓ Added correction to dataset")
            continue
        text = fb["text"]
        target_id = ""
        if level == "rule":
            rule_name = fb.get("rule_name", "")
            rule_id = fb.get("rule_id", "")
            if not rules:
                print("No rules provided -> treating as task-level feedback")
                level = "task"
            else:
                matched = next((r for r in rules if r.id == rule_id), None)
                if matched:
                    target_id = matched.id
                else:
                    print(f"Rule not found: {rule_name} — treating as task-level")
                    level = "task"
        learner.add_feedback(text, level, target_id)
        if eval_dataset is not None:
            eval_dataset.structured_feedback.append(
                Feedback(
                    id=str(uuid.uuid4())[:8],
                    text=text,
                    level=level,
                    target_id=target_id,
                )
            )


def add_guidance(ctx, guidance_path):
    """Load upfront guidance into learner + eval set and record it in history."""
    print(f"Adding upfront guidance from {guidance_path}")
    load_human_feedback(guidance_path, ctx.eval_dataset, ctx.learner)
    guidance_items = json.loads(Path(guidance_path).read_text())
    return replace(
        ctx,
        history=ctx.history
        + [
            {
                "phase": "guidance",
                "guidance_path": str(guidance_path),
                "guidance_items": guidance_items,
            }
        ],
    )
