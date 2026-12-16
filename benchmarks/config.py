from dataclasses import dataclass


@dataclass(frozen=True)
class BenchmarkConfig:
    """All settings of one benchmark run."""

    # phase 1 dataset
    train_dir: str | None  # not required by the parser
    test_dir: str
    dev_dir: str
    dataset_name: str
    train_name: str
    test_name: str
    classes: str | None

    # transfer phase
    transfer_train_dir: str | None
    transfer_test_dir: str | None
    transfer_dev_dir: str | None
    transfer_name: str | None
    transfer_test_name: str | None
    transfer_classes: str | None
    transfer_continuation: str

    # sampling
    pool_size: int | None
    shots: int | None
    num_classes: int | None
    train_ratio: float
    seed: int
    neg_ratio: float | None
    eval_neg_ratio: float | None

    # learner
    model: str
    base_url: str
    format: str
    task: str
    max_rules: int
    max_samples: int
    max_counter_examples: int
    max_rules_per_class: int
    concise_reasoning: bool
    context_window: int
    frequency_penalty: float | None
    trim_span_edges: bool
    regex_guide: str | None
    task_description: str | None
    interleave_failures: bool
    max_iterations: int
    batch_size: int
    past_batches: int
    refine_per_batch: int
    refine_every: int
    max_patch_f1_drop: float | None
    holdout_fraction: float
    synthesis_strategy: str
    sampling_strategy: str
    agentic: bool
    enable_prune: bool
    audit_interval: int
    enable_critic: bool
    critic_interval: int
    no_grex: bool

    # rules / feedback
    rules_json: str | None
    feedback: str | None
    skip_synthesis: bool
    guidance: str | None

    # output
    output: str
    no_mdreport: bool
    config: str | None
    resume_from: str | None
