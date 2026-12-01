"""Score U-notch measurements against analytic contours and count legacy detections."""

import argparse
import importlib.util
import json
import math
import sys
import zipfile
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

import cv2
import numpy as np


LEVELS = (0, 20, 40, 60, 80)
INTERIOR = LEVELS[1:]
GATES = {
    "depth_min_px": 3.0,
    "depth_fraction": 0.08,
    "width_min_px": 4.0,
    "width_fraction": 0.06,
    "endpoint_min_px": 6.0,
    "endpoint_width_fraction": 0.03,
}


def load_detector(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError("Could not load detector from {}".format(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def decode(data):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None:
        raise ValueError("A test image could not be decoded")
    return image


def detect(module, image):
    try:
        return module.measure_notch(image), None
    except module.NotchMeasurementError as exc:
        return None, str(exc)


def evaluate_case(case, result, error):
    record = {
        "id": case["id"], "split": case["split"], "scenario": case["scenario"],
        "expected_notch": case["expected_notch"], "detected": result is not None,
    }
    if error is not None:
        record["error"] = error
    if not case["expected_notch"] or result is None:
        return record

    reference_widths = case["widths_px"]
    expected_sections = {int(s["percent"]): s for s in case["sections"]}
    measured_sections = {s.percent: s for s in result.sections}
    widths = result.widths_px
    depth_error = abs(result.depth_px - case["depth_px"])
    width_errors = {str(p): abs(widths[p] - reference_widths[str(p)]) for p in LEVELS}
    endpoint_errors = {
        str(p): max(math.dist(measured_sections[p].upper_xy, expected_sections[p]["upper_xy"]),
                    math.dist(measured_sections[p].lower_xy, expected_sections[p]["lower_xy"]))
        for p in INTERIOR
    }
    depth_pass = depth_error <= max(GATES["depth_min_px"], GATES["depth_fraction"] * case["depth_px"])
    width_pass = all(width_errors[str(p)] <= max(GATES["width_min_px"],
                     GATES["width_fraction"] * reference_widths[str(p)]) for p in INTERIOR)
    endpoint_pass = all(endpoint_errors[str(p)] <= max(GATES["endpoint_min_px"],
                        GATES["endpoint_width_fraction"] * reference_widths[str(p)]) for p in INTERIOR)
    record.update(
        direction_match=result.direction == case["direction"],
        depth_error_px=depth_error,
        width_errors_px=width_errors,
        endpoint_errors_px=endpoint_errors,
        tip_error_px=math.dist(result.tip_xy, case["tip_xy"]),
        measurement_pass=result.direction == case["direction"] and depth_pass and width_pass,
        contour_pass=result.direction == case["direction"] and depth_pass and width_pass and endpoint_pass,
    )
    return record


def summarize(records):
    positives = [row for row in records if row["expected_notch"]]
    negatives = [row for row in records if not row["expected_notch"]]
    detected = [row for row in positives if row["detected"]]
    report = {
        "positives": len(positives),
        "detected": len(detected),
        "missed": len(positives) - len(detected),
        "measurement_pass": sum(row["measurement_pass"] for row in detected),
        "contour_pass": sum(row["contour_pass"] for row in detected),
        "negatives": len(negatives),
        "false_positives": sum(row["detected"] for row in negatives),
    }
    if detected:
        report.update(
            mean_abs_depth_error_px=round(mean(row["depth_error_px"] for row in detected), 3),
            mean_abs_width_error_px={str(p): round(mean(row["width_errors_px"][str(p)] for row in detected), 3)
                                     for p in LEVELS},
            median_abs_interior_width_error_px=round(median(row["width_errors_px"][str(p)]
                                                            for row in detected for p in INTERIOR), 3),
            median_tip_error_px=round(median(row["tip_error_px"] for row in detected), 3),
        )
    return report


def summarize_splits(records):
    by_split = defaultdict(list)
    for row in records:
        by_split[row["split"]].append(row)
    result = {}
    for split, split_rows in sorted(by_split.items()):
        scenarios = defaultdict(list)
        for row in split_rows:
            scenarios[row["scenario"]].append(row)
        result[split] = {"summary": summarize(split_rows),
                         "scenarios": {name: summarize(rows) for name, rows in sorted(scenarios.items())}}
    return result


def original_counts(source_zip, methods):
    report = defaultdict(lambda: {"total": 0, **{method: {"detected": 0} for method in methods}})
    with zipfile.ZipFile(source_zip) as archive:
        for entry in archive.infolist():
            if entry.is_dir() or Path(entry.filename).suffix.lower() != ".png":
                continue
            name = Path(entry.filename).name.lower()
            category = "real_upscaled" if name.startswith("real_upscaled_") else "other_png"
            group = report[category]
            group["total"] += 1
            image = decode(archive.read(entry))
            measurements = {}
            for method, module in methods.items():
                result, _ = detect(module, image)
                group[method]["detected"] += int(result is not None)
                measurements[method] = result
            before = measurements.get("baseline")
            after = measurements["candidate"]
            if before is not None and after is not None:
                group["both_detected"] = group.get("both_detected", 0) + 1
                unchanged = (before.direction == after.direction and before.depth_px == after.depth_px
                             and before.widths_px == after.widths_px and before.tip_xy == after.tip_xy)
                group["identical_measurements"] = group.get("identical_measurements", 0) + int(unchanged)
    return dict(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--candidate", type=Path, default=Path(__file__).parent.parent / "notch_measure.py")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--split", choices=("all", "development", "holdout"), default="all")
    parser.add_argument("--original-zip", type=Path, help="Include counts only for unlabeled attachment images")
    parser.add_argument("--details", action="store_true", help="Include per-case synthetic results")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    cases = [case for case in manifest["cases"] if args.split in ("all", case["split"])]
    if not cases or tuple(manifest["levels"]) != LEVELS:
        parser.error("Expected test cases with analytic truth at 0, 20, 40, 60 and 80%")
    methods = {"candidate": load_detector(args.candidate, "benchmark_candidate")}
    if args.baseline is not None:
        methods["baseline"] = load_detector(args.baseline, "benchmark_baseline")
    records = {method: [] for method in methods}
    for case in cases:
        image = decode((args.manifest.parent / case["image"]).read_bytes())
        for method, module in methods.items():
            result, error = detect(module, image)
            records[method].append(evaluate_case(case, result, error))

    report = {
        "fixture_version": manifest["version"],
        "fixture_image_size_px": manifest["image_size"],
        "scored_levels": list(INTERIOR),
        "thresholds": GATES,
        "python_version": sys.version.split()[0],
        "numpy_version": np.__version__,
        "opencv_version": cv2.__version__,
        "methods": {method: summarize_splits(rows) for method, rows in records.items()},
    }
    if args.original_zip is not None:
        report["unlabeled_original"] = original_counts(args.original_zip, methods)
    if args.details:
        report["synthetic_cases"] = records
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out is None:
        print(payload, end="")
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
        print(args.out)


if __name__ == "__main__":
    main()
