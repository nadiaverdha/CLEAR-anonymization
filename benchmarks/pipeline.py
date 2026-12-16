import copy
import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from rulechef.core import Dataset

from benchmarks.data import (
    DataSplit,
    _n_annotations,
    load_human_feedback,
    make_dataset,
    make_relation_dataset,
)
from benchmarks.io import save_checkpoint, serialize_rules
from benchmarks.reporting import eval_metrics, make_oniteration_callback
from clear_anonymization.evaluation.evaluator import evaluate_test
from clear_anonymization.models.nerlearner import NERLearner
from clear_anonymization.models.relationlearner import RelationLearner

CHECKPOINT_FILE = "checkpoint.json"


@dataclass
class StepContext:
    rules: list
    split: DataSplit
    learner: NERLearner
    eval_dataset: Dataset
    dev_dataset: Dataset
    test_dataset: Dataset
    batch_metrics: list = field(default_factory=list)
    iteration_metrics: list = field(default_factory=list)
    best_rules: list = field(default_factory=list)
    best_f1: float = 0.0
    best_batch_idx: int = -1
    t_learn: float = 0.0
    t_eval: float = 0.0
    t_eval_test: float = 0.0
    eval_results: Any = None
    test_eval_results: Any = None
    rules_snapshot: list = field(default_factory=list)
    history: list = field(default_factory=list)
    checkpoint_path: Path | None = None


class Step(ABC):
    @abstractmethod
    def run(self, context: StepContext) -> StepContext:
        pass


class LearningPipeline:
    def __init__(self, steps: list[Step]):
        self.steps = steps

    def run(self, ctx: StepContext) -> StepContext:
        for step in self.steps:
            ctx = step.run(ctx)
        return ctx


