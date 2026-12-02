"""Advisory settings only: never rewrite a user's saved provider/model."""
RECOMMENDATIONS = [
    {'provider': 'Codex CLI', 'model': 'gpt-6.1-sol', 'parameters': 'high 推理；JSON Schema；90 秒，复杂资料可等更久'},
    {'provider': 'Claude Code CLI', 'model': 'sonnet（客户端可用的 Sonnet）', 'parameters': 'JSON Schema；禁用工具；90 秒；作者未完成实测，使用前先点“测试连接”'},
    {'provider': 'Antigravity CLI', 'model': 'Gemini 4 Hydrogen（填写 agy models 显示的标识）', 'parameters': 'medium 推理；JSON Schema；隔离检查通过后使用；90 秒'},
    {'provider': 'WorkBuddy / CodeBuddy CLI', 'model': 'sonnet（客户端支持时）', 'parameters': 'JSON；禁用工具；90 秒；先测试连接'},
    {'provider': 'DeepSeek API', 'model': 'deepseek-flash（手动填写；旧设置保持）', 'parameters': '服务默认 temperature（旧 deepseek-chat 为 0）；JSON 模式；90 秒'},
    {'provider': 'Kimi API', 'model': 'kimi-k3.1-pro（手动填写；旧设置保持）', 'parameters': '不指定 temperature（K3 固定为 1）；JSON 模式；90 秒；先确认账号支持'},
    {'provider': 'Ollama', 'model': 'qwen3:8b（需自行安装，内存允许时选更大模型）', 'parameters': 'temperature=0；JSON 模式；90 秒；先测试连接'},
    {'provider': 'LM Studio', 'model': 'Qwen3-8B 对应的已加载模型 ID', 'parameters': 'temperature=0；JSON 模式；90 秒；以服务显示的 ID 为准'},
    {'provider': '自定义 OpenAI 兼容 API', 'model': '服务商支持 JSON 的指令模型 ID', 'parameters': '不强制 temperature（按服务商要求）；JSON 模式；90 秒；先测试连接'},
]
