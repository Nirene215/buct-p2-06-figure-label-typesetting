"""Compare an independent transcription of a figure with its label plan. No OCR."""
import argparse
import json
import math
import sys
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path


def read_json(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError(f"{path}: duplicate JSON key")
        return obj

    def finite(token):
        number = float(token)
        if not math.isfinite(number):
            raise ValueError(f"{path}: non-finite number")
        return number

    data = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique,
                      parse_constant=finite, parse_float=finite)
    json.dumps(data, ensure_ascii=False).encode("utf-8")  # reject unpaired surrogates
    return data


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def expected_rows(label, version):
    """Return logical rows in reading order, preserving every supplied code point."""
    if version not in ("zh", "en", "zh-en", "en-zh"):
        raise ValueError("version must be zh, en, zh-en or en-zh")
    langs = version.split("-")
    order = label.get("order", langs)
    if not isinstance(order, list) or not order or (
            order != ["shared"] and order != [k for k in langs if k in order]):
        raise ValueError(f"{label.get('id')}: invalid order {order!r} for {version}")
    for lang in order:
        if not nonempty(label.get(lang)):
            raise ValueError(f"{label.get('id')}: missing text for {lang}")
    return [[lang, label[lang]] for lang in order]


def fragment(start, text):
    return {"start": start, "text": text, "codepoints": [f"U+{ord(c):04X}" for c in text]}


def compare(expected, observed):
    want, got = [r[0] for r in expected], [r[0] for r in observed]
    issues, changes = [], []
    if set(want) - set(got):
        issues.append("missing_row")
    if set(got) - set(want):
        issues.append("extra_row")
    if len(set(got)) != len(got):
        issues.append("duplicate_row")
    if [k for k in want if k in got] != [k for k in dict.fromkeys(got) if k in want]:
        issues.append("row_order")
    # Match by language first so reversed rows do not look like text substitutions.
    for lang, text in expected:
        for index, (key, actual) in enumerate(observed):
            if key != lang or text == actual:
                continue
            for op, i, j, p, q in SequenceMatcher(None, text, actual, autojunk=False).get_opcodes():
                if op != "equal":
                    changes.append({"lang": lang, "observed_row": index, "edit": op,
                                    "expected": fragment(i, text[i:j]),
                                    "observed": fragment(p, actual[p:q])})
    if changes:
        issues.append("text_mismatch")
    return issues, changes


def audit(plan, observations):
    if not isinstance(plan, dict) or not isinstance(plan.get("labels"), list) or not plan["labels"]:
        raise ValueError("plan requires a nonempty labels array")
    if not isinstance(observations, list):
        raise ValueError("expected an array of transcriptions")
    targets, by_id = {}, defaultdict(list)
    for item in plan["labels"] + observations:
        if not isinstance(item, dict) or not nonempty(item.get("id")):
            raise ValueError("each item requires a nonempty string id")
    for label in plan["labels"]:
        key = label["id"]
        if key in targets:
            raise ValueError(f"duplicate id in plan: {key!r}")
        targets[key] = expected_rows(label, plan.get("version"))
    for item in observations:
        rows = item.get("rows")
        if not isinstance(rows, list) or not all(
                isinstance(r, list) and len(r) == 2 and nonempty(r[0]) and isinstance(r[1], str)
                for r in rows):
            raise ValueError(f"{item['id']}: rows must be a list of [language, text] pairs")
        by_id[item["id"]].append(rows)

    records = []
    objects = {label["id"]: label.get("object") for label in plan["labels"]}
    for key in dict.fromkeys([*targets, *by_id]):
        expected = targets.get(key, [])
        for rows in by_id[key] or [[]]:
            issues, changes = compare(expected, rows)
            if not by_id[key]:
                issues.append("missing_id")
            if key not in targets:
                issues.append("extra_id")
            if len(by_id[key]) > 1:
                issues.append("duplicate_id")
            records.append({"id": key, "object": objects.get(key), "expected": expected,
                            "observed": rows, "issues": issues, "changes": changes})
    return {"version": plan["version"], "scope": "transcription only, zero-based offsets",
            "matches": not any(r["issues"] for r in records), "records": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("plan", "observed", "audit"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    if args.audit.exists() and any(args.audit.samefile(p) for p in (args.plan, args.observed)):
        raise ValueError("audit path must differ from both inputs")
    report = audit(read_json(args.plan), read_json(args.observed))
    args.audit.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["matches"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RecursionError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(2)
