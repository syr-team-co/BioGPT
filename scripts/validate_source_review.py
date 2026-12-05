"""Operator-invoked, isolated review smoke. No existing Run is rejudged or published.

Uses cloned fixture bytes. A second clone changes the answer, testing rejection
as well as success. Optional citation fault injection tests bounded repair, not
model quality. Production must be idle. No credentials are copied or changed.
"""
import argparse
from contextlib import ExitStack, contextmanager
import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(case, *, direct=False, fixture_round="round", provider_kind="codex", inject_citation_error=False,
         inject_proxy_failure=False):
    if not re.fullmatch(r"H0[1-6]_P[XC]", case):
        raise ValueError("Use an existing isolated H01..H06 PC/PX fixture")
    from backend.services.files.mapcore_filesystem import ProjectFilesystem
    from backend.services.runtime.source_first_verification import verify_source_first
    from backend.services.runtime.source_first_gate import source_publication_check, require_saved_source_check
    from backend.services.runtime.mapcore_acceptance import request_acceptance_turn
    from backend.services.shared.model_library_service import list_models
    from backend.services.shared.user_settings_service import get_model_provider_setting
    from backend.services.shared.openai_client_service import create_openai_client_from_provider
    from backend.services.shared.native_process_pool import PROCESS_POOL
    from unittest.mock import patch
    study = ROOT/"performance_TEST/codex_round_20261125"
    run_dir = "runs" if fixture_round == "round" else "runs_"+fixture_round
    proof = json.loads((study/run_dir/(case+"_proof.json")).read_bytes())
    c = proof["contract"]
    source = study/"campaigns"/fixture_round/"stage/files"/run_dir/case
    if source.is_symlink() or any(p.is_symlink() for p in source.rglob("*")):
        raise ValueError("Linked fixture is not eligible")
    binary = ROOT/"instance/codex-cli/versions/0.172.0/codex"
    if provider_kind == "codex" and (not binary.is_file() or binary.is_symlink()):
        raise ValueError("Stage and verify the pinned CLI before the real review")
    kind = "openai_codex_oauth" if provider_kind == "codex" else "claude_code"
    model = next(m for m in reversed(list_models()["models"]) if m["provider_type"] == kind and m.get("enabled"))
    provider = get_model_provider_setting(model["provider_id"])
    if provider_kind == "codex":
        provider = {**provider,"command":str(binary)}
    route = {"client":create_openai_client_from_provider(provider),"model":model["model"],"provider_type":kind}
    parent = ROOT/"performance_TEST/source_review_fix_20261125"
    parent.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=case+"-", dir=parent))
    records=[]
    for negative in (False, True):
        project = work/("negative" if negative else "positive")
        project.mkdir()
        shutil.copytree(source/"inputs", project/"inputs")
        out = project/c["output_dir"]
        if not out.resolve().is_relative_to(project.resolve()):
            raise ValueError("Invalid fixture output root")
        source_out = source/c["output_dir"]
        if not source_out.is_dir():
            source_out = source/c["result_output_dir"]
        shutil.copytree(source_out, out)
        if negative:
            answer_path = out/"deliverables/final_answer.json"
            # These study outputs are declared by the fixed public protocol.
            if not answer_path.exists():answer_path = out/"final_answer.json"
            obj=json.loads(answer_path.read_text());old=Decimal(str(obj["answer"]))
            wrong=float((old/2 if old else Decimal("0.5")).quantize(Decimal(".000001")))
            obj["answer"]=wrong;answer_path.write_text(json.dumps(obj))
            for table in out.rglob("numeric_results.csv"):
                rows=list(csv.reader(io.StringIO(table.read_text())))
                for row in rows[1:]:
                    for i,value in enumerate(row):
                        try:match=Decimal(value).quantize(Decimal(".000001"))==old.quantize(Decimal(".000001"))
                        except Exception:match=False
                        if match:row[i]=str(wrong)
                buf=io.StringIO();csv.writer(buf).writerows(rows);table.write_text(buf.getvalue())
            for report in out.rglob("report.md"):
                report.write_text(report.read_text().replace(str(old),str(wrong)))
        fs=ProjectFilesystem(project)
        files=type("Files", (), {"_filesystem":lambda self:fs})()
        entries=[r for r in fs.manifest(c["output_dir"],internal=True) if not r["directory"] and r["bytes"]]
        completion={"action_id":c["action_id"],"execution_run_id":c["execution_run_id"],"verified":True,
            "verified_outputs":[{"path":c["output_dir"]+"/"+r["name"],
                                 "bytes":r["bytes"],"sha256":r["sha256"]} for r in entries]}
        receipt=verify_source_first(files,c,completion)
        original={**completion,"status":"completed","source_first_receipt":receipt,
                  "summary":"Assess the submitted final value against the original question and input evidence."}
        bound = SimpleNamespace(project_path=str(project), tasks=lambda:SimpleNamespace(
            read_control=lambda aid:{"execution_run_id":c["execution_run_id"],"status":"reviewing"}))
        elapsed=time.monotonic();calls=[]
        fault = {"remaining":1 if inject_proxy_failure and not negative else 0,"injected":0}

        @contextmanager
        def transient_failure(original, *args, **kwargs):
            import requests
            with original(*args,**kwargs) as session:
                post = session.post
                def flaky(*a,**kw):
                    if fault["remaining"]:
                        fault["remaining"] -= 1;fault["injected"] += 1
                        raise requests.exceptions.ProxyError("Synthetic isolated proxy interruption; no upstream request sent")
                    return post(*a,**kw)
                session.post = flaky
                try:
                    yield session
                finally:
                    session.post = post

        def review(prompt):
            calls.append(1)
            # Select this local test route without changing any saved setting.
            # The actual production acceptance function builds its prompt,
            # native session, retries, deadlines and cancellation boundary.
            with ExitStack() as patches:
                patches.enter_context(patch("backend.services.shared.openai_client_service.resolve_openai_route",return_value=route))
                if inject_proxy_failure:
                    if provider_kind != "codex":
                        raise ValueError("Proxy fault injection targets the Codex HTTP bridge only")
                    from backend.services.shared import model_http_pool
                    original_session = model_http_pool.cancellable_requests_session
                    patches.enter_context(patch.object(model_http_pool,"cancellable_requests_session",
                        lambda *a,**kw:transient_failure(original_session,*a,**kw)))
                text = request_acceptance_turn(bound,c["action_id"],c["execution_run_id"],{"contract":c},prompt)
            if inject_citation_error and not negative and len(calls)==1:
                from backend.services.runtime.source_first_gate import _read_verdict
                value = _read_verdict(text)
                if value.get("verdict") == "pass":
                    (project/"pre_injection_review.txt").write_text(text)
                    value.pop("evidence_id",None)
                    value.update(evidence_path="fault-injected-missing-path",evidence_quote="fault-injected missing quotation")
                    text = json.dumps(value)
            return text
        def audit(snapshot):
            (project/"source_review_audit.json").write_text(json.dumps(snapshot,ensure_ascii=False,indent=2))
        try:
            check=source_publication_check(files,c,completion,original,review,record_review=audit)
            if check["status"]=="passed":require_saved_source_check(c,{**check,
                "source_first_receipt":receipt,"verified_outputs":completion["verified_outputs"]})
            record={"case":case,"negative_control":negative,"status":check["status"],"detail":check["detail"],
                "review_calls":len(calls),"seconds":round(time.monotonic()-elapsed,3),"provider":provider_kind,
                "model":model["model"],"citation_fault_injected":inject_citation_error and not negative,
                "synthetic_proxy_failures":fault["injected"],
                "network_path":"direct-test-process-only" if direct else "saved-settings",
                "source_fixture_modified":False,"published":False,"check":check}
            (project/"smoke_result.json").write_text(json.dumps(record,ensure_ascii=False,indent=2))
            records.append(record)
            print(json.dumps({k:record[k] for k in ("negative_control","status","detail","seconds","review_calls")},ensure_ascii=False),flush=True)
        except Exception as exc:
            # Retain the failed check without serializing credentials from a
            # third-party exception. Infrastructure failure is not a verdict.
            record={"case":case,"negative_control":negative,"status":"infrastructure_error",
                "error_type":type(exc).__name__,"seconds":round(time.monotonic()-elapsed,3),
                "review_calls":len(calls),"published":False}
            (project/"smoke_result.json").write_text(json.dumps(record,indent=2))
            records.append(record)
            print(json.dumps(record),flush=True)
            break
        finally:
            # This Python process owns only the smoke's native processes.
            PROCESS_POOL.discard_matching(lambda k:k[0] in {"codex","claude_code"})
    passed=len(records)==2 and records[0]["status"]=="passed" and records[1]["status"]=="failed"
    (work/"summary.json").write_text(json.dumps({"passed":passed,"case":case,
        "outcomes":[r["status"] for r in records],"component_test_only":True,
        "old_results_modified":False},indent=2))
    print("Smoke records:",work,flush=True)
    if not passed:raise RuntimeError("Positive/negative review smoke did not meet expectations")


if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--case",default="H03_PX")
    ap.add_argument("--fixture-round",choices=["round","retest1126"],default="round")
    ap.add_argument("--provider",choices=["codex","claude"],default="codex")
    ap.add_argument("--inject-citation-error",action="store_true")
    ap.add_argument("--inject-proxy-failure",action="store_true")
    ap.add_argument("--direct",action="store_true",
        help="Bypass saved proxies in this smoke process only; never change production settings")
    a=ap.parse_args()
    # This is run in the application container so the read-only guard sees the
    # same database and runner registry, without needing Docker inside Docker.
    from scripts.deployment_bootstrap import assert_idle
    assert_idle()
    from unittest.mock import patch
    with ExitStack() as stack:
        if a.direct:
            for target in ("backend.services.shared.model_http_pool.get_effective_proxy",
                           "backend.services.shared.network_proxy_service.get_effective_proxy"):
                stack.enter_context(patch(target,return_value=""))
        main(a.case,direct=a.direct,fixture_round=a.fixture_round,provider_kind=a.provider,
             inject_citation_error=a.inject_citation_error,inject_proxy_failure=a.inject_proxy_failure)
