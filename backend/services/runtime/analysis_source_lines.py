"""Conservative shared source-line visibility for frozen v3 projections.

This is not general natural-language entailment. It only excludes explicit
quotes, fenced text, named example blocks, and the narrow instruction not to
answer an example. Original Unicode offsets and line text are never rewritten.
An example block ends at a blank line; ambiguity is left unbound rather than
promoting a quoted request or its answer choices to user authority.
"""
from __future__ import annotations

import re

_PREFIX = re.compile(r"^(?:(?:\#{1,6}|[-*+]|\d+[.)])\s+)+")
_EXAMPLE = re.compile(r"(?i)^(?:examples?|e\.g\.|quoted|quotation|示例|例如|引用)(?:\s*[:：]|\s*$)")
_NOT_AN_INSTRUCTION = re.compile(
    r"(?i)^(?:(?:do not|don't)\s+(?:answer|solve|execute)\s+(?:this|the following)\s+example"
    r"|不要(?:回答|解答|执行)(?:这个|以下)示例)(?:\s*[:：]|\s*$)")
_FENCE = re.compile(r"^(?P<mark>`{3,}|~{3,})(?P<tail>.*)$")


def instruction_lines(source):
    """Yield {offset, text, visible, reason} for every original source line.

    Consumers must preserve invisible lines as separators when recognizing a
    contiguous options block. ``offset`` counts Python Unicode characters.
    """
    if not isinstance(source, str):
        raise ValueError("Original request must be text")
    fence, example = None, False
    for match in re.finditer(r"[^\n]*(?:\n|$)", source):
        text = match.group().rstrip("\r\n")
        stripped = text.strip()
        token = _FENCE.fullmatch(stripped)
        reason = None
        if token:
            mark = token["mark"]
            if fence is None:
                fence = (mark[0], len(mark))
            elif mark[0] == fence[0] and len(mark) >= fence[1] and not token["tail"].strip():
                fence = None
            reason = "fence"
        else:
            if fence is None:
                if not stripped:
                    example = False
                    reason = "blank"
                marker = _PREFIX.sub("", stripped, count=1)
                if _EXAMPLE.match(marker) or _NOT_AN_INSTRUCTION.match(marker):
                    example = True
            if fence is not None:
                reason = "fenced_text"
            elif example:
                reason = "explicit_example_block"
            elif stripped.startswith((">", '"', "'", "“", "‘")):
                reason = "quoted_line"
        yield {"offset": match.start(), "text": text, "visible": reason is None, "reason": reason}
