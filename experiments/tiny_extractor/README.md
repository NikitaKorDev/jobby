# Tiny extractor experiment (2026-11-20)

Can a small model trained on our own scraped data replace qwen3.5:2b for
"which technologies does this description require / list as nice to have"?
That extraction is what jobby runs the LLM for on boards without structured
tech lists (bulldog, olx, part of nofluff).

## Setup

- **Labels for free:** justjoin and nofluff list required / nice technologies
  separately from the free-text description. 10,951 listings after removing
  12,730 duplicate descriptions; train / dev / test split **by company**
  (8361 / 1067 / 1523).
- **Framing:** technology mentions are found with a vocabulary (pruned of
  common words using train statistics only); each (listing, technology)
  candidate is labeled required / nice / other.
- **Truth is the board list**, which is a recruiter's short "top skills" list
  (justjoin median 5, nofluff 7), not everything the text names. Only ~65% of
  board-required technologies appear in the description at all: that is the
  recall ceiling for every text-only method, the LLM included.
- **Verdict:** jobby's rule (more than `max_missing_required` required
  technologies missing from the resume -> no), computed from the prediction
  vs from the board list. Balanced accuracy, because the board lists say
  "no" for ~60% of listings.

## Results (same 150 test listings for every method)

| method | required F1 | nice F1 | verdict balanced acc. | s / listing | size |
|---|---|---|---|---|---|
| **logistic regression** | **0.466** | **0.65** | **0.62–0.63** | **0.015** | **2 MB** |
| qwen3.5:2b (production prompt) | 0.460 | 0.35 | 0.62 | 21.5 | 2 GB |
| MiniLM-L6 encoder, fine-tuned (40k candidates, 27 min) | 0.43 | 0.00 | 0.58–0.60 | 0.21 | 424 MB |
| salience top-9 (rule) | 0.41 | - | 0.57 | ~0 | - |
| section headers (rule) | 0.36 | 0.56 | 0.60 | ~0 | - |
| GLiNER2.5-multi, zero-shot | 0.34 | 0.33 | 0.59 | 1.8 | ~1.2 GB |
| every mention = required (rule) | 0.33 | - | 0.57 | ~0 | - |

Full test set (1523 listings): logistic regression 0.446, encoder 0.424.
qwen failed on 2/150 listings (JSON cut off at `num_predict: 320`).

On the target boards (1165 listings, no labels) the logistic regression
predicts 5.5 required technologies per listing (qwen 5.1) and reaches the
same verdict as jobby's stored qwen extraction on 69% of the 104 listings
both evaluated (encoder: 73%).

## Takeaways

1. The 2 MB linear model ties qwen3.5:2b on this task at ~1/1400 of the time,
   with no output-format failures and far better nice-to-have detection.
2. Most of the signal is a per-technology prior (`tech=python` -> usually
   listed, `tech=banking` -> not) plus salience (count, title, position).
   A linear model gets that directly; the small transformer must learn it
   from fewer examples and did worse at this training budget.
3. GLiNER2 zero-shot over-extracts (skills, duties) and returns Polish
   inflected forms ("firewalli") that don't match canonical tag names.
4. The ceiling matters more than the model: from text alone, every method
   reproduces the board-list verdict only ~60% of the time (balanced).
5. On this hybrid CPU (4P + 8E + 2LP cores) PyTorch trains ~6x faster on 6
   threads than on 14.

## Run

```bash
python3.14 -m venv .venv-exp && .venv-exp/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
.venv-exp/bin/pip install transformers scikit-learn gliner2 duckdb pyyaml httpx numpy python-docx
P=.venv-exp/bin/python
$P -m experiments.tiny_extractor.build_dataset   # ~1 min
$P -m experiments.tiny_extractor.baselines       # rules + logistic regression, ~8 min
$P -m experiments.tiny_extractor.probs           # probabilities for re-tuning
$P -m experiments.tiny_extractor.eval_qwen       # needs Ollama, ~55 min
$P -m experiments.tiny_extractor.train_encoder --train-n 40000   # ~45 min
$P -m experiments.tiny_extractor.target_compare
$P -m experiments.tiny_extractor.eval_gliner     # ~8 min
$P -m experiments.tiny_extractor.report          # -> out/report.md
```

`out/` (datasets, models, predictions, report) is gitignored.

## In jobby

The feature code lives in `jobby/determinator/tech_model.py` (these scripts
import it from there). `export_model` turns the logistic regression into the
JSON jobby loads (`models/tech_extractor.json`, gitignored), after checking
that pure-Python scoring equals scikit-learn and that jobby reproduces the
experiment's predictions on every test listing.

```bash
$P -m experiments.tiny_extractor.export_model
```

Sandboxed test run (the real `data/jobby.sqlite3` is only read):

```bash
$P -m experiments.tiny_extractor.test_run prepare     # copy DB + config to data/test-run/
python -m jobby --config data/test-run/jobby.yaml run --text-only
$P -m experiments.tiny_extractor.test_run compare     # old LLM vs new verdicts
```
