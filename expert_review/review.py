import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone

LEVELS = ("K1", "K2", "K3", "FULL")
PREFILL_QUESTIONNAIRE_VERSION = "B1-context-2"
ANSWERS = {"yes": "да", "no": "нет", "unclear": "не ясно"}
DECISIONS = {
    "single": "Да, один разбор",
    "multiple": "Несколько разборов одинаково обоснованы",
    "insufficient": "Пока контекста не хватает",
    "missing": "Подходящего разбора в списке нет",
}
IDENTITY_FIELDS = ("dataset_id", "dataset_version", "questionnaire_version", "expert_id")


class InvalidResponse(ValueError):
    pass


@dataclass(frozen=True)
class Step:
    card: dict
    number: int
    level: str
    context: tuple[str, str, str]
    full_context: bool


def load_dataset(path):
    return normalize_dataset(json.loads(path.read_text(encoding="utf-8")))


def normalize_dataset(dataset):
    for field in IDENTITY_FIELDS:
        if not dataset[field]:
            raise ValueError(f"Missing dataset field: {field}")
    cards = dataset["cards"]
    if not cards or len({card["id"] for card in cards}) != len(cards):
        raise ValueError("Expected unique card identifiers")
    for card in cards:
        if not card["options"] or len(option_codes(card)) != len(card["options"]):
            raise ValueError(f"Expected unique candidate codes: {card['id']}")
        previous = {}
        target = None
        for level in LEVELS:
            view = card["views"][level]
            if "repeatOf" in view:
                original = view["repeatOf"]
                if original not in previous or "context" in view:
                    raise ValueError(f"Invalid repeated view: {card['id']} {level}")
                previous[level] = previous[original]
                view["repeatOf"] = previous[level]
                continue
            context = view["context"]
            parts = re.fullmatch(r"([^\[\]]*)\[([^\[\]]+)\]([^\[\]]*)", context, re.DOTALL)
            if not parts or (target is not None and target != parts[2]):
                raise ValueError(f"Invalid target marking: {card['id']} {level}")
            target = parts[2]
            normalized = " ".join(context.split())
            original = next(
                (name for name in previous
                 if " ".join(card["views"][previous[name]]["context"].split()) == normalized),
                level,
            )
            previous[level] = original
            if original != level:
                card["views"][level] = {"repeatOf": original}
            else:
                view["parts"] = parts.groups()
    return dataset


def dataset_fingerprint(dataset):
    normalized = json.dumps(dataset, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def option_codes(card):
    return {option["code"] for option in card["options"]}


def sequence(dataset):
    return [
        Step(card, index, level, card["views"][level]["parts"],
             level == card["views"]["FULL"].get("repeatOf", "FULL"))
        for index, card in enumerate(dataset["cards"], start=1)
        for level in LEVELS
        if "repeatOf" not in card["views"][level]
    ]


def blank_response():
    return {
        "answers": {},
        "decision": None,
        "selected": [],
        "comment": "",
        "proposed_analysis": "",
        "recognition": None,
    }


def initial_progress():
    return {"submitted": [], "draft": blank_response(), "draft_saved_at": None}


def validate_response(card, response):
    answers = response["answers"]
    if set(answers) != option_codes(card) or any(value not in ANSWERS for value in answers.values()):
        raise InvalidResponse("Отметьте допустимость каждого разбора.")
    decision = response["decision"]
    if decision not in DECISIONS:
        raise InvalidResponse("Укажите, можно ли выбрать разбор.")
    selected = response["selected"]
    if len(set(selected)) != len(selected) or any(answers.get(code) != "yes" for code in selected):
        raise InvalidResponse("Выбирайте разборы из отмеченных «да».")
    if decision == "single" and len(selected) != 1:
        raise InvalidResponse("Выберите один разбор из отмеченных «да».")
    if decision == "multiple" and len(selected) < 2:
        raise InvalidResponse("Выберите хотя бы два разбора из отмеченных «да».")
    if decision in {"insufficient", "missing"} and selected:
        raise InvalidResponse("Для этого ответа оставьте поле выбора пустым.")


def save_draft(progress, response, now):
    return {**progress, "draft": response, "draft_saved_at": now}


def submit(progress, step, response, now, *, next_step=None):
    validate_response(step.card, response)
    record = {
        "card_id": step.card["id"], "level": step.level, **response,
        "source": "streamlit", "submitted_at": now,
    }
    updated = {**initial_progress(), "submitted": [*progress["submitted"], record]}
    if next_step is not None and next_step.card["id"] == step.card["id"]:
        updated["draft"].update(answers=response["answers"].copy(), prefilled_from_level=step.level)
    return updated


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
