"""Read-only checks for one case, its result.json and explicitly listed files."""
import argparse
import json
import math
import sys
from pathlib import Path


def unique_object(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate JSON key {key!r}")
        data[key] = value
    return data


def finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite number {token}")
    return value


def read_object(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"),
                          object_pairs_hook=unique_object,
                          parse_constant=finite, parse_float=finite)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        json.dumps(data, ensure_ascii=False).encode("utf-8")  # unpaired surrogates
        return data
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def required_keys(spec, data, where):
    checked = False
    for key in ("required", "required_fields", "required_keys", "required_result_fields",
                "result_json_required_fields", "required_result_json_fields"):
        names = spec.get(key)
        if not isinstance(names, list) or not names:
            continue
        for entry in names:
            name = entry.get("name") if isinstance(entry, dict) else entry
            if not isinstance(name, str) or not name:
                print(f"REVIEW: unrecognized {key} entry {entry!r}")
                continue
            if name not in data:
                raise ValueError(f"{where}: missing {name!r}")
            checked = True
    return checked


def basic_schema(spec, value, where="$"):
    """Subset used without jsonschema. Do not infer types from sample values."""
    if not isinstance(spec, dict):
        return
    types = {"object": dict, "array": list, "string": str, "boolean": bool,
             "integer": int, "number": (int, float), "null": type(None)}
    kind = spec.get("type")
    if isinstance(kind, str) and kind in types:
        ok = isinstance(value, types[kind])
        if kind in ("number", "integer"):
            ok = type(value) in (int, float) and (kind == "number" or int(value) == value)
        if not ok:
            raise ValueError(f"{where}: expected {kind}")
    if isinstance(value, dict):
        required_keys(spec, value, where)
        props = spec.get("properties", {})
        if isinstance(props, dict):
            for key in value.keys() & props.keys():
                basic_schema(props[key], value[key], f"{where}.{key}")
    elif isinstance(value, list) and isinstance(spec.get("items"), dict):
        for i, item in enumerate(value):
            basic_schema(spec["items"], item, f"{where}[{i}]")


def external_refs(node):
    if isinstance(node, list):
        return any(map(external_refs, node))
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef") and not str(value).startswith("#"):
                return True
            if external_refs(value):
                return True
    return False


def check_contract(spec, result):
    if not isinstance(spec, dict):
        return False
    checked = required_keys(spec, result, "$")
    schema_keys = {"$schema", "$ref", "properties", "allOf", "anyOf", "oneOf",
                   "additionalProperties"}
    if schema_keys.intersection(spec) or spec.get("type") == "object":
        try:
            if external_refs(spec):
                raise ImportError("external references disabled")
            import jsonschema
        except ImportError as exc:
            print(f"REVIEW: {exc}. Only simple types and required keys checked.")
            basic_schema(spec, result)
        else:
            try:
                jsonschema.validate(instance=result, schema=spec)
            except jsonschema.ValidationError as exc:
                raise ValueError(f"result at {list(exc.path)}: {exc.message}") from exc
            except Exception as exc:
                print(f"REVIEW: schema could not be evaluated ({exc}). Using basic checks.")
                basic_schema(spec, result)
        checked = True
    for key in ("result.json", "result_json", "result", "result_schema", "result_json_schema",
                "json_schema", "schema"):
        if key in spec:
            checked = check_contract(spec[key], result) or checked
    return checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--result", required=True, type=Path)
    parser.add_argument("--file", action="append", type=Path, default=[],
                        help="file relative to result directory, repeat for each artifact")
    args = parser.parse_args()
    case, result = read_object(args.case), read_object(args.result)
    expected, actual = case.get("case_id"), result.get("case_id")
    if type(expected) not in (str, int, float) or not str(expected).strip():
        raise ValueError("missing or invalid case_id in case")
    if type(expected) is not type(actual) or expected != actual:
        raise ValueError("case_id missing or different in result")

    root = args.result.parent.resolve()
    for name in args.file:
        path = (root / name).resolve()
        if name.anchor or ".." in name.parts or root not in path.parents:
            raise ValueError(f"file must stay inside output directory: {name}")
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"missing or empty file: {name}")

    print(f"Checked JSON, case_id and {len(args.file)} explicitly listed file(s).")
    if not check_contract(case.get("output_contract"), result):
        print("REVIEW: missing or unrecognized output_contract. Check it manually.")
        return 2
    print("Review remaining contract rules, paths in metadata and artifact contents manually.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError) as error:
        sys.exit(f"ERROR: {error}")
