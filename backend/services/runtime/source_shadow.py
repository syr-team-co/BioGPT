"""Non-authoritative input-side recalculation for isolated experiments only.

An operator independently specifies a small calculation, keyed by the exact
original text and input digest. No model-authored operation, code, SQL, path
discovery, network access or acceptance override. Unknown semantics abstain.
"""
from decimal import Decimal, ROUND_HALF_EVEN, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from statistics import median

from .analysis_target_binding import parse_target_table
from .deterministic_delivery import _verified_bytes

LIMIT = 256 * 1024
FIELDS = {"latest_count": {"id", "revision", "field", "equals"},
          "pooled_fraction": {"numerator", "denominator"},
          "paired_median_change": {"id", "visit", "baseline", "followup", "value"}}


def number(value):
    if not isinstance(value, (str, Decimal, int)) or isinstance(value, bool):
        raise ValueError
    s = str(value)
    if len(s) > 48 or not re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,2})?", s):
        raise ValueError
    n = Decimal(s)
    if not n.is_finite() or abs(n.adjusted()) > 20 or n.as_tuple().exponent < -20:
        raise ValueError
    return n


def calculate(spec, raw):
    op, args = spec["operator"], spec["columns"]
    if op not in FIELDS or set(args) != FIELDS[op] or not all(
            isinstance(x, str) and 0 < len(x) <= 200 for x in args.values()):
        raise ValueError
    hdr, rows = parse_target_table(raw)
    literal = {"equals", "baseline", "followup"}
    columns = [v for k, v in args.items() if k not in literal]
    if not set(columns) <= set(hdr) or len(set(columns)) != len(columns):
        raise ValueError
    with localcontext() as dec:
        dec.prec = 80
        if op == "pooled_fraction":
            top = bottom = Decimal(0)
            for row in rows:
                n, d = (number(row[args[k]]) for k in ("numerator", "denominator"))
                if not 0 <= n <= d:
                    raise ValueError
                top += n
                bottom += d
            return top / bottom
        if op == "latest_count":
            latest = {}
            seen = set()
            for row in rows:
                key, rev, label = row[args["id"]], number(row[args["revision"]]), row[args["field"]]
                if not key.strip() or not label.strip() or (key, rev) in seen:
                    raise ValueError
                seen.add((key, rev))
                if key not in latest or rev > latest[key][0]:
                    latest[key] = (rev, label)
            return Decimal(sum(label == args["equals"] for _, label in latest.values()))
        base, follow = args["baseline"], args["followup"]
        if base == follow:
            raise ValueError
        pairs = {}
        for row in rows:
            key, visit = row[args["id"]], row[args["visit"]]
            if not key.strip() or visit not in (base, follow) or visit in pairs.setdefault(key, {}):
                raise ValueError
            pairs[key][visit] = number(row[args["value"]])
        if not pairs or any(set(v) != {base, follow} for v in pairs.values()):
            raise ValueError
        return median([v[follow] - v[base] for v in pairs.values()])


def _registry():
    path = os.environ.get("BIOGPT_SOURCE_SHADOW_REGISTRY")
    if not path:
        return {}
    if not Path(path).is_absolute():
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError
        buf = f.read(LIMIT + 1)
    if len(buf) > LIMIT:
        raise ValueError
    data = json.loads(buf)
    if data["schema"] != "source-shadow-registry-v1" or not isinstance(data["sources"], dict):
        raise ValueError
    return data["sources"]


def observe(files, contract, before, input_snapshot):
    """Absent, unsupported, tampered, oversized or ambiguous data cannot be a pass."""
    op = "none"
    try:
        source = hashlib.sha256(contract["source_request"].encode("utf-8")).hexdigest()
        spec = _registry().get(source)
        if not spec:
            return ("abstain", op, "no_independent_spec")
        from .source_first_context import source_first_authority
        if any(source_first_authority(contract).values()):
            return ("abstain", op, "additional_human_scope")
        if set(spec) != {"input", "operator", "columns", "places"} or spec["operator"] not in FIELDS:
            raise ValueError
        op = spec["operator"]
        stamp = spec["input"]
        path = stamp["path"]
        if (path not in input_snapshot or not path.endswith(".csv") or type(stamp["bytes"]) is not int
                or set(stamp) != {"path", "bytes", "sha256"}):
            return ("abstain", op, "not_frozen_raw_input")
        files._filesystem().ordinary_path(path)
        raw = _verified_bytes(files, path, stamp, max_bytes=LIMIT)
        cfg = contract["delivery_checks"]
        if ("answer" not in cfg["json_schema"]["required"]
                or cfg["json_schema"]["properties"]["answer"]["type"] not in ("integer", "number")
                or before.get("verified") is not True or before.get("execution_run_id") != contract["execution_run_id"]
                or before.get("action_id") != contract["action_id"]):
            raise ValueError
        dest = contract["output_dir"] + "/" + cfg["path"]
        stamps = [s for s in before["verified_outputs"] if s["path"] == dest]
        if len(stamps) != 1:
            raise ValueError
        answer = json.loads(_verified_bytes(files, dest, stamps[0]), parse_float=Decimal)["answer"]
        if isinstance(answer, str):
            raise ValueError
        val = calculate(spec, raw)
        places = spec["places"]
        if places is not None:
            if type(places) is not int or not 0 <= places <= 12:
                raise ValueError
            with localcontext() as dc:
                dc.prec = 80
                val = val.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
        return ("would_match" if number(answer) == val else "would_differ", op, "independent_recalculation")
    except Exception:
        return ("abstain", op, "unsupported_or_unverified")


def trace_after_verdict(files, contract, before, transport, verdict):
    from backend.services.shared.performance_trace import record_event
    status, op, reason = observe(files, contract, before, transport.get("raw_input_stat") or {})
    record_event("source_fast.shadow", phase=op, reason=reason, status=status, review_status=verdict)
