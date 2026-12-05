import html
import json
import os
from pathlib import Path
from uuid import uuid4

import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from expert_review.export import export_files, load_k0, normalize_k0
from expert_review.review import (
    ANSWERS,
    DECISIONS,
    InvalidResponse,
    LEVELS,
    PREFILL_QUESTIONNAIRE_VERSION,
    load_dataset,
    normalize_dataset,
    save_draft,
    sequence,
    submit,
    timestamp,
)
from expert_review.storage import DatasetMismatch, PostgreSQLStore, SQLiteStore, StorageError, WriteConflict

ROOT = Path(__file__).resolve().parent
PROGRESS_COLORS = {
    1: ("#37864b",),
    2: ("#ca4a52", "#37864b"),
    3: ("#ca4a52", "#dba82a", "#37864b"),
    4: ("#ca4a52", "#e58132", "#dba82a", "#37864b"),
}


def load_assignment():
    try:
        settings = st.secrets.get("review")
    except StreamlitSecretNotFoundError:
        settings = None
    if settings is not None:
        dataset = (normalize_dataset(json.loads(settings["dataset_json"]))
                   if "dataset_json" in settings else load_dataset(ROOT / "fixtures/demo.json"))
        k0 = (normalize_k0(json.loads(settings["k0_json"]), dataset)
              if "k0_json" in settings else None)
        dsn = settings["postgres_dsn"]
        if not dsn.strip():
            raise ValueError("Missing PostgreSQL connection")
        return dataset, k0, PostgreSQLStore(dsn, dataset)

    dataset = load_dataset(Path(os.getenv("REVIEW_DATASET_PATH", ROOT / "fixtures/demo.json")))
    k0_path = os.getenv("REVIEW_K0_PATH")
    k0 = load_k0(Path(k0_path), dataset) if k0_path else None
    dsn = os.getenv("REVIEW_POSTGRES_DSN")
    store = (PostgreSQLStore(dsn, dataset) if dsn else
             SQLiteStore(Path(os.getenv("REVIEW_DB_PATH", ROOT / "review-data/progress.sqlite3")), dataset))
    return dataset, k0, store


def show_context(step):
    before, word, after = (html.escape(part) for part in step.context)
    styles = (ROOT / "expert_review/presentation.css").read_text(encoding="utf-8")
    with st.container(key="active-context"):
        st.html(f'<style>{styles}</style><p class="review-context">{before}<mark>{word}</mark>{after}</p>')


def show_progress(step, total_cards):
    levels = [level for level in LEVELS if "repeatOf" not in step.card["views"][level]]
    current = levels.index(step.level)
    segments = []
    for index, (level, color) in enumerate(zip(levels, PROGRESS_COLORS[len(levels)], strict=True)):
        if index < current:
            state, label = 'data-state="complete"', "сдан"
        elif index == current:
            state, label = 'aria-current="step"', "текущий"
        else:
            state, label = "", "впереди"
        segments.append(f'<span {state} title="{level} — {label}" style="--segment-color:{color}"></span>')
    summary = f"Карточка {step.number} из {total_cards} · {step.level}"
    description = f"Сдано уровней в карточке: {current} из {len(levels)}"
    st.html(
        f'<p class="review-progress-label">{summary}</p>'
        f'<div class="review-progress" role="img" aria-label="{description}">{"".join(segments)}</div>'
    )


def show_questions(step, draft, prefix, first_single):
    st.subheader("Какие разборы ещё возможны в показанном фрагменте?")
    st.caption("«да» — фрагмент допускает разбор, «нет» — исключает, "
               "«не ясно» — допустимость трудно оценить. Отметьте все варианты.")
    if "prefilled_from_level" in draft:
        st.caption(f"Отметки перенесены из {draft['prefilled_from_level']}. Проверьте их по новому контексту.")
    labels = {option["code"]: option["label"] for option in step.card["options"]}
    answers = {}
    for code, label in labels.items():
        value = draft["answers"].get(code)
        answer = st.radio(
            f"{code}. {label}", list(ANSWERS),
            index=list(ANSWERS).index(value) if value is not None else None,
            format_func=ANSWERS.__getitem__, horizontal=True, key=f"{prefix}:answer:{code}",
        )
        if answer is not None:
            answers[code] = answer

    st.subheader("Можно ли по этому фрагменту выбрать разбор именно для выделенного слова?")
    eligible = [code for code in labels if answers.get(code) == "yes"]
    decisions = [
        value for value in DECISIONS
        if value not in {"single", "multiple"} or len(eligible) >= (2 if value == "multiple" else 1)
    ]
    if not eligible:
        st.caption("Для выбора одного разбора отметьте «да» хотя бы у одного кандидата.")
    if len(eligible) < 2:
        st.caption("Для нескольких равнообоснованных разборов нужны хотя бы две отметки «да».")
    decision_key = f"{prefix}:decision"
    stored_decision = draft["decision"]
    if (stored_decision is not None and stored_decision not in decisions) or (
        stored_decision == "single" and any(code not in eligible for code in draft["selected"])
    ):
        if stored_decision in {"single", "multiple"}:
            st.caption("Допустимые разборы изменились. Уточните ответ о выборе.")
        stored_decision = None
        st.session_state.pop(decision_key, None)

    decision = st.radio(
        "Достаточность контекста", decisions,
        index=decisions.index(stored_decision) if stored_decision is not None else None,
        format_func=DECISIONS.__getitem__, key=decision_key, label_visibility="collapsed",
    )
    selected = []
    if decision == "single":
        if len(eligible) == 1:
            code, = eligible
            st.caption(f"Будет выбран {code}. {labels[code]}")
            selected = [code]
        else:
            prior = draft["selected"] if stored_decision == "single" else []
            current = next((code for code in prior if code in eligible), None)
            choice = st.radio(
                "Выберите один разбор", eligible,
                index=eligible.index(current) if current is not None else None,
                format_func=lambda code: f"{code}. {labels[code]}", key=f"{prefix}:single",
            )
            if choice in eligible:
                selected = [choice]
    if decision == "multiple":
        st.caption("Выберите хотя бы два разбора из отмеченных «да».")
        prior = draft["selected"] if stored_decision == "multiple" else []
        for code in eligible:
            if st.checkbox(
                f"{code}. {labels[code]}", value=code in prior,
                key=f"{prefix}:multiple:{code}",
            ):
                selected.append(code)

    proposed = ""
    if decision == "missing":
        proposed = st.text_input(
            "Предложите свой разбор (необязательно)", value=draft["proposed_analysis"],
            max_chars=4000, key=f"{prefix}:proposed",
        )
    comment_label = "Комментарий (необязательно)"
    if step.full_context or (decision == "single" and selected and first_single):
        comment_label = "Что помогло выбрать или почему остаются варианты? (необязательно)"
    elif decision == "missing":
        comment_label = "Что мешает выбрать разбор из списка? (необязательно)"
    comment = st.text_input(
        comment_label, value=draft["comment"], max_chars=4000, key=f"{prefix}:comment"
    )

    return {
        **draft,
        "answers": answers, "decision": decision, "selected": selected, "comment": comment,
        "proposed_analysis": proposed, "recognition": draft.get("recognition"),
    }


