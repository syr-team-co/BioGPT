"""Offline microbenchmark for a Specialist image; no project, model or network required.

Run with the same interpreter as the Run: python3 -B benchmark_figure_checks.py
Durations include the real environment's startup hooks. No user script is evaluated.
Use --samples 1 for slow images. Results are diagnostics, not task speed estimates.
"""
import sys
import time


def probe():
    # Separate time before Python can first respond, imports and synthetic checks.
    start = time.perf_counter()
    print("started", start, flush=True)
    import csv
    import io
    import fitz
    pdf_import = time.perf_counter()
    from PIL import Image
    image_import = time.perf_counter()

    with fitz.open() as src:
        src.new_page(width=420, height=350)
        pdf = src.tobytes()
    png = io.BytesIO()
    Image.new("RGB", (840, 700), color="#f2f5ff").save(png, "PNG")
    generated = time.perf_counter()
    with fitz.open(stream=pdf, filetype="pdf") as doc:
        if doc.page_count != 1 or doc.is_repaired:
            raise ValueError("Invalid synthetic PDF")
    with Image.open(io.BytesIO(png.getvalue())) as img:
        img.verify()
    if len(list(csv.reader(["x,y", "1,2"]))) != 2:
        raise ValueError("Invalid synthetic CSV")
    done = time.perf_counter()
    print("timings", pdf_import - start, image_import - pdf_import, generated - image_import, done - generated)


def main():
    import argparse
    import json
    import statistics
    import subprocess

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--timeout", type=int, default=90, help="per-sample timeout, in seconds")
    args = parser.parse_args()
    measurements = []
    for _ in range(args.samples):
        t0 = time.perf_counter()
        try:
            result = subprocess.run([sys.executable, "-B", __file__, "--probe"], stdout=subprocess.PIPE,
                                    text=True, timeout=args.timeout, check=True)
        except subprocess.TimeoutExpired:
            raise SystemExit("Synthetic check timed out. No durations inferred; retry with --timeout or inspect imports.")
        except subprocess.CalledProcessError:
            raise SystemExit("Use an interpreter with PyMuPDF and Pillow available.")
        lines = result.stdout.splitlines()
        started = next(float(line.split()[1]) for line in lines if line.startswith("started "))
        values = next(line.split()[1:] for line in lines if line.startswith("timings "))
        measurements.append([started - t0, *map(float, values), time.perf_counter() - t0])
    labels = ["start", "pdf_import", "image_import", "generate", "check", "total"]
    print(json.dumps({"samples": args.samples, "median_ms": {
        key: round(statistics.median(column) * 1000, 2) for key, column in zip(labels, zip(*measurements))
    }}))


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        probe()
    else:
        main()
