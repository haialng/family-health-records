# AI 整理方式

默认在首次向导中建议已检测到的首个可用命令行客户端，但勾选同意前不会启用。关闭 AI 时仍可上传、使用本机 OCR、人工核对及归档。

| 方式 | 过滤后文字的去向 | 本期验证范围 |
| --- | --- | --- |
| 关闭 | 不调用 AI | 单元测试 |
| Codex CLI | 本机客户端连接其已登录的 OpenAI 服务 | 假客户端参数、成功、超时、乱码、注入测试；临时数据实例中已实际点击测试，真实 CLI 返回虚构医院结构并显示连接成功 |
| Antigravity CLI | 本机客户端连接其已登录的 Google 服务 | 本机帮助与官方参数已核对，假客户端测试；本机存在全局扩展配置时安全阻止，不声称真实模型成功 |
| WorkBuddy / CodeBuddy CLI | 官方 `codebuddy` 客户端连接腾讯服务 | 按官方文档实现并用假客户端验证；本机未安装，真实调用未实测 |
| DeepSeek API | 用户填写的 HTTPS 服务，预置 DeepSeek 官方入口 | 本地假 API 服务验证协议；真实账号未实测 |
| Kimi API | 用户填写的 HTTPS 服务，预置 Moonshot 官方入口 | 本地假 API 服务验证协议；真实账号未实测 |
| 自定义 API | 用户明确填写的 HTTPS 服务 | 本地假 API 服务验证协议；具体第三方未实测 |
| Ollama | 回环地址的本机模型服务 | 本地假服务验证；真实模型未实测 |
| LM Studio | 回环地址的本机模型服务 | 本地假服务验证；真实模型未实测 |

Codex、Antigravity、WorkBuddy 是装在本机的客户端，但它们会把过滤后的文字发给 OpenAI／Google／腾讯的服务器；只有 Ollama、LM Studio 是完全在本机运行的。若客户端切换到其他供应商模型或网关，数据还受该客户端账号和服务配置约束。过滤可以减少身份信息暴露，不能保证 OCR 文字彻底匿名。使用前应核对第三方的隐私政策。

## 设置与密钥

设置页可切换方式、关闭整理、测试连接。关闭会阻止后续整理；已发起的调用会完成或超时，不能撤回已发送的文字。测试只发送程序内置的虚构报告，不读取档案。DeepSeek 和 Kimi 预置地址及模型名，可按服务实际能力修改；本机模型需填入已经安装或加载的模型名。云端 API 只接受 HTTPS，本机模型只接受回环地址，且绕过系统 HTTP 代理。所有 API 禁止重定向，避免文字或密钥发到另一个地址。

API 密钥通过 `/usr/bin/security` 保存在 macOS 钥匙串。保存使用交互输入流，密钥不出现在进程参数、设置数据库和应用日志中。数据库仅存放钥匙串条目的账户标识。不同数据目录使用不同标识。删除密钥只移除当前条目。钥匙串失败不会降级写入文件。备份数据库不包含 API 密钥。

## 识别与安全边界

`filtered_source` 保留原实现，先去掉姓名、身份号码、联系方式及就诊编号等身份信息。OCR 只作为不可信 JSON 数据传入客户端；命令通过参数列表调用，不经过 shell。所有命令行整理都在新建的临时目录运行，只准备结构文件及必要设置文件，结束后删除。

Codex 沿用只读沙盒、禁用 shell、图片、应用和 hooks、忽略用户配置及规则、临时会话、JSON Schema 等参数。Antigravity 使用 `-p`、JSON 输出、结构文件、沙盒与临时 `--settings`，逐项拒绝文件读写、命令、浏览及 MCP，并关闭 slash/skill 展开、状态栏与标题命令。不会传入跳过权限检查的参数。

Antigravity 官方说明，全局 Hook、插件和 MCP 在独立配置来源中加载，`--settings` 中的 `hooks` 键不能关闭这些来源。当前官方帮助及文档没有确认一种既完全隔离这些扩展又复用原登录的启动方法。因此程序只检查相关配置是否存在和插件目录是否非空；存在时将该方式标为不可用，并阻止真正启动。程序不读取扩展内容，不修改或卸载现有扩展，不复制凭据。此限制应等上游支持可靠隔离后解除。已安装客户端不等于可以安全启用。

CodeBuddy 使用 `dontAsk` 权限模式及空 `--tools`，只加载显式空 MCP 配置，关闭会话持久化、用户设置来源与 hooks；版本不支持这些参数时会失败并保留原件。它是待用户安装后实际验证的适配器，不能据假客户端测试声称真实客户端通过。

所有提供方共享同一个整理锁，有调用总期限；不自动切换到其他提供方。API 请求由一个临时 Python 子进程执行，钥匙串读取、DNS、TLS、发送、响应头和响应正文都包含在父进程控制的剩余期限内。对方即使持续慢速发送字节，也不能延长此期限；过期后父进程终止并回收整个进程组，再释放锁，不留下继续传输文字的后台线程。命令行客户端同样在过期后终止进程组。总期限包含等待整理锁；终止和资源回收可能增加少量调度时间。错误返回空字典，上传归档流程继续。输出先按结构检查，再复用 `recognition.py` 的原文片段校验；不能凭 AI 增添诊断、治疗或金额。病历、批次归组及保险资料各自的既有证据验证逻辑保持生效。CLI 自身可能保留会话记录，应用无法替第三方客户端保证其所有本地存储策略。

## 开发接口

`configure(config)` 配置当前上下文；`using(config)` 提供可恢复的上下文管理器。Web 请求与后台任务须各自绑定所属数据目录的配置，不能用进程全局可变配置。配置只允许 `provider`、`consent`、`base_url`、`model` 和 `keychain_account`。

`extract(text, kind, timeout, patient_hint)` 先过滤身份信息；`structured(data, schema, instructions, timeout)` 供已最小化的保险及归组输入使用。两者失败都返回 `{}`。`detect()` 返回方式、可用性及阻止原因；`test_connection(config)` 返回不含原始请求和错误日志的测试结果。旧模块 `codex_ai.py` 是兼容入口，保留旧测试和调用者的补丁位置。

## 参数核对来源

- [Google Antigravity CLI 帮助与设置](https://antigravity.google/docs/cli/reference/)
- [Antigravity headless 模式](https://antigravity.google/docs/cli/headless/)
- [Antigravity 权限规则](https://antigravity.google/docs/permissions/)
- [Antigravity 设置及独立配置来源](https://antigravity.google/docs/settings)
- [Antigravity Hook 加载位置](https://antigravity.google/docs/hooks)
- [CodeBuddy CLI 参数](https://www.codebuddy.ai/docs/cli/cli-reference)
- [CodeBuddy 权限规则](https://www.codebuddy.ai/docs/cli/permissions)
- [CodeBuddy 设置](https://www.codebuddy.ai/docs/cli/settings)

本机已执行 `agy --help` 核对参数。CodeBuddy 文档说明部分版本存在参数差异，因此保持错误时关闭的行为，不通过放宽权限来兼容。
