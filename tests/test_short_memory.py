from backend.repositories.chat_repository import chat_repository


def run_test():
    print("--- 🧪 开始测试短期记忆 (完整字段检查) ---")

    # 1. 获取对话 ID
    conversations = chat_repository.get_all_conversations()
    chat_list = conversations.get('chatList', [])
    if not chat_list:
        print("❌ 错误：数据库没有对话，请先运行原来的测试脚本创建数据。")
        return

    chat_id = chat_list[0]['id']
    print(f"✅ 使用对话 ID: {chat_id}")

    # 2. 获取最近 5 条
    LIMIT = 5
    result = chat_repository.get_recent_messages(chat_id, limit=LIMIT)
    messages = result.get('messages', [])

    if not messages:
        print("❌ 未获取到消息。")
        return

    # 3. 打印最后一条的【所有字段】
    last_msg = messages[-1]

    print(f"\n🔍 [深度核对] 最近一条消息的所有组件 (Type: {last_msg['type']}):")
    print("=" * 60)

    # A. 文本部分
    print("📄 [Text Content]:")
    print(last_msg['content'])
    print("-" * 60)

    # B. 代码部分 (如果脚本没显示这个，说明数据库里 code 字段是空的)
    if last_msg.get('code'):
        lang = last_msg.get('language') or 'unknown'
        print(f"💻 [Code Block] (Language: {lang}):")
        print(last_msg['code'])
        print("-" * 60)
    else:
        print("💻 [Code Block]: (无代码)")
        print("-" * 60)

    # C. 执行结果部分
    if last_msg.get('codeRes'):
        print("📊 [Execution Result]:")
        print(last_msg['codeRes'])
    else:
        print("📊 [Execution Result]: (无执行结果)")

    print("=" * 60)
    print("✅ 测试结束。如果这里能看到 Code，说明短期记忆模块工作正常。")

if __name__ == "__main__":
    run_test()
