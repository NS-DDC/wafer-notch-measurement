"""Deterministic 004-style fixtures with explicit opening-edge ground truth."""

import argparse
import importlib.util
import json
import math
import subprocess
import sys
import types
from pathlib import Path
from statistics import median

import cv2
import numpy as np


REPO = Path(__file__).absolute().parent.parent
sys.path.insert(0, str(REPO / "tools"))
from generate_benchmark import Geometry, HEIGHT, WIDTH


LEVELS = (0, 20, 40, 60, 80)
BASELINE = "24114e0"
SPLITS = {"development": 10483, "holdout": 67129}
SCENARIOS = (
    ("disconnected_narrow", "usable", 4),
    ("disconnected_wide", "usable", 4),
    ("near_touch", "usable", 4),
    ("crossing_short", "usable", 4),
    ("straight_with_bowed_glare", "no_notch", 4),
    ("straight_plain", "no_notch", 2),
    ("crossing_long", "occluded", 2),
)


def _geometry(rng, direction, expected):
    return Geometry(
        center_xy=(float(rng.uniform(0.37, 0.55) * WIDTH), float(rng.uniform(0.45, 0.55) * HEIGHT)),
        tilt=float(rng.uniform(-0.14, 0.14)),
        direction=direction,
        depth=float(rng.uniform(0.125, 0.20) * WIDTH) if expected != "no_notch" else 0.0,
        upper_length=float(rng.uniform(0.27, 0.36) * HEIGHT),
        lower_length=float(rng.uniform(0.27, 0.36) * HEIGHT),
        power=float(rng.uniform(1.5, 2.4)),
    )


def _window(value, begin, end, feather):
    return np.minimum(np.clip((value - begin) / feather + 0.5, 0, 1),
                      np.clip((end - value) / feather + 0.5, 0, 1))


def _render(rng, geom, scenario):
    along, _, distance = geom.render_coordinates()
    phase = float(rng.uniform(0, 2 * math.pi))
    white = 252.0 + 2.0 * np.cos(along / 112.0 + phase)
    dark = 30.0 + 5 * np.cos(along / 84.0 + phase) + 5 * np.sin(distance / 14.0)
    band = float(rng.uniform(37, 58)) if scenario != "straight_with_bowed_glare" else 92.0
    rim_alpha = np.clip(distance + 0.5, 0, 1) * (1 - np.clip((distance - band) / 13 + 0.5, 0, 1))
    image = white * (1 - rim_alpha) + dark * rim_alpha
    wave = 1.8 * np.sin(along / 72 + phase)
    if scenario == "disconnected_narrow":
        left, right = 0.40 * band + wave, 0.56 * band + wave
    elif scenario == "disconnected_wide":
        left, right = 0.14 * band + wave, 0.74 * band + wave
    elif scenario in ("near_touch", "crossing_short", "crossing_long"):
        left = float(rng.uniform(1.0, 3.0)) + 0.45 * np.sin(along / 80 + phase)
        right = left + 0.54 * band + wave
    elif scenario == "straight_with_bowed_glare":
        fraction = np.minimum(np.abs(along) / (HEIGHT * 0.34), 1)
        curved = 35 * np.maximum(0, np.cos(fraction * math.pi / 2)) ** 1.65
        left, right = 15 + curved, 30 + curved
    else:
        left = right = -20.0

    specular = _window(distance, left, right, 1.0) if scenario != "straight_plain" else 0.0
    image = image * (1 - specular) + 255 * specular
    if scenario in ("crossing_short", "crossing_long"):
        if scenario == "crossing_long":
            center = float(rng.uniform(-0.045, 0.045) * HEIGHT)
            half_span = float(rng.uniform(0.16, 0.21) * HEIGHT)
        else:
            center = float(rng.choice((-1, 1)) * rng.uniform(0.09, 0.23) * HEIGHT)
            half_span = float(rng.uniform(0.009, 0.023) * HEIGHT)
        bridge = _window(along, center - half_span, center + half_span, 3.5) * _window(distance, -17.0, right, 1.2)
        image = image * (1 - bridge) + 255 * bridge

    blur = float(rng.uniform(0.62, 1.12))
    image = cv2.GaussianBlur(image, (0, 0), sigmaX=blur, sigmaY=blur)
    noise = rng.normal(0, 0.48, image.shape)
    gray = np.clip(np.rint(image + noise), 0, 255).astype(np.uint8)
    clean_mask = np.where((distance >= 0) & (distance < band), 0, 255).astype(np.uint8)
    return gray, clean_mask


def fixtures(split):
    for split_name, split_seed in SPLITS.items():
        if split != "all" and split != split_name:
            continue
        for category, (scenario, expected, count) in enumerate(SCENARIOS):
            for index in range(count):
                rng = np.random.default_rng(np.random.SeedSequence([split_seed, category, index]))
                geom = _geometry(rng, 1 if (category + index) % 2 == 0 else -1, expected)
                image, mask = _render(rng, geom, scenario)
                yield {"id": "{}-{}-{:02d}".format(split_name, scenario, index + 1), "split": split_name,
                       "scenario": scenario, "expected": expected, "truth": geom.truth()}, image, mask


