"""No-model source visibility regressions shared by target and option binding."""
import pytest

from backend.services.runtime.analysis_source_lines import instruction_lines
from backend.services.runtime.analysis_request_binding import frozen_options
from backend.services.runtime.analysis_target_binding import compile_target_policy


@pytest.mark.parametrize("marker", ["Example:","### Example:","- Example:","* Example:","+ Example:",
    "1. Example:","2) Example:","## - Example:","### Example","- Quoted:","### 示例：",
    "Do not answer this example:","Don't answer this example:","Do not solve the following example:",
    "不要回答这个示例：","- Do not answer this example:"])
def test_explicit_marked_example_never_becomes_authority(marker):
    source=marker+"\nHow many genes are significant?\nA: 0.1\nB: 0.2\nChoose the closest numeric option.\n\nResize the figure."
    assert compile_target_policy(source)["targets"]==[]
    assert compile_target_policy(source)["issues"]==[]
    assert frozen_options(source) is None


def test_actual_target_is_not_blocked_by_example_choices():
    source="How many genes are significant?\n### Example:\nA: .1\nB: .2"
    policy=compile_target_policy(source)
    assert len(policy["targets"])==1
    assert policy["issues"]==[]
    assert frozen_options(source) is None


def test_blank_line_resets_block_and_unicode_offsets_remain_exact():
    source="### 示例：\r\nHow many genes?\r\n\r\n  请统计基因的数量。\r\nA: 1\r\nB: 2"
    policy=compile_target_policy(source)
    anchor=policy["targets"][0]["source_anchor"]
    assert len(policy["targets"])==1
    assert source[anchor["start"]:anchor["end"]]=="请统计基因的数量。"
    assert frozen_options(source)["choices"][1]["value"]==2
    for row in instruction_lines(source):
        assert source[row["offset"]:row["offset"]+len(row["text"])]==row["text"]


def test_ignored_lines_do_not_join_separate_answer_blocks():
    assert frozen_options("A: 1\n```\ncomment\n```\nB: 2") is None


def test_mismatched_or_short_fence_does_not_expose_example_body():
    for ending in ("~~~","``"):
        source="```text\n"+ending+"\nHow many genes?\nA: .1\nB: .2"
        assert compile_target_policy(source)["targets"]==[]
        assert frozen_options(source) is None


def test_closed_fence_allows_subsequent_real_request():
    source="````text\n```\nHow many genes?\n````\nHow many patients?\nA: 1\nB: 2"
    policy=compile_target_policy(source)
    assert len(policy["targets"])==1 and policy["targets"][0]["unit"]=="patients"
    assert frozen_options(source) is not None


@pytest.mark.parametrize("line", ["> How many genes?",'"How many genes?"',"Do not count genes.",
    "Don't report the p-value.","不要统计基因的数量。"])
def test_clear_quotes_and_negative_direct_requests_remain_unbound(line):
    assert compile_target_policy(line)["targets"]==[]


def test_ordinary_example_word_inside_real_request_not_globally_removed():
    source="How many genes are in this example dataset?\nA: 1\nB: 2"
    assert len(compile_target_policy(source)["targets"])==1
    assert frozen_options(source) is not None


def test_fenced_marker_does_not_leak_example_state_into_real_request():
    for fence in ("```", "~~~"):
        source=fence+"\nExample:\nHow many genes?\n"+fence+"\nHow many patients?\nA: 1\nB: 2"
        policy=compile_target_policy(source)
        assert len(policy["targets"])==1 and policy["targets"][0]["unit"]=="patients"
        assert frozen_options(source) is not None
