# dictorpus-gloss-picker
🔍✨ Streamlit app for picking the best English gloss among multiple human or machine translation candidates 🧐🔤

```
   ┌─────────────────────────────────────────┐
   │   lake          🥇 (9 votes)             │
   │   small lake    🥈 (4 votes)             │
   │   pond          🥉 (1 vote)              │
   │                                           │
   │   You pick. We remember. Nobody argues.  │
   └─────────────────────────────────────────┘
```

**A tiny Streamlit app for a very unglamorous but very necessary job:**
choosing the single best English gloss when several human editors
(or several translation models) disagree about the same word.

> Lexicographers have been quietly disagreeing about translations since
> the invention of writing. This app just gives that disagreement a UI. 🧑‍⚖️

---

## 🤔 Why does this exist?

The [dictorpus](https://github.com/componavt/dictorpus) project (VepKar corpus)
and its research sandbox [dictorpus-space](https://github.com/componavt/dictorpus-space)
both produce situations where **one concept has multiple candidate English
glosses** and a human needs to pick a winner:

1. **Legacy ambiguity** — old editors typed `"lake"` in one entry and
   `"small lake"` in another, for the same Russian gloss `"небольшое озеро"`.
2. **Model ambiguity** — six different MT models (Google, Helsinki-NLP,
   NLLB, TowerPlus, Hunyuan-MT, ALMA-R) translate the same gloss six
   different ways, and somebody has to adjudicate.

Both problems have **the same shape**: a list of candidates, a frequency
hint, and a human who clicks a button. So instead of building two tools,
we built one. 🪄

---

## 🖼️ What it looks like

```
┌──────────────────────────────────────────────────────┐
│  Task 47 of 312                              NOUN 📘 │
│  Russian gloss: "небольшое озеро"                    │
│  Lemmas affected: 14      Languages: krl, lud, olo   │
│                                                       │
│  ⭐ Suggested: lake                                   │
│                                                       │
│  ○ lake         (9 votes)                            │
│  ○ small lake   (4 votes)                            │
│  ○ pond         (1 vote)                             │
│  ○ ✏️ type your own                                   │
│                                                       │
│  [ Accept ]   [ Skip for now ]   [ ← Back ]          │
└──────────────────────────────────────────────────────┘
```

No JavaScript. No React. No "let's add Kubernetes." Just Streamlit,
a CSV in, a CSV out. 🐍

---

## 🧰 Installation

```bash
git clone https://github.com/componavt/dictorpus-gloss-picker.git
cd dictorpus-gloss-picker
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 🚀 Running it

```bash
streamlit run app.py -- --input data/ambiguous_existing_en_by_task_summary.csv --mode reuse_ambiguous
```

or, in the future, for multi-model adjudication:

```bash
streamlit run app.py -- --input data/03_translation_review_queue.csv --mode model_comparison
```

## 📦 Input / output contract

| Direction | File | Format |
|---|---|---|
| In | `*_summary.csv` or `*_review_queue.csv` | one row per decision task |
| Out | `decisions.csv` | `task_key, accepted_en, decision_source, reviewer, timestamp` |

Decisions are **appended**, never overwritten — because losing a Friday
afternoon of adjudication to a crashed laptop is a special kind of grief. 😱

## 🧪 Status

Early and honest: this repo exists because somebody (hi 👋) had 2063
ambiguous glosses and a strong dislike of guessing. Expect rough edges.

## 📜 License

Same spirit as the parent project — open, low-drama, corpus-friendly.