def _load_candidate(path):
    spec = importlib.util.spec_from_file_location("notch_exterior_candidate", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module.__name__] = module
    spec.loader.exec_module(module)
    return module


def _load_baseline(revision):
    details = subprocess.check_output(["git", "-C", str(REPO), "show", revision + ":notch_measure.py"])
    module = types.ModuleType("notch_exterior_baseline")
    module.__file__ = str(REPO / "notch_measure.py")
    sys.modules[module.__name__] = module
    exec(compile(details, module.__file__, "exec"), module.__dict__)
    return module


def _dist(left, right):
    return math.hypot(left[0] - right[0], left[1] - right[1])


def _record(case, function, error_type, image, kwargs):
    row = {key: value for key, value in case.items() if key != "truth"}
    try:
        measured = function(image, **kwargs)
    except error_type as exc:
        row.update(measured=False, error=str(exc))
        return row
    row.update(measured=True, measured_direction=measured.direction, measured_depth_px=measured.depth_px,
               measured_widths_px=measured.widths_px)
    if case["expected"] == "no_notch":
        return row

    truth = case["truth"]
    ref_sections = {section["percent"]: section for section in truth["sections"]}
    sections = {section.percent: section for section in measured.sections}
    width_errors, endpoint_errors = {}, {}
    for level in LEVELS:
        reference, actual = ref_sections[level], sections[level]
        width_errors[level] = abs(actual.width_px - truth["widths_px"][str(level)])
        endpoint_errors[level] = max(_dist(actual.upper_xy, reference["upper_xy"]),
                                     _dist(actual.lower_xy, reference["lower_xy"]))
    direction_ok = measured.direction == truth["direction"]
    depth_error = abs(measured.depth_px - truth["depth_px"])
    tip_error = _dist(measured.tip_xy, truth["tip_xy"])
    row.update(direction_correct=direction_ok, abs_depth_error_px=depth_error,
               abs_width_errors_px=width_errors, max_endpoint_errors_px=endpoint_errors, tip_error_px=tip_error,
               inner_width_ok=direction_ok and depth_error <= max(3, 0.04 * truth["depth_px"])
               and all(width_errors[level] <= max(5, 0.035 * truth["widths_px"][str(level)]) for level in LEVELS[1:]),
               inner_edge_ok=direction_ok and max(endpoint_errors[level] for level in LEVELS[1:]) <= 8,
               tip_location_ok=direction_ok and tip_error <= 8,
               zero_endpoints_ok=direction_ok and endpoint_errors[0] <= 8)
    return row


def _median(values):
    return round(median(values), 4) if values else None


def _summary(rows):
    regular = [row for row in rows if row["expected"] == "usable"]
    rejected = [row for row in rows if row["expected"] == "no_notch"]
    occluded = [row for row in rows if row["expected"] == "occluded"]
    measured = [row for row in regular if row["measured"]]
    return {
        "usable_cases": len(regular), "usable_measurements": len(measured),
        "inner_width_pass": sum(row["inner_width_ok"] for row in measured),
        "inner_edge_pass": sum(row["inner_edge_ok"] for row in measured),
        "tip_location_pass": sum(row["tip_location_ok"] for row in measured),
        "zero_endpoints_pass": sum(row["zero_endpoints_ok"] for row in measured),
        "median_abs_depth_error_px": _median([row["abs_depth_error_px"] for row in measured]),
        "median_abs_width_0_error_px": _median([row["abs_width_errors_px"][0] for row in measured]),
        "median_max_endpoint_0_error_px": _median([row["max_endpoint_errors_px"][0] for row in measured]),
        "median_max_inner_endpoint_error_px": _median([max(row["max_endpoint_errors_px"][level] for level in LEVELS[1:])
                                                       for row in measured]),
        "no_notch_controls": len(rejected), "no_notch_false_measurements": sum(row["measured"] for row in rejected),
        "occluded_controls": len(occluded), "occluded_measurements": sum(row["measured"] for row in occluded),
    }


def _image_modes(args, baseline, candidate):
    modes = {"baseline_inner": (baseline.measure_notch, baseline.NotchMeasurementError, {"edge": "inner"}),
             "baseline_white_background": (baseline.measure_notch, baseline.NotchMeasurementError,
                                           {"edge": "white_background"}),
             "candidate_default": (candidate.measure_notch, candidate.NotchMeasurementError, {})}
    for edge in args.edge:
        modes["candidate_" + edge] = (candidate.measure_notch, candidate.NotchMeasurementError, {"edge": edge})
    return modes


