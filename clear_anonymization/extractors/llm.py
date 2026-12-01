import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from string import Template

from openai import OpenAI

from clear_anonymization.extractors.base import BaseExtractor
from clear_anonymization.extractors.cache import CacheManager
from clear_anonymization.ner_datasets import get_dataset_class_definitions

__all__ = ["LLMExtractor"]

NER_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "NER",
        "schema": {
            "type": "object",
            "properties": {
                "labels": {"type": "object", "additionalProperties": {"type": "string"}}
            },
            "required": ["labels"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}

SPAN_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "SpanExtraction",
        "schema": {
            "type": "object",
            "properties": {"spans": {"type": "array", "items": {"type": "string"}}},
            "required": ["spans"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}

LABEL_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "NER",
        "schema": {
            "type": "object",
            "properties": {
                "labels": {"type": "object", "additionalProperties": {"type": "string"}}
            },
            "required": ["labels"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("LLM NER")


@dataclass
class PromptConfig:
    one_step: Path | None = None
    span: Path | None = None
    label: Path | None = None


class NERMode(str, Enum):
    ONE_STEP = "one_step"
    TWO_STEP = "two_step"


class LLMExtractor(BaseExtractor):
    """LLM-powered Named Entity Recognition"""

    def __init__(
        self,
        model: str,
        temperature: float = 0.0,
        dataset: str = "ler",
        zero_shot: bool = False,
        mode: NERMode = NERMode.ONE_STEP,
        fewshot_path: str | None = None,
        prompts: PromptConfig | None = None,
        cache_file: str | None = None,
        cache_spans: str | None = None,
        allowed_classes: str | None = None,
        base_url: str | None = None,
    ):
        """Initialize the LLMExtractor.

        :param model: The model to use for NER.
        :param temperature: The temperature to use for NER.
        :param lang: The language to use for NER.
        :param zero_shot: Whether to use zero-shot NER.
        :param fewshot_path: The path to the few-shot examples.
        :param prompt_path: The path to the prompt.
        :param cache_file: The path to the cache file.
        """

        self.model = model
        self.temperature = temperature
        self.zero_shot = zero_shot
        self.dataset = dataset
        self.mode = mode
        self.base_url = (
            base_url or os.getenv("OPENAI_BASE_URL") or "http://localhost:8000/v1"
        )
        self.client = OpenAI(
            api_key=os.getenv("OPENAI_API_KEY") or "EMPTY", base_url=self.base_url
        )

        # Load few-shot examples
        if not self.zero_shot:
            if fewshot_path is None:
                fewshot_path = (
                    Path(__file__).parent.parent
                    / "prompts"
                    / f"{dataset}_examples.json"
                )
            path = Path(fewshot_path)

            if not path.exists():
                raise FileNotFoundError(f"Few-shot examples file not found: {path}")
            self.fewshot = json.loads(path.read_text(encoding="utf-8"))

        self._fewshot_block_str = self._fewshot_block()

        # Loading templates based on mode
        if self.mode == NERMode.ONE_STEP:
            self.one_step_template = Template(prompts.one_step.read_text("utf-8"))
        else:
            self.span_template = Template(prompts.span.read_text("utf-8"))
            self.label_template = Template(prompts.label.read_text("utf-8"))

        # Allowed classes
        class_definitions = get_dataset_class_definitions(self.dataset)
        all_classes = list(class_definitions.keys())
        self.class_list = set(all_classes)
        self.allowed_classes = ""
        if allowed_classes:
            allowed_classes_list = [c.strip() for c in allowed_classes.split(",")]
            unknown_class = set(allowed_classes_list) - set(all_classes)
            if unknown_class:
                raise ValueError(
                    f"Unknown entity classes for dataset '{dataset}': {unknown_class}"
                )

            self.allowed_classes = ", ".join(
                f"{c}: {class_definitions[c]}" for c in allowed_classes_list
            )

            classes_str = "_".join(allowed_classes_list)

        else:
            self.allowed_classes = ", ".join(
                f"{c}: {class_definitions[c]}" for c in class_definitions
            )

            classes_str = "all_classes"
        if cache_file:
            cache_file = Path(cache_file)
            cache_folder = cache_file.parent
        else:
            model_name = model.replace("/", "_")
            cache_folder = Path(__file__).parent.parent / "cache" / model_name
            cache_folder.mkdir(parents=True, exist_ok=True)
            cache_file = (
                cache_folder
                / f"{dataset}_{mode.value}_{classes_str}_cache{'_fewshots' if not zero_shot else ''}.jsonl"
            )

        if self.mode == NERMode.TWO_STEP:
            if not cache_spans:
                cache_spans = (
                    cache_folder
                    / f"{dataset}_{mode.value}_{classes_str}_cache_spans{'_fewshots' if not zero_shot else ''}.jsonl"
                )
            self.cache_spans = CacheManager(cache_spans)

        print(f"Using cache file: {cache_file}")
        # track failed LLM calls
        self.cache = CacheManager(cache_file)
        self.failures: list[tuple[str, str]] = []
        self._fail_lock = threading.Lock()

    def _record_failure(self, reason: str, text: str) -> None:
        with self._fail_lock:
            self.failures.append((reason, text[:200]))
        logger.warning(f"⏭️  {reason} (len={len(text)})")

    def _fewshot_block(self) -> str:
        if self.zero_shot or not self.fewshot:
            return ""
        lines = []
        for i, ex in enumerate(self.fewshot, 1):
            lines.append(
                f"""<example{i}>
                <text>{ex["text"]}</text>
                <target>{{"labels": {json.dumps(ex["labels"], ensure_ascii=False)} }}</target>
                </example{i}>"""
            )
        return "\n".join(lines)

    def _build_prompt(
        self,
        text,
        spans=None,
    ) -> str:
        # one step task
        if self.mode == NERMode.ONE_STEP:
            return self.one_step_template.substitute(
                allowed_classes=self.allowed_classes,
                text=text,
                fewshot_block=self._fewshot_block(),
            )
        # two step task
        if spans is None:
            return self.span_template.substitute(
                allowed_classes=self.allowed_classes,
                text=text,
                fewshot_block=self._fewshot_block(),
            )

        spans_block = "\n".join(f"- {s}" for s in spans)
        return self.label_template.substitute(
            allowed_classes=self.allowed_classes,
            text=text,
            spans=spans_block,
            fewshot_block=self._fewshot_block(),
        )

    def _cache_or_call(
        self,
        cache: CacheManager,
        text: str,
        content: str,
        llm_prompt: str,
        schema: dict,
    ):
        cache_key = cache._hash(
            content, llm_prompt, self.model, str(self.temperature), json.dumps(schema)
        )
        cached = cache.get(cache_key)
        if cached is None:
            try:
                resp = self.client.chat.completions.create(
                    model=self.model,
                    messages=[
                        {
                            "role": "system",
                            "content": content,
                        },
                        {"role": "user", "content": llm_prompt},
                    ],
                    response_format=schema,
                    temperature=self.temperature,
                    timeout=60,
                )
                cached = resp.choices[0].message.content
                json.loads(cached)
                cache.set(cache_key, cached)

            except Exception as e:  # noqa: BLE001
                self._record_failure(f"api_error: {e}", text)
                return []

        try:
            payload = json.loads(cached)
            if schema is SPAN_SCHEMA:
                # print(payload["spans"])
                return payload["spans"]
            else:
                # print(self._to_labels(payload["labels"], text))
                return self._to_labels(payload["labels"], text)

        except (json.JSONDecodeError, KeyError, TypeError) as e:
            self._record_failure(f"parse_error: {e} | raw={str(cached)[:200]}", text)
            return []

    def _predict_spans(self, text: str, *args) -> list[str]:
        llm_prompt = self._build_prompt(text)
        return self._cache_or_call(
            self.cache_spans,
            text,
            "You are an excellent linguistic for finding named entities spans in given text.",
            llm_prompt,
            SPAN_SCHEMA,
        )

    def _label_spans(self, text: str, spans: list[str]) -> dict:
        llm_prompt = self._build_prompt(text, spans)

        return self._cache_or_call(
            self.cache,
            text,
            "You are an excellent linguistic for labelling named entities in given text.",
            llm_prompt,
            LABEL_SCHEMA,
        )

    def _predict(self, text: str) -> list[dict]:
        """

        :param text: The text where model needs to find named entities.
        :returns: List of labels.
        """

        # Build the full LLM prompt using the template
        llm_prompt = self._build_prompt(text)

        if self.mode == NERMode.ONE_STEP:
            return self._cache_or_call(
                self.cache,
                text,
                "You are an excellent linguistic for labelling named entities in given text.",
                llm_prompt,
                NER_SCHEMA,
            )
        else:
            spans = self._predict_spans(text)
            labels = self._label_spans(text, spans)
            return labels

    @staticmethod
    def _to_labels(substrs: dict, sentence: str):
        labels = []
        for sub, label in substrs.items():
            if not sub:
                continue
            for match in re.finditer(r"(?<!\w)" + re.escape(sub) + r"(?!\w)", sentence):
                labels.append(
                    {
                        "start": match.start(),
                        "end": match.end(),
                        "text": sub,
                        "class": label,
                    }
                )
        return labels

    def predict(self, text: str) -> list:
        """Recognize Named Entities for the provided text.
        :param text: The text where model needs to find named entities.
        :returns: List of labels.

        """

        return self._predict(text)

    def predict_batch(self, texts: list[str]) -> list:
        def safe_predict(text):
            try:
                return self._predict(text)
            except Exception as e:  # noqa: BLE001
                self._record_failure(f"predict_error: {e}", text)
                return []

        with ThreadPoolExecutor(max_workers=30) as pool:
            results = list(pool.map(safe_predict, texts))

        return results
