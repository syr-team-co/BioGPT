from __future__ import annotations

from backend.services.biolab.worker import worker_execution_kernel_service as kernel_service


def test_worker_kernel_capabilities_detects_ir_kernel(monkeypatch):
    calls: list[str] = []

    def fake_exec(container, command):
        calls.append(command)
        if "ipykernel" in command and "jupyter_client" in command:
            return 0, "missing="
        if "requireNamespace('IRkernel'" in command:
            return 0, "IRkernel/jsonlite ok"
        if "command -v Rscript" in command:
            return 0, "Rscript (R) version 4.4.0"
        if "KernelSpecManager" in command:
            return 0, "kernels=ir,python3"
        return 0, ""

    monkeypatch.setattr(kernel_service.ContainerManager, "exec_command", staticmethod(fake_exec))

    caps = kernel_service.get_worker_kernel_capabilities(object())

    assert caps["python"]["available"] is True
    assert caps["python"]["backend"] == "jupyter_ipykernel_bridge"
    assert caps["r"]["available"] is True
    assert caps["r"]["kernel_name"] == "ir"
    assert caps["r"]["backend"] == "jupyter_irkernel_bridge"
    assert caps["fallback"]["rscript_snapshot"] is True


def test_worker_kernel_capabilities_reports_r_fallback_when_irkernel_missing(monkeypatch):
    def fake_exec(container, command):
        if "ipykernel" in command and "jupyter_client" in command:
            return 0, "missing="
        if "requireNamespace('IRkernel'" in command:
            return 1, "there is no package called IRkernel"
        if "command -v Rscript" in command:
            return 0, "Rscript (R) version 4.4.0"
        return 0, ""

    monkeypatch.setattr(kernel_service.ContainerManager, "exec_command", staticmethod(fake_exec))

    caps = kernel_service.get_worker_kernel_capabilities(object())

    assert caps["r"]["available"] is False
    assert caps["fallback"]["rscript_snapshot"] is True
    assert "IRkernel" in caps["r"]["details"]
