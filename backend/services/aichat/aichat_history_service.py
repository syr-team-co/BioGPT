from __future__ import annotations


def format_history_for_prompt(messages):
    """
    将消息列表转换为 AI 可读的文本块。
    包含：用户指令、AI回复、代码、执行结果、以及分析总结。
    """
    history_str = ""
    for msg in messages:
        role = "User" if msg["type"] == "user" else "AI"
        content = msg["content"] or ""

        if msg.get("code"):
            content += f"\n[Code Executed]:\n{msg['code']}"

        if msg.get("codeRes"):
            raw_res = str(msg["codeRes"])
            log_marker = "=== Analysis Process Log ==="
            res_marker = "=== Execution Result ==="
            sum_marker = "=== Result Summary ==="

            exec_result = ""
            summary = ""

            if sum_marker in raw_res:
                parts = raw_res.split(sum_marker)
                summary = parts[1].strip()
                raw_res = parts[0]

            if res_marker in raw_res:
                parts = raw_res.split(res_marker)
                exec_result = parts[1].strip()
            elif log_marker not in raw_res:
                exec_result = raw_res.strip()

            if len(exec_result) > 50000:
                exec_result = exec_result[:50000] + "...(truncated)"

            if exec_result:
                content += f"\n[Execution Result]:\n{exec_result}"
            if summary:
                content += f"\n[Analysis Summary]:\n{summary}"

        history_str += f"[{role}]: {content}\n\n"

    return history_str
