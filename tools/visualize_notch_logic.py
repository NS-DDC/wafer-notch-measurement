"""Render the actual trace stages and 0% geometry for a notch input image."""

import argparse
import json
import math
import sys
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
import notch_measure as detector


INK = (34, 35, 36)
SOFT_TEXT = (95, 94, 90)
PAPER = (247, 247, 245)
WHITE = (255, 255, 255)
GRID = (219, 221, 219)
INNER = (30, 151, 243)
WHITE_CAVITY = (194, 228, 57)
PLOT_CURVE = (152, 108, 16)
THRESHOLD = (36, 123, 218)
RIM = (81, 89, 85)
FONT = cv2.FONT_HERSHEY_SIMPLEX
THUMBNAIL = (288, 346)


def capture_trace(image, mode):
    """Observe the production calls that supply the returned measurement."""
    trace_data = {}
    choose = detector._choose_trace
    refine = detector._refine_trace

    def observe_coarse(gradient, rows, edge, options, white_evidence=None):
        selected = choose(gradient, rows, edge, options, white_evidence=white_evidence)
        cue = None if white_evidence is None else white_evidence[0 if selected.polarity == -1 else 1]
        trace_data.update(gradient=gradient, rows=rows, trace=selected, cue=cue, options=options)
        return selected

    def observe_native(gray, trace, rows, reduced_shape, *, bridge_gaps=False):
        refined = refine(gray, trace, rows, reduced_shape, bridge_gaps=bridge_gaps)
        trace_data["native_x"] = refined
        return refined

    with patch.object(detector, "_choose_trace", side_effect=observe_coarse), \
            patch.object(detector, "_refine_trace", side_effect=observe_native):
        trace_data["measurement"] = detector.measure_notch(image, edge=mode)
    return trace_data


def text(canvas, label, position, scale=0.52, color=INK, thickness=1):
    cv2.putText(canvas, label, position, FONT, scale, color, thickness, cv2.LINE_AA)


def thumb(image):
    return cv2.resize(image, THUMBNAIL, interpolation=cv2.INTER_AREA)


def path_on_thumbnail(canvas, xs, ys, source_shape, color, *, halo=True):
    h, w = source_shape[:2]
    dst_w, dst_h = THUMBNAIL
    px = (np.asarray(xs) + 0.5) * dst_w / w - 0.5
    py = (np.asarray(ys) + 0.5) * dst_h / h - 0.5
    points = np.rint(np.column_stack((px, py))).astype(np.int32)
    if halo:
        cv2.polylines(canvas, [points], False, INK, 4, cv2.LINE_AA)
    cv2.polylines(canvas, [points], False, color, 2, cv2.LINE_AA)
    return points


def show_zero(canvas, measurement, source_shape, color):
    zero = next(section for section in measurement.sections if section.percent == 0)
    (ax, ay), (bx, by) = zero.upper_xy, zero.lower_xy
    points = path_on_thumbnail(canvas, (ax, bx), (ay, by), source_shape, color)
    for point in points:
        cv2.circle(canvas, tuple(point), 5, INK, -1, cv2.LINE_AA)
        cv2.circle(canvas, tuple(point), 3, color, -1, cv2.LINE_AA)


def masked_heat(image, scores):
    values = np.clip(cv2.resize(scores, THUMBNAIL, interpolation=cv2.INTER_LINEAR), 0.0, 1.0)
    heat = cv2.applyColorMap(np.rint(values * 255).astype(np.uint8), cv2.COLORMAP_TURBO)
    opacity = (0.84 * values)[..., None]
    return np.rint(thumb(image) * (1.0 - opacity) + heat * opacity).astype(np.uint8)


def capsule(image, title, first, second):
    w = image.shape[1]
    head = np.full((43, w, 3), WHITE, np.uint8)
    foot = np.full((62, w, 3), WHITE, np.uint8)
    text(head, title, (10, 27), 0.56)
    text(foot, first, (10, 24), 0.46, SOFT_TEXT)
    text(foot, second, (10, 47), 0.46, SOFT_TEXT)
    return np.vstack((head, image, foot))


def grid_title(canvas, title, subtitle):
    top = np.full((75, canvas.shape[1], 3), INK, np.uint8)
    text(top, title, (16, 30), 0.76, WHITE)
    text(top, subtitle, (16, 55), 0.51, (210, 215, 214))
    return np.vstack((top, canvas))