class SynthesisStep(Step):
    """Learn rules batch by batch (NERLearner.fit_batched).

    After every batch the rules are evaluated on dev and test; the rules of
    the batch with the best dev F1 are kept as the step's result.
    """

    def __init__(
        self,
        *,
        batch_size,
        past_batches,
        refine_per_batch,
        refine_every,
        start_batch,
        phase,
        holdout_fraction=0.0,
        split_seed=42,
        max_patch_f1_drop=None,
    ):
        self.batch_size = batch_size
        self.past_batches = past_batches
        self.refine_per_batch = refine_per_batch
        self.refine_every = refine_every
        self.start_batch = start_batch
        self.phase = phase
        self.holdout_fraction = holdout_fraction
        self.split_seed = split_seed
        self.max_patch_f1_drop = max_patch_f1_drop

    def run(self, ctx: StepContext) -> StepContext:

        train_for_chef = ctx.split.train
        batch_metrics = list(ctx.batch_metrics)  # copy to avoid mutating context
        iteration_metrics = list(ctx.iteration_metrics)
        rules_snapshot = list(ctx.rules_snapshot)
        on_iteration = make_oniteration_callback(iteration_metrics)
        best = {
            "f1": ctx.best_f1,
            "rules": list(ctx.best_rules) if ctx.best_rules else [],
            "batch_idx": ctx.best_batch_idx,
        }
        # seed rules (--rules-json or transfer) compete for best
        if ctx.rules and not best["rules"]:
            seed_result, _ = evaluate_test(
                ctx.dev_dataset,
                ctx.rules,
                ctx.learner,
                target_labels=ctx.split.selected_classes,
            )
            best = {
                "f1": seed_result.micro_f1,
                "rules": copy.deepcopy(list(ctx.rules)),
                "batch_idx": -1,
            }
            print(f"  [seed] dev micro_f1={seed_result.micro_f1:.3f}")
        t_step0 = time.time()
        t_eval_batches = 0.0

        def on_batch(batch_idx, rules):
            nonlocal t_eval_batches
            rules_snapshot.append({"batch": batch_idx, "rules": serialize_rules(rules)})
            t0 = time.time()
            result, _ = evaluate_test(
                ctx.dev_dataset,
                rules,
                ctx.learner,
                target_labels=ctx.split.selected_classes,
            )
            test_result, _ = evaluate_test(
                ctx.test_dataset,
                rules,
                ctx.learner,
                target_labels=ctx.split.selected_classes,
            )
            t_eval_batches += time.time() - t0
            batch_metrics.append(
                {
                    "batch": batch_idx,
                    "num_rules": len(rules),
                    "dev": eval_metrics(result),
                    "test": eval_metrics(test_result),
                }
            )
            if result.micro_f1 > best["f1"]:
                best["f1"] = result.micro_f1
                best["rules"] = copy.deepcopy(list(rules))
                best["batch_idx"] = batch_idx
            print(
                f"  [batch {batch_idx}] dev micro_f1={result.micro_f1:.3f}"
                f"  P={result.micro_precision:.3f}  R={result.micro_recall:.3f}"
                f"  | test micro_f1={test_result.micro_f1:.3f}"
                f"  P={test_result.micro_precision:.3f}  R={test_result.micro_recall:.3f}",
            )
            if ctx.checkpoint_path:
                save_checkpoint(
                    ctx.checkpoint_path,
                    {
                        "phase": self.phase,
                        "completed_batches": batch_idx + 1,
                        "rules": serialize_rules(rules),
                        "best_rules": serialize_rules(best["rules"])
                        if best["rules"]
                        else [],
                        "best_f1": best["f1"],
                        "best_batch_idx": best["batch_idx"],
                        "batch_metrics": batch_metrics,
                        "iteration_metrics": iteration_metrics,
                        "rules_snapshot": rules_snapshot,
                        "t_learn": ctx.t_learn
                        + (time.time() - t_step0)
                        - t_eval_batches,
                        "timestamp": datetime.now().isoformat(),
                    },
                )

        fit_result = ctx.learner.fit_batched(
            train_for_chef,
            batch_size=self.batch_size,
            past_batches=self.past_batches,
            eval_dataset=ctx.eval_dataset,  # if self.refine_per_batch > 0 else None,
            refine_per_batch=self.refine_per_batch,
            refine_every=self.refine_every,
            iteration_callback=on_iteration,
            batch_callback=on_batch,
            seed_rules=ctx.rules or None,
            start_batch=self.start_batch,
            holdout_fraction=self.holdout_fraction,
            split_seed=self.split_seed,
            max_patch_f1_drop=self.max_patch_f1_drop,
        )
        if fit_result is None:
            return replace(
                ctx,
                batch_metrics=batch_metrics,
                iteration_metrics=iteration_metrics,
                best_f1=best["f1"],
                best_rules=best["rules"],
                best_batch_idx=best["batch_idx"],
                rules_snapshot=rules_snapshot,
            )

        rules, new_t_learn = fit_result
        new_t_learn -= t_eval_batches
        final_rules = best["rules"] if best["rules"] else rules
        history_entry = {
            "phase": "train",
            "dataset": ctx.split.name,
            "num_rules": len(final_rules),
            "num_rules_last_batch": len(rules),
            "best_batch_idx": best["batch_idx"],
            "best_dev_f1": best["f1"],
            "t_learn": round(ctx.t_learn + new_t_learn, 1),
            "timestamp": datetime.now().isoformat(),
            "num_train_docs": ctx.split.n_train_docs,
            "num_eval_docs": ctx.split.n_eval_docs,
            "num_train_sentences": len(ctx.split.train),
            "num_eval_sentences": len(ctx.split.eval),
            "num_train_annotations": _n_annotations(ctx.split.train),
            "num_eval_annotations": _n_annotations(ctx.split.eval),
            "batch_metrics": batch_metrics,
            "iteration_metrics": iteration_metrics,
            "rules_snapshot": rules_snapshot,
        }

        return replace(
            ctx,
            rules=final_rules,
            batch_metrics=batch_metrics,
            iteration_metrics=iteration_metrics,
            best_f1=best["f1"],
            best_rules=best["rules"],
            best_batch_idx=best["batch_idx"],
            t_learn=ctx.t_learn + new_t_learn,
            history=ctx.history + [history_entry],
            rules_snapshot=rules_snapshot,
        )


