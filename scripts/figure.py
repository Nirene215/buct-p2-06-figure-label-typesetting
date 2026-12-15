"""Make an edit mask, composite an aligned model edit or check a finished figure."""
import argparse
import json
import sys
from pathlib import Path

try:
    from PIL import Image, ImageChops
except ImportError:
    sys.exit("Pillow is unavailable. Use the model-only workflow in SKILL.md.")

from proofread import expected_rows, read_json


def load_image(path):
    with Image.open(path) as img:
        if getattr(img, "n_frames", 1) != 1 or img.getexif().get(274, 1) != 1:
            raise ValueError(f"{path}: need one frame in displayed orientation")
        if img.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}:
            raise ValueError(f"{path}: unsupported mode {img.mode}, avoid lossy conversion")
        return img.convert("RGBA")


def overlaps(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def geometry(plan, width, height):
    def rect(box):
        if (not isinstance(box, list) or len(box) != 4
                or any(type(i) is not int for i in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
            raise ValueError(f"invalid or out-of-bounds rectangle {box!r}")
        return tuple(box)

    if not isinstance(plan, dict) or plan["size"] != [width, height]:
        raise ValueError(f"plan size must match original {[width, height]}")
    protected = [(rect(r), "keep") for r in plan.get("keep", [])]
    labels = plan["labels"]
    if not isinstance(labels, list) or not labels:
        raise ValueError("plan requires labels")
    seen = set()
    for label in labels:
        key = label["id"]
        if not isinstance(key, str) or not key.strip() or key in seen:
            raise ValueError(f"invalid or duplicate id {key!r}")
        seen.add(key)
        label["_rows"] = expected_rows(label, plan["version"])
        erase = label["erase"]
        if not isinstance(erase, list):
            raise ValueError(f"{key}: erase must be an array of rectangles")
        regions = [rect(label["box"])] + [rect(r) for r in erase]
        for region in regions:
            for old, owner in protected:
                if overlaps(region, old):
                    raise ValueError(f"{key} {region} overlaps {owner} {old}")
        protected.extend((r, key) for r in regions)


def allowed(plan, full):
    mask = Image.new("L", tuple(plan["size"]))
    for label in plan["labels"]:
        for rect in label["erase"]:
            mask.paste(255, tuple(rect))
        if full:
            mask.paste(255, tuple(label["box"]))
    return mask


def changed(a, b):
    diff = ImageChops.difference(a, b)
    result = diff.getchannel(0)
    for i in range(1, 4):  # include RGB differences even when alpha does not change
        result = ImageChops.lighter(result, diff.getchannel(i))
    return result


def count(diff):
    return diff.width * diff.height - diff.histogram()[0]


def check(plan, original, final, layers, plate):
    delta = changed(original, final)
    outside = ImageChops.subtract(delta, allowed(plan, True))
    report = dict(version=plan["version"], size=plan["size"], changed_pixels=count(delta),
                  outside_pixels=count(outside), outside_bbox=outside.getbbox(), labels=[])
    for label in plan["labels"]:
        key, box = label["id"], tuple(label["box"])
        record = dict(id=key, box=box, erase=label["erase"], changed_in_box=count(delta.crop(box)))
        if key in layers:
            record.update(layers[key][1])
        if plate is not None:
            record["unchanged_edit_windows"] = [
                r for r in label["erase"] if not changed(plate.crop(tuple(r)), original.crop(tuple(r))).getbbox()]
        report["labels"].append(record)
    if layers:
        # Stricter than comparing against the full text rectangles.
        extra = ImageChops.subtract(delta, allowed(plan, False))
        for label in plan["labels"]:
            ink = layers[label["id"]][0].getchannel("A")
            extra.paste(0, tuple(label["box"]), ink.point(lambda a: 255 if a else 0))
        report["outside_erase_and_ink_pixels"] = count(extra)
    report["scope"] = "decoded RGBA differences only; inspect backgrounds, text and relations visually"
    return report


def save_png(img, path, source=None):
    options = {}
    if source is not None:
        options = {k: source.info[k] for k in ("icc_profile", "dpi") if source.info.get(k)}
        if img.getchannel("A").getextrema() == (255, 255):
            img = img.convert("RGB")
    if path.suffix.lower() != ".png":
        raise ValueError("use a .png destination")
    img.save(path, format="PNG", **options)


def distinct(inputs, outputs):
    used = list(inputs)
    for path in outputs:
        if any(path.resolve() == p.resolve() or (path.exists() and p.exists() and path.samefile(p))
               for p in used):
            raise ValueError(f"output must be distinct from all other files: {path}")
        used.append(path)


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="command", required=True)
    for mode in ("mask", "fit", "render", "merge", "check"):
        sub = cmds.add_parser(mode)
        sub.add_argument("plan", type=Path)
        sub.add_argument("original", type=Path)
        if mode not in ("mask", "fit"):
            sub.add_argument("candidate", type=Path, help="aligned clean plate, model edit, or final")
        if mode not in ("check", "fit"):
            sub.add_argument("png", type=Path)
        if mode == "mask":
            sub.add_argument("--full", action="store_true", help="also allow the new text boxes")
        else:
            sub.add_argument("report", type=Path)
    args = parser.parse_args()
    mode = args.command
    plan, source = read_json(args.plan), load_image(args.original)
    geometry(plan, *source.size)
    inputs = [args.plan, args.original]
    if mode == "fit":
        distinct(inputs, [args.report])
        from lettering import typeset
        layout = {key: info for key, (_, info) in typeset(plan, args.plan.resolve().parent).items()}
        args.report.write_text(json.dumps(layout, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        return 0
    if mode == "mask":
        distinct(inputs, [args.png])
        mask = allowed(plan, args.full)
        if not mask.getbbox():
            raise ValueError("empty mask; use --full for a direct text edit")
        save_png(mask, args.png)
        return 0
    inputs.append(args.candidate)
    candidate = load_image(args.candidate)
    if source.size != candidate.size:
        raise ValueError("candidate size mismatch; restore registration before compositing")
    layers = {}
    if mode == "check":
        distinct(inputs, [args.report])
        final = candidate
    else:
        distinct(inputs, [args.png, args.report])
        if mode == "render":
            from lettering import typeset
            layers = typeset(plan, args.plan.resolve().parent)
        mask = allowed(plan, mode == "merge")
        if not mask.getbbox():
            raise ValueError("no model edit area; use a direct edit for new text")
        final = Image.composite(candidate, source, mask)
        for label in plan["labels"]:
            if label["id"] in layers:
                layer, info = layers[label["id"]]
                box = tuple(label["box"])
                before = final.crop(box)
                final.alpha_composite(layer, dest=box[:2])
                info["ink_changed_pixels"] = count(changed(before, final.crop(box)))
                if not info["ink_changed_pixels"]:
                    raise ValueError(f"{label['id']}: text made no visible change to the plate")
        save_png(final, args.png, source)
        final = load_image(args.png)  # audit the saved pixels
    report = check(plan, source, final, layers, candidate if mode != "check" else None)
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    print(f"changed={report['changed_pixels']} outside={report['outside_pixels']}; inspect {args.report}")
    if report["outside_pixels"] or report.get("outside_erase_and_ink_pixels", 0):
        return 1
    if any(not row["changed_in_box"] or row.get("unchanged_edit_windows") for row in report["labels"]):
        print("REVIEW: unchanged box or clean-up window; verify that the edit took effect.")
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (ValueError, OSError, TypeError, KeyError, IndexError, AttributeError, ImportError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(2)