def render_stages(image, inner, white, case):
    cue = white["cue"]
    gradient = white["gradient"]
    rows = white["rows"]
    trace = white["trace"]
    if cue is None:
        raise RuntimeError("Expected white-cavity cue on the forced white trace")
    limits = white["options"].search_x_fraction
    left, right = (round(gradient.shape[1] * position) for position in limits)
    positive = np.maximum(0.0, trace.polarity * gradient[rows, left:right])
    reward = np.zeros((rows.size, gradient.shape[1]), np.float32)
    reward[:, left:right] = np.minimum(3.0, np.log1p(positive / 1.5)) * (0.24 + 1.16 * cue[rows, left:right])
    reward_panel = masked_heat(image, reward / 4.2)
    path_on_thumbnail(reward_panel, trace.x, np.arange(rows.size), reward.shape, WHITE_CAVITY)

    compare = thumb(image)
    heights = np.arange(image.shape[0])
    for captured, color in ((inner, INNER), (white, WHITE_CAVITY)):
        path_on_thumbnail(compare, captured["native_x"], heights, image.shape, color)
        show_zero(compare, captured["measurement"], image.shape, color)

    panels = [
        capsule(thumb(image), "01  ImageGen edit", "White glints inside a dark bevel", "Raw grayscale intensities"),
        capsule(masked_heat(image, cue), "02  White-side cue", "Bright cavity + adjacent dark line", "Warm colors: stronger support"),
        capsule(reward_panel, "03  Coarse trace", "Signed gradient x cue weighting", "Cyan: selected white-mode path"),
        capsule(compare, "04  Native boundaries",
                "Amber inner: 0% {:.1f} px".format(inner["measurement"].widths_px[0]),
                "Cyan white: 0% {:.1f} px".format(white["measurement"].widths_px[0])),
    ]
    gap = np.full((panels[0].shape[0], 5, 3), PAPER, np.uint8)
    joined = np.hstack((panels[0], gap, panels[1], gap, panels[2], gap, panels[3]))
    return grid_title(joined, case + "  |  How one U edge becomes a width",
                      "Observed production arrays. Heat is algorithmic support, with no corner labels.")


def geometry(captured):
    x = captured["native_x"]
    y = np.arange(x.size, dtype=np.float64)
    m = captured["measurement"]
    slope, intercept, error = detector._rim_line(y, x, captured["options"].rim_fraction)
    norm = math.hypot(1.0, slope)
    sign = 1 if m.direction == "right" else -1
    along = (y + slope * (x - intercept)) / norm
    depth = sign * (x - intercept - slope * y) / norm
    shoulder = max(0.8, m.depth_px * 0.01, 2.5 * error / norm)
    s0 = next(s for s in m.sections if s.percent == 0)
    crossings = tuple((py + slope * (px - intercept)) / norm for px, py in (s0.upper_xy, s0.lower_xy))
    return along, depth, shoulder, crossings