class RefinementStep(Step):
    """Final refinement of the best rules.

    Refines on the eval set. Keep the refined rules
    only if dev F1 does not drop; otherwise keep the pre-refine rules.
    """

    def __init__(self, *, max_iterations, holdout_fraction=0.0, split_seed=42):
        self.max_iterations = max_iterations
        self.holdout_fraction = holdout_fraction
        self.split_seed = split_seed

    def run(self, ctx: StepContext) -> StepContext:
        # frozen copy: refine() stamps validated_precision in place
        rules_to_refine = copy.deepcopy(ctx.best_rules or ctx.rules)
        print(
            f"\nRefining best {len(rules_to_refine)} rules"
            f" ({len(ctx.split.eval)} eval examples,"
            f" max {self.max_iterations} iterations)..."
        )
        start_dev, _ = evaluate_test(
            ctx.dev_dataset,
            rules_to_refine,
            ctx.learner,
            target_labels=ctx.split.selected_classes,
        )
        iteration_metrics = []
        on_iteration = make_oniteration_callback(iteration_metrics)
        rules, refine_eval = ctx.learner.refine(
            copy.deepcopy(rules_to_refine),
            ctx.eval_dataset,
            max_iterations=self.max_iterations,
            iteration_callback=on_iteration,
            holdout_fraction=self.holdout_fraction,
            split_seed=self.split_seed,
        )
        if refine_eval:
            print(f"  Eval micro F1: {refine_eval.micro_f1:.1%}")
        refined_dev, _ = evaluate_test(
            ctx.dev_dataset,
            rules,
            ctx.learner,
            target_labels=ctx.split.selected_classes,
        )
        kept_refined = refined_dev.micro_f1 >= start_dev.micro_f1
        print(
            f"  Dev F1 before refine {start_dev.micro_f1:.3f}"
            f" → after {refined_dev.micro_f1:.3f}"
            f" → keeping {'refined' if kept_refined else 'pre-refine'} rules"
        )
        if not kept_refined:
            rules = rules_to_refine
        history_entry = {
            "phase": "refine",
            "dataset": ctx.split.name,
            "num_rules": len(rules),
            "best_batch_idx": ctx.best_batch_idx,
            "best_dev_f1": ctx.best_f1,
            "dev_f1_before_refine": start_dev.micro_f1,
            "dev_f1_after_refine": refined_dev.micro_f1,
            "kept_refined": kept_refined,
            "micro_f1": refine_eval.micro_f1 if refine_eval else None,
            "micro_precision": refine_eval.micro_precision if refine_eval else None,
            "micro_recall": refine_eval.micro_recall if refine_eval else None,
            "iteration_metrics": iteration_metrics,
            "timestamp": datetime.now().isoformat(),
        }
        if kept_refined:
            return replace(
                ctx,
                rules=rules,
                best_rules=rules,
                best_f1=refined_dev.micro_f1,
                history=ctx.history + [history_entry],
            )
        return replace(ctx, rules=rules, history=ctx.history + [history_entry])


class FeedbackStep(Step):
    def __init__(self, *, feedback_path: str):
        self.feedback_path = feedback_path

    def run(self, ctx: StepContext) -> StepContext:
        items = json.loads(Path(self.feedback_path).read_text())
        load_human_feedback(
            self.feedback_path,
            eval_dataset=ctx.dev_dataset,
            learner=ctx.learner,
            rules=ctx.rules,
        )
        rules = ctx.learner.apply_feedback_patch(ctx.rules, ctx.dev_dataset)
        history_entry = {
            "phase": "feedback",
            "dataset": ctx.split.name,
            "feedback_path": str(self.feedback_path),
            "num_items": len(items),
            "task_level": sum(1 for f in items if f.get("level", "task") == "task"),
            "rule_level": sum(1 for f in items if f.get("level") == "rule"),
            "timestamp": datetime.now().isoformat(),
        }
        return replace(
            ctx, rules=rules, best_rules=rules, history=ctx.history + [history_entry]
        )


