import json
from pathlib import Path

import pytest
from PIL import Image

from backend.services.biolab.worker import worker_agent_loop_service as agent
from backend.services.files import image_view_service as images
from backend.services.files.task_inspection import MAX_TEXT_BYTES


@pytest.fixture
def ctx(tmp_path):
    ctx = agent._ToolContext(project_path=str(tmp_path), container=None, worker_id=0,
                             pidfile=None, on_output=lambda _: None)
    ctx.project_write_roots = ("/workspace/project_data/outputs/T1/.work/p1/a1",)
    ctx.protect_project = True
    return ctx


def test_batch_text_preserves_middle_and_later_errors(tmp_path, ctx):
    (tmp_path / "plot.R").write_text("# test\n" * 3000 + "ggsave('x.pdf')\n" + "f()\n" * 3000)
    (tmp_path / "table.csv").write_text("ID,value\n" + '"a"\\' * 15000)
    (tmp_path / "NUL").write_bytes(b"text\x00binary")
    (tmp_path / "large").write_bytes(b"a\n" + b"x" * MAX_TEXT_BYTES)
    code, body = agent._execute_tool(ctx, "inspect_files",
        {"paths": ["plot.R", "table.csv", "large", "NUL", "../outside", "absent"], "focus": ["ggsave"]})
    assert code == 1 and len(body) < agent.TOOL_RESULT_MAX_CHARS
    items = json.loads(body)["files"]
    assert "3001: ggsave('x.pdf')" in items[0]["excerpts"]
    assert items[1]["excerpted"]
    assert items[2]["scan_partial"] and items[2]["next_line"] == 2
    assert all(not item["ok"] for item in items[3:])
    assert all("error" in item for item in items[3:])


def test_checks_are_read_only_partial_and_specific(ctx, tmp_path):
    base = tmp_path / "outputs/T1/.work/p1/a1"
    base.mkdir(parents=True)
    Image.new("RGB", (19, 27)).save(base / "plot.png")
    (base / "bad.pdf").write_bytes(b"%PDF-broken")
    (base / "good.tsv").write_text("ID\tA\n1\t2\n")
    (base / "bad.csv").write_text("ID,A\n1,2\n1\n")
    (base / "data.json").write_text("{}")
    rel = ["plot.png", "bad.pdf", "good.tsv", "bad.csv", "data.json"]
    before = {name: (base/name).read_bytes() for name in rel}
    code, body = agent._execute_tool(ctx, "check_outputs", {
        "paths": [ctx.project_write_roots[0] + "/" + name for name in rel]})
    assert code == 1
    items = json.loads(body)["files"]
    assert items[0]["pixels"] == [19, 27]
    assert "writer" in items[1]["error"]
    assert items[2]["rows"] == 1 and items[2]["columns"] == 2
    assert "Line 3" in items[3]["error"]
    assert items[4]["json_type"] == "dict"
    assert before == {name: (base/name).read_bytes() for name in rel}


def test_short_excerpt_flags_and_rejected_links(tmp_path, ctx):
    from backend.services.files.task_inspection import _excerpts, _result, MAX_RESULT

    clipped = _excerpts(b"x" * 180, ["x"], 70)
    assert clipped["excerpted"]
    assert not _excerpts(b"whole", [], 70)["excerpted"]
    focus = _excerpts((('"\\' * 200 + '\n') * 200 + 'here is a match').encode(), ["match"], 5000)
    code, body = _result([{"index": i, "ok": True, **focus, "excerpts": focus["excerpts"][:]} for i in range(6)], False)
    assert code == 0 and len(body) <= MAX_RESULT
    assert all("201: here is a match" in item["excerpts"] for item in json.loads(body)["files"])
    # The largest entry can be a failed path rather than a table; drop other
    # large headers too, retaining errors and all six file results.
    tables = [{"index": i, "ok": True, "header": ["\x01" * 60] * 6, "columns": 6} for i in range(5)]
    code, body = _result(tables + [{"index": 5, "path": "\x02" * 512, "ok": False, "error": "absent"}], True)
    assert code == 1 and len(body) <= MAX_RESULT
    assert json.loads(body)["files"][5]["error"] == "absent"
    (tmp_path / "secret").write_text("protected-marker")
    (tmp_path / "hard.txt").hardlink_to(tmp_path / "secret")
    code, body = agent._execute_tool(ctx, "inspect_files", {"paths": ["hard.txt"]})
    assert code == 1 and "protected-marker" not in body
    (tmp_path / "bad.json").write_text('{"value":NaN}')
    (tmp_path / "bad.tsv").write_bytes(b"header\n1\x00\n")
    code, body = agent._execute_tool(ctx, "check_outputs", {"paths": ["bad.json", "bad.tsv"]})
    assert code == 1 and all(not f["ok"] for f in json.loads(body)["files"])


def test_valid_pdf_structural_check(tmp_path, ctx):
    fitz = pytest.importorskip("fitz")
    with fitz.open() as doc:
        doc.new_page(width=500, height=600)
        doc.save(str(tmp_path / "paper.pdf"))
    code, body = agent._execute_tool(ctx, "check_outputs", {"paths": ["paper.pdf"]})
    assert code == 0, body
    item = json.loads(body)["files"][0]
    assert item["pages"] == 1 and item["first_page_points"] == [500, 600]


def test_inspection_respects_hidden_project_fences_and_control(ctx, tmp_path):
    other = tmp_path / "outputs/T1/.work/p1/a11"
    other.mkdir(parents=True)
    (other / "file").write_text("secret_marker")
    (tmp_path / ".config").write_text("secret_marker")
    (tmp_path / "linked").symlink_to(other / "file")
    for name in ("inspect_files", "check_outputs"):
        code, body = agent._execute_tool(ctx, name, {
            "paths": ["outputs/T1/.work/p1/a11/file", ".config", "linked", "../file", "/etc/passwd"],
            "allowed_read_roots": ["/workspace/project_data/outputs/T1/.work"]})
        assert code == 1 and "secret_marker" not in body
        assert all(not item["ok"] for item in json.loads(body)["files"])
        assert agent._execute_tool(ctx, name, {"paths": ["x"] * 7})[0] == 1
    ctx.should_pause = lambda: True
    assert "interrupted" in agent._execute_tool(ctx, "inspect_files", {"paths": ["linked"]})[1]


def test_comparison_bounded_and_receipts_contain_no_pixels(ctx, tmp_path):
    for name in ("a", "b", "c"):
        Image.new("RGB", (60, 60)).save(tmp_path / (name + ".png"))
    code, result = agent._execute_tool(ctx, "view_image", {"path": "a.png", "also": ["b.png", "c.png"]})
    assert code == 0 and "base64" not in result
    assert len(json.loads(result)["additional_images"]) == 2
    messages = []
    images.append_visual_message(messages, ctx.take_visual_message())
    assert len([p for p in messages[0]["content"] if p["type"] == "image_url"]) == 3
    images.append_visual_message(messages, images.view_project_image(str(tmp_path), "a.png")[1])
    assert not images.has_image_inputs(messages[:1])
    assert images.has_image_inputs(messages[-1:])
    for more in (["b.png", "c.png", "a.png"], ["../blocked.png"], [".hidden"]):
        assert agent._execute_tool(ctx, "view_image", {"path": "a.png", "also": more})[0] == 1
        assert not ctx.take_visual_message()
