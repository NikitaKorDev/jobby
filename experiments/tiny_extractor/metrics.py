"""Scoring shared by every method.

  required P/R/F1   predicted required set vs the board's required list (micro)
  nice F1           only on listings whose board fills a nice-to-have list
  decision          jobby's rule "more than max_missing_required required
                    technologies missing from the resume -> no", computed
                    from the prediction and from the board list; agreement,
                    false rejects (rule says no, board list says yes) and
                    false passes
"""

from __future__ import annotations

from jobby.search.normalize import is_non_tech

from .common import ROOT, tags


def known_technologies() -> set[str]:
    from jobby.determinator.resume_tags import load

    path = ROOT / "config" / "resume_tags.yaml"
    return tags().canonical_set(load(path)) if path.is_file() else set()


def max_missing_required() -> int:
    import yaml

    raw = yaml.safe_load((ROOT / "config" / "criteria.yaml").read_text(encoding="utf-8")) or {}
    return int(raw.get("max_missing_required", 0))


def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return p, r, (2 * p * r / (p + r) if p + r else 0.0)


def required_f1(preds: dict[str, dict], listings: list[dict]) -> float:
    tp = fp = fn = 0
    for x in listings:
        truth, pred = set(x["required"]), set((preds.get(x["job_id"]) or {}).get("required") or [])
        tp += len(truth & pred); fp += len(pred - truth); fn += len(truth - pred)
    return prf(tp, fp, fn)[2]


def evaluate(preds: dict[str, dict], listings: list[dict], *, known: set[str], max_missing: int) -> dict:
    tp = fp = fn = ceil_hit = 0
    ntp = nfp = nfn = 0
    agree = false_reject = false_pass = board_no = both_no = both_yes = 0
    abs_err = 0
    missing_preds = 0
    for x in listings:
        pred_row = preds.get(x["job_id"])
        if pred_row is None:
            missing_preds += 1
            pred_row = {"required": [], "nice": []}
        truth, pred = set(x["required"]), set(pred_row.get("required") or [])
        found = {m[0] for m in x["mentions"]}
        tp += len(truth & pred); fp += len(pred - truth); fn += len(truth - pred)
        ceil_hit += len(truth & found)
        if x["nice"]:
            tn, pn = set(x["nice"]), set(pred_row.get("nice") or [])
            ntp += len(tn & pn); nfp += len(pn - tn); nfn += len(tn - pn)

        def missing(names: set[str]) -> int:
            return sum(1 for name in names if name not in known and not is_non_tech(name))

        m_true, m_pred = missing(truth), missing(pred)
        d_true, d_pred = m_true > max_missing, m_pred > max_missing
        board_no += d_true
        agree += d_true == d_pred
        false_reject += d_pred and not d_true
        false_pass += d_true and not d_pred
        both_no += d_true and d_pred
        both_yes += not d_true and not d_pred
        abs_err += abs(m_true - m_pred)
    n = len(listings)
    p, r, f = prf(tp, fp, fn)
    _, _, nf = prf(ntp, nfp, nfn)
    return {
        "listings": n,
        "no_prediction": missing_preds,
        "req_precision": round(p, 3),
        "req_recall": round(r, 3),
        "req_f1": round(f, 3),
        "req_recall_ceiling": round(ceil_hit / max(1, tp + fn), 3),
        "nice_f1": round(nf, 3),
        "decision_agreement": round(agree / max(1, n), 3),
        # The board lists say "no" for most listings, so plain agreement
        # flatters "always no"; balanced accuracy weighs both verdicts equally.
        "decision_balanced_acc": round(
            0.5 * (both_no / max(1, board_no) + both_yes / max(1, n - board_no)), 3
        ),
        "false_reject_rate": round(false_reject / max(1, n), 3),
        "false_pass_rate": round(false_pass / max(1, n), 3),
        "board_says_no_rate": round(board_no / max(1, n), 3),
        "missing_count_mae": round(abs_err / max(1, n), 2),
    }