def _compare_mask_formats(candidate, mask, case_id):
    function = candidate.measure_notch_binary
    variants = {
        "uint8_0255": (mask, {}),
        "boolean": (mask == 255, {}),
        "uint8_01": ((mask // 255).astype(np.uint8), {}),
        "inverted_0255": (255 - mask, {"background": "black"}),
    }
    measurements, errors = {}, {}
    for name, (image, kwargs) in variants.items():
        try:
            measurements[name] = function(image, **kwargs)
        except candidate.NotchMeasurementError as exc:
            errors[name] = str(exc)
    return {
        "id": case_id,
        "default_measured": "uint8_0255" in measurements,
        "equivalent_to_default": {name: name in measurements and "uint8_0255" in measurements
                                  and measurements[name] == measurements["uint8_0255"]
                                  for name in variants if name != "uint8_0255"},
        "measurement_errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline", default=BASELINE, help="Baseline detector git commit.")
    parser.add_argument("--candidate", type=Path, default=REPO / "notch_measure.py")
    parser.add_argument("--split", choices=("all", *SPLITS), default="all")
    parser.add_argument("--edge", action="append", default=[], help="Additional explicit candidate edge mode.")
    parser.add_argument("--details", action="store_true", help="Include per-case records and exact truth.")
    parser.add_argument("--binary", action="store_true", help="Also test white-background ideal and thresholded masks.")
    args = parser.parse_args()
    baseline, candidate = _load_baseline(args.baseline), _load_candidate(args.candidate)
    modes = _image_modes(args, baseline, candidate)
    binary_modes = {}
    if args.binary:
        function = getattr(candidate, "measure_notch_binary", None)
        if function is None:
            parser.error("Candidate has no measure_notch_binary yet")
        binary_modes = {"binary_ideal_default": (function, {}), "binary_threshold247_default": (function, {}),
                        "binary_ideal_explicit_inverted": (function, {"background": "black"})}
    records = {name: [] for name in (*modes, *binary_modes)}
    truth_cases = []
    format_probes = {}
    for case, image, mask in fixtures(args.split):
        if args.details:
            truth_cases.append(case)
        for mode, (function, error_type, kwargs) in modes.items():
            records[mode].append(_record(case, function, error_type, image, kwargs))
        for mode, (function, kwargs) in binary_modes.items():
            if mode == "binary_threshold247_default":
                test_mask = np.where(image >= 247, 255, 0).astype(np.uint8)
            elif mode == "binary_ideal_explicit_inverted":
                test_mask = 255 - mask
            else:
                test_mask = mask
            # Ideal analytic masks remove occlusion; score their restored geometry as usable.
            scoring_case = dict(case, expected="usable") if mode.startswith("binary_ideal") and case["expected"] == "occluded" else case
            records[mode].append(_record(scoring_case, function, candidate.NotchMeasurementError, test_mask, kwargs))
        if args.binary and case["expected"] == "usable" and case["truth"]["direction"] not in format_probes:
            format_probes[case["truth"]["direction"]] = _compare_mask_formats(candidate, mask, case["id"])
    summaries = {mode: {"all": _summary(rows),
                        "scenarios": {scenario: _summary([row for row in rows if row["scenario"] == scenario])
                                      for scenario, _, _ in SCENARIOS},
                        "splits": {split: _summary([row for row in rows if row["split"] == split])
                                   for split in SPLITS if args.split in ("all", split)}} for mode, rows in records.items()}
    output = {
        "baseline_revision": args.baseline, "python": sys.version.split()[0], "opencv": cv2.__version__,
        "numpy": np.__version__, "source_size_px": [WIDTH, HEIGHT], "split_seeds": SPLITS,
        "ground_truth": "Analytic opening boundary before rendering saturated reflections",
        "thresholds": {"inner_width_pass": "correct direction; depth <= max(3 px, 4%); width errors at 20-80% <= max(5 px, 3.5%)",
                       "inner_edge_pass": "correct direction; all 20-80% endpoint errors <= 8 px",
                       "tip_location_pass": "correct direction; tip Euclidean error <= 8 px; evaluated separately from endpoint accuracy",
                       "zero_endpoints_pass": "correct direction; both estimated 0% endpoints within 8 px"},
        "note": "Occlusion controls are reported separately. Ideal binary masks restore occluded geometry and are scored usable.",
        "modes": summaries,
    }
    if args.details:
        output.update(cases=truth_cases, records=records)
    if args.binary:
        output["binary_format_probes"] = format_probes
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    for mode, summary in summaries.items():
        s = summary["all"]
        print("{}: usable {}/{}; width {}; edge {}; 0% corners {}; false {}/{}; occluded {}/{}".format(
            mode, s["usable_measurements"], s["usable_cases"], s["inner_width_pass"], s["inner_edge_pass"],
            s["zero_endpoints_pass"], s["no_notch_false_measurements"], s["no_notch_controls"],
            s["occluded_measurements"], s["occluded_controls"]))
    print(args.out)


if __name__ == "__main__":
    main()