def main():
    st.set_page_config(page_title="Dictorpus Expert Review", page_icon=":material/fact_check:")
    st.title("Экспертная оценка разборов")
    try:
        dataset, k0, store = load_assignment()
        revision, progress = store.load()
    except DatasetMismatch:
        st.error("Набор карточек изменился. Верните исходный набор или начните опрос с новой версией набора.")
        return
    except (OSError, StorageError, KeyError, TypeError, ValueError):
        st.error("Не удалось загрузить карточки или хранилище. Проверьте настройки и обновите страницу.")
        return

    if dataset["dataset_id"] == "B1-demo":
        st.caption("Пробный опрос · вымышленные карточки")
    source = (type(store).__name__, store.key, store.fingerprint, os.getenv("REVIEW_DB_PATH"))
    writer = st.session_state.setdefault("writer", uuid4().hex)
    last_snapshot = st.session_state.get("snapshot")
    if last_snapshot != (source, revision):
        same_writer = (last_snapshot is not None and last_snapshot[0] == source
                       and progress.get("last_writer") == writer)
        if not same_writer:
            st.session_state.widget_revision = revision
            if last_snapshot is not None and last_snapshot[0] == source:
                st.warning("Ответы изменились в другой вкладке. Показана последняя сохранённая версия.")
        st.session_state.snapshot = (source, revision)

    steps = sequence(dataset)
    cursor = len(progress["submitted"])
    if cursor == len(steps):
        st.progress(1.0, text="Все карточки пройдены")
        st.success("Опрос завершён. Ответы сохранены.")
        csv_data, _ = export_files(dataset, progress, k0)
        st.download_button(
            "Скачать ответы (CSV)", csv_data, "expert-review.csv", "text/csv", on_click="ignore"
        )
        return

    step = steps[cursor]
    show_context(step)
    show_progress(step, len(dataset["cards"]))
    if step.full_context and step.level != "FULL":
        st.caption("Этот фрагмент совпадает с полным контекстом.")

    draft = progress["draft"]
    prefix = f"review:{store.key}:{st.session_state.widget_revision}:{cursor}"
    first_single = not any(
        row["card_id"] == step.card["id"] and row["decision"] == "single"
        for row in progress["submitted"]
    )
    response = show_questions(step, draft, prefix, first_single)
    next_clicked = st.button("Дальше", type="primary", key=f"{prefix}:next")
    now = timestamp()
    updated_progress = None
    advance = False
    if next_clicked:
        try:
            next_step = None
            if (dataset["questionnaire_version"] == PREFILL_QUESTIONNAIRE_VERSION
                    and cursor + 1 < len(steps)):
                next_step = steps[cursor + 1]
            updated_progress = submit(progress, step, response, now, next_step=next_step)
            advance = True
        except InvalidResponse as error:
            st.error(str(error))
    if not advance and response != draft:
        updated_progress = save_draft(progress, response, now)

    if updated_progress is not None:
        try:
            revision = store.save(revision, {**updated_progress, "last_writer": writer})
        except WriteConflict:
            st.rerun()
        except StorageError:
            st.error("Не удалось сохранить ответ. Нажмите «Дальше» или измените ответ, чтобы повторить запись.")
            return
        st.session_state.snapshot = (source, revision)
        progress = updated_progress
        if advance:
            st.rerun()
    if progress["draft_saved_at"]:
        st.caption("Черновик сохранён")


if __name__ == "__main__":
    main()