def shoulder_chart(along, depth, threshold, crossing, label, width=780, height=240):
    chart = np.full((height, width, 3), WHITE, np.uint8)
    x0, y0, x1, y1 = 63, 43, width - 21, height - 50
    lo = max(float(along[0]), crossing - 118)
    hi = min(float(along[-1]), crossing + 118)
    valid = (along >= lo) & (along <= hi)
    lo_depth = min(-4.0, math.floor(float(np.min(depth[valid]))))
    hi_depth = max(12.0, threshold * 3, min(45.0, float(np.max(depth[valid]))))

    def plot_x(value):
        return np.rint(x0 + (np.asarray(value) - lo) / (hi - lo) * (x1 - x0)).astype(np.int32)

    def plot_y(value):
        return np.rint(y1 - (np.asarray(value) - lo_depth) / (hi_depth - lo_depth) * (y1 - y0)).astype(np.int32)

    for val in np.linspace(lo, hi, 5):
        p = int(plot_x(val))
        cv2.line(chart, (p, y0), (p, y1), GRID, 1, cv2.LINE_AA)
        tick = "{:.0f}".format(val)
        tick_width = cv2.getTextSize(tick, FONT, 0.45, 1)[0][0]
        tick_left = min(p - tick_width // 2, width - tick_width - 8)
        text(chart, tick, (tick_left, y1 + 20), 0.45, SOFT_TEXT)
    for val in np.linspace(lo_depth, hi_depth, 4):
        p = int(plot_y(val))
        cv2.line(chart, (x0, p), (x1, p), GRID, 1, cv2.LINE_AA)
        text(chart, "{:.1f}".format(val), (9, p + 4), 0.40, SOFT_TEXT)

    c = int(plot_x(crossing))
    zero_y, threshold_y = int(plot_y(0)), int(plot_y(threshold))
    cv2.line(chart, (x0, zero_y), (x1, zero_y), RIM, 1, cv2.LINE_AA)
    cv2.line(chart, (x0, threshold_y), (x1, threshold_y), THRESHOLD, 1, cv2.LINE_AA)
    path = np.column_stack((plot_x(along[valid]), np.clip(plot_y(depth[valid]), y0, y1)))
    cv2.polylines(chart, [path.astype(np.int32)], False, PLOT_CURVE, 2, cv2.LINE_AA)
    cv2.arrowedLine(chart, (c, threshold_y), (c, zero_y), INK, 1, cv2.LINE_AA, 0, 0.3)
    cv2.circle(chart, (c, threshold_y), 4, THRESHOLD, -1, cv2.LINE_AA)
    cv2.circle(chart, (c, zero_y), 4, INK, -1, cv2.LINE_AA)
    text(chart, label + "  |  Depth near the fitted rim (px)", (12, 27), 0.55)
    text(chart, "Along fitted rim (px)", (width // 2 - 72, height - 8), 0.44, SOFT_TEXT)
    return chart


def render_geometry(image, white, case, coordinates):
    along, depth, threshold, (upper, lower) = coordinates
    measurement = white["measurement"]
    overlay = thumb(detector.draw_measurement(image, measurement, max_side=1200, widths_only=True))
    headed = capsule(overlay, "Five reported widths", "0 / 20 / 40 / 60 / 80%", "White-background mode")
    charts = np.vstack((shoulder_chart(along, depth, threshold, upper, "Upper shoulder"),
                        np.full((9, 780, 3), PAPER, np.uint8),
                        shoulder_chart(along, depth, threshold, lower, "Lower shoulder")))
    notes = np.full((charts.shape[0], headed.shape[1], 3), PAPER, np.uint8)
    notes[:headed.shape[0], :] = headed
    gap = np.full((charts.shape[0], 7, 3), PAPER, np.uint8)
    combo = np.hstack((notes, gap, charts))
    return grid_title(combo, case + "  |  Where 0% is taken",
                      "Blue: traced depth. Orange: {:.2f} px threshold. Black dots: projected onto the rim at depth 0.".format(threshold))


def trace_details(inner, white):
    details = {}
    for name, record in (("inner", inner), ("white_background", white)):
        m = record["measurement"]
        _, _, threshold, crossings = geometry(record)
        details[name] = {"trace_route": "white_cavity" if record["cue"] is not None else "standard",
                         "polarity": record["trace"].polarity, "depth_px": m.depth_px,
                         "zero_width_px": m.widths_px[0], "zero_crossing_level_px": threshold,
                         "projected_along_px": list(crossings)}
    difference = np.abs(inner["native_x"] - white["native_x"])
    details["median_trace_x_difference_px"] = float(np.median(difference))
    details["p90_trace_x_difference_px"] = float(np.percentile(difference, 90))
    return details


def save_image(path, image):
    ok, encoded = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 6])
    if not ok:
        raise OSError("Could not render {}".format(path))
    path.write_bytes(encoded.tobytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    image = cv2.imdecode(np.frombuffer(args.image.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        parser.error("Could not decode the supplied image")
    inner = capture_trace(image, "inner")
    white = capture_trace(image, "white_background")
    case = args.image.stem
    key = case.lower()
    args.output.mkdir(parents=True, exist_ok=True)
    save_image(args.output / (key + "-trace-stages.png"), render_stages(image, inner, white, case))
    save_image(args.output / (key + "-zero-projection.png"), render_geometry(image, white, case, geometry(white)))
    data = trace_details(inner, white)
    (args.output / (key + "-trace-values.json")).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
