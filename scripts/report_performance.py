"""Summarize content-free phase timings; never invoke models or read projects.

Use actual entry completion times, not benchmark polling observations. Phase
spans can nest: their medians must NOT be added into an end-to-end median.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics


def summarize(directory, entry=None):
    stages, counts, tokens, entries = defaultdict(list), defaultdict(int), defaultdict(int), set()
    starts = {}
    for path in sorted(Path(directory).glob("*.jsonl")):
        # Read only platform-owned bounded telemetry, not arbitrary JSONL logs.
        if (path.is_symlink() or not path.is_file() or len(path.stem) != 32
                or any(c not in "0123456789abcdef" for c in path.stem)):
            continue
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if (not isinstance(event, dict) or event.get("trace_id") != path.stem
                        or event.get("schema") != "biogpt.performance.v1"
                        or entry and event.get("entry") != entry):
                    continue
                kind, name = event.get("entry", "unknown"), event.get("event", "")
                entries.add(event["trace_id"])
                if name == "model.request.started":
                    starts[(event["trace_id"], event.get("span_id"))] = event["offset_ms"]
                if name == "model.first_response":
                    beginning = starts.get((event["trace_id"], event.get("parent_id")))
                    latency = event["offset_ms"] - beginning if beginning is not None else event.get("first_response_ms")
                    if latency is not None:
                        stages[(kind, "model.first_response")].append(max(0, latency))
                if event.get("suppressed_attempts"):
                    counts["suppressed_recovery_attempts"] += event["suppressed_attempts"]
                if name == "entry.finished" and event.get("actual_work") is False:
                    counts["prework_recovery_errors"] += int(event.get("status") != "ok")
                    continue
                if name.endswith(".finished"):
                    stages[(kind, name.removesuffix(".finished"))].append(event["elapsed_ms"])
                    if event.get("status") != "ok":
                        counts["error_spans"] += 1
                if "process_reused" in event:
                    counts["native_turns"] += 1
                    counts["native_reused_turns"] += int(event["process_reused"])
                if name == "http.client":
                    counts["http_requests"] += 1
                    counts["http_reused_requests"] += int(event.get("reused", False))
                if name == "model.usage":
                    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                        tokens[key] += event.get(key, 0)
    def stats(values):
        ordered = sorted(values)
        index = max(0, __import__("math").ceil(len(ordered) * .9) - 1)
        return {"count": len(values), "median_ms": round(statistics.median(values), 3),
                "p90_ms": round(ordered[index], 3)}
    return {"trace_count": len(entries), "counts": dict(counts), "tokens": dict(tokens),
            "phases": [{"entry": kind, "phase": phase, **stats(values)}
                       for (kind, phase), values in sorted(stages.items())],
            "note": "Nested phase durations and separate phase medians are not additive. No speedup is inferred without paired, equal-deliverable benchmarks."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", default=str(Path(__file__).resolve().parents[1] / "instance/performance"))
    parser.add_argument("--entry", choices=("task_agent", "specialist_chat"))
    args = parser.parse_args()
    print(json.dumps(summarize(args.directory, args.entry), ensure_ascii=False, indent=2))