class EvaluationStep(Step):
    def run(self, ctx: StepContext) -> StepContext:
        dev_eval_results, t_eval_dev = evaluate_test(
            ctx.dev_dataset,
            ctx.rules,
            ctx.learner,
            target_labels=ctx.split.selected_classes,
        )
        test_eval_results, t_eval_test = evaluate_test(
            ctx.test_dataset,
            ctx.rules,
            ctx.learner,
            target_labels=ctx.split.selected_classes,
        )
        history_entry = {
            "phase": "evaluate",
            "dataset": ctx.split.name,
            "num_rules": len(ctx.rules),
            "dev": eval_metrics(dev_eval_results),
            "test": eval_metrics(test_eval_results),
            "t_eval_dev": round(t_eval_dev, 3),
            "t_eval_test": round(t_eval_test, 3),
            "timestamp": datetime.now().isoformat(),
        }
        return replace(
            ctx,
            history=ctx.history + [history_entry],
            eval_results=dev_eval_results,
            test_eval_results=test_eval_results,
            t_eval=t_eval_dev,
            t_eval_test=t_eval_test,
        )


def build_context(
    args,
    split: DataSplit,
    storage_dir: str,
    checkpoint_path: Path | None = None,
    logger=None,
    rules: list | None = None,
) -> StepContext:
    if args.task == "relation":
        learner = RelationLearner(
            model=args.model,
            dataset_name=split.name,
            base_url=args.base_url,
            use_grex=not args.no_grex,
            max_rules=args.max_rules,
            max_samples=args.max_samples,
            max_counter_examples=args.max_counter_examples,
            agentic=args.agentic,
            enable_prune=args.enable_prune,
            audit_interval=args.audit_interval,
            enable_critic=args.enable_critic,
            critic_interval=args.critic_interval,
            logger=logger,
            storage_path=storage_dir,
            sampling_strategy=args.sampling_strategy,
            synthesis_strategy=args.synthesis_strategy,
            selected_classes=list(split.selected_classes),
            rule_format=args.format,
        )
        eval_dataset = make_relation_dataset(
            f"{split.name}_eval", split.eval, learner.task
        )
        dev_dataset = make_relation_dataset(
            f"{split.name}_dev", split.dev, learner.task
        )
        test_dataset = make_relation_dataset(
            f"{split.name}_test", split.test, learner.task
        )

    else:
        learner = NERLearner(
            model=args.model,
            dataset_name=split.name,
            base_url=args.base_url,
            use_grex=not args.no_grex,
            max_rules=args.max_rules,
            max_samples=args.max_samples,
            max_counter_examples=args.max_counter_examples,
            max_rules_per_class=args.max_rules_per_class,
            interleave_failures=args.interleave_failures,
            agentic=args.agentic,
            enable_prune=args.enable_prune,
            audit_interval=args.audit_interval,
            enable_critic=args.enable_critic,
            critic_interval=args.critic_interval,
            logger=logger,
            storage_path=storage_dir,
            sampling_strategy=args.sampling_strategy,
            synthesis_strategy=args.synthesis_strategy,
            selected_classes=list(split.selected_classes),
            rule_format=args.format,
            concise_reasoning=args.concise_reasoning,
            context_window=args.context_window,
            frequency_penalty=args.frequency_penalty,
            trim_span_edges=args.trim_span_edges,
            regex_guide=Path(args.regex_guide).read_text(encoding="utf-8")
            if args.regex_guide
            else None,
            task_description=args.task_description,
        )
        eval_dataset = make_dataset(f"{split.name}_eval", split.eval, learner.task)
        dev_dataset = make_dataset(f"{split.name}_dev", split.dev, learner.task)
        test_dataset = make_dataset(f"{split.name}_test", split.test, learner.task)
    return StepContext(
        rules=rules or [],
        split=split,
        learner=learner,
        eval_dataset=eval_dataset,
        dev_dataset=dev_dataset,
        test_dataset=test_dataset,
        checkpoint_path=checkpoint_path,
    )
