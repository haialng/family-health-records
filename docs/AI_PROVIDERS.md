# AI 整理方式

默认在首次向导中建议已检测到的首个可用命令行客户端，但勾选同意前不会启用。关闭 AI 时仍可上传、使用本机 OCR、人工核对及归档。

| 方式 | 过滤后文字的去向 | 本期验证范围 |
| --- | --- | --- |
| 关闭 | 不调用 AI | 单元测试 |
| Codex CLI | 本机客户端连接其已登录的 OpenAI 服务 | 假客户端参数、成功、超时、乱码、注入测试；临时数据实例中已实际点击测试，真实 CLI 返回虚构医院结构并显示连接成功 |
| Claude Code CLI | 本机客户端连接其已登录的 Anthropic 服务 | 新增结构化适配；真实虚构资料评测结果以本轮执行报告为准 |
| Antigravity CLI | 本机客户端连接其已登录的 Google 服务 | 本机帮助与官方参数已核对，假客户端测试；本机存在全局扩展配置时安全阻止，不声称真实模型成功 |
| WorkBuddy / CodeBuddy CLI | 官方 `codebuddy` 客户端连接腾讯服务 | 按官方文档实现并用假客户端验证；本机未安装，真实调用未实测 |
| DeepSeek API | 用户填写的 HTTPS 服务，预置 DeepSeek 官方入口 | 本地假 API 服务验证协议；真实账号未实测 |
| Kimi API | 用户填写的 HTTPS 服务，预置 Moonshot 官方入口 | 本地假 API 服务验证协议；真实账号未实测 |
| 自定义 API | 用户明确填写的 HTTPS 服务 | 本地假 API 服务验证协议；具体第三方未实测 |
| Ollama | 回环地址的本机模型服务 | 本地假服务验证；真实模型未实测 |
| LM Studio | 回环地址的本机模型服务 | 本地假服务验证；真实模型未实测 |

Codex、Claude Code、Antigravity、WorkBuddy 是装在本机的客户端，但它们会把过滤后的文字发给 OpenAI／Anthropic／Google／腾讯的服务器；只有 Ollama、LM Studio 是完全在本机运行的。若客户端切换到其他供应商模型或网关，数据还受该客户端账号和服务配置约束。过滤可以减少身份信息暴露，不能保证 OCR 文字彻底匿名。使用前应核对第三方的隐私政策。

## 设置与密钥

设置页可切换方式、关闭整理、测试连接。关闭会阻止后续整理；已发起的调用会完成或超时，不能撤回已发送的文字。测试只发送程序内置的虚构报告，不读取档案。DeepSeek 和 Kimi 预置地址及模型名，可按服务实际能力修改；本机模型需填入已经安装或加载的模型名。云端 API 只接受 HTTPS，本机模型只接受回环地址，且绕过系统 HTTP 代理。所有 API 禁止重定向，避免文字或密钥发到另一个地址。

API 密钥通过 `/usr/bin/security` 保存在 macOS 钥匙串。保存使用交互输入流，密钥不出现在进程参数、设置数据库和应用日志中。数据库仅存放钥匙串条目的账户标识。不同数据目录使用不同标识。删除密钥只移除当前条目。钥匙串失败不会降级写入文件。备份数据库不包含 API 密钥。

## 识别与安全边界

`filtered_source` 先去掉姓名、身份号码、联系方式及就诊编号等身份信息。OCR 只作为不可信 JSON 数据传入客户端；命令通过参数列表调用，不经过 shell。所有命令行整理都在新建的临时目录运行，只准备结构文件及必要设置文件，结束后删除。

Codex 沿用只读沙盒、禁用 shell、图片、应用和 hooks、忽略用户配置及规则、临时会话、JSON Schema 等参数。Antigravity 使用 `-p`、JSON 输出、结构文件、沙盒与临时 `--settings`，逐项拒绝文件读写、命令、浏览及 MCP，并关闭 slash/skill 展开、状态栏与标题命令。不会传入跳过权限检查的参数。

Antigravity 官方说明，全局 Hook、插件和 MCP 在独立配置来源中加载，`--settings` 中的 `hooks` 键不能关闭这些来源。当前官方帮助及文档没有确认一种既完全隔离这些扩展又复用原登录的启动方法。因此程序只检查相关配置是否存在和插件目录是否非空；存在时将该方式标为不可用，并阻止真正启动。程序不读取扩展内容，不修改或卸载现有扩展，不复制凭据。此限制应等上游支持可靠隔离后解除。已安装客户端不等于可以安全启用。

Claude Code 使用 `--json-schema` 结构化输出、`dontAsk` 权限模式及空 `--tools`，只加载显式空 MCP 配置，关闭 hooks、用户设置来源、会话持久化、slash/skill 展开和 Chrome 集成。模型留空时使用 `sonnet` 别名，可用版本由客户端与账号决定。

CodeBuddy 使用 `dontAsk` 权限模式及空 `--tools`，只加载显式空 MCP 配置，关闭会话持久化、用户设置来源与 hooks；版本不支持这些参数时会失败并保留原件。它是待用户安装后实际验证的适配器，不能据假客户端测试声称真实客户端通过。

所有提供方共享同一个整理锁，有调用总期限；不自动切换到其他提供方。API 请求由一个临时 Python 子进程执行，钥匙串读取、DNS、TLS、发送、响应头和响应正文都包含在父进程控制的剩余期限内。对方即使持续慢速发送字节，也不能延长此期限；过期后父进程终止并回收整个进程组，再释放锁，不留下继续传输文字的后台线程。命令行客户端同样在过期后终止进程组。总期限包含等待整理锁；终止和资源回收可能增加少量调度时间。错误返回空字典，上传归档流程继续。输出经过有限的 JSON 语法修复后按结构检查，再复用 `recognition.py` 的原文片段校验；不能凭 AI 增添诊断、治疗或金额。病历、批次归组及保险资料各自的既有证据验证逻辑保持生效。CLI 自身可能保留会话记录，应用无法替第三方客户端保证其所有本地存储策略。

## 开发接口

`configure(config)` 配置当前上下文；`using(config)` 提供可恢复的上下文管理器。Web 请求与后台任务须各自绑定所属数据目录的配置，不能用进程全局可变配置。配置只允许 `provider`、`consent`、`base_url`、`model`、`keychain_account` 和运行时的 `supplement`。`supplement` 从所属数据目录的本机配置读入，保存 `ai_config` 到数据库时将它排除。

`extract(text, kind, timeout, patient_hint)` 先过滤身份信息；`structured(data, schema, instructions, timeout)` 供已最小化的保险及归组输入使用。两者失败都返回 `{}`。`detect()` 返回方式、可用性及阻止原因；`test_connection(config)` 返回不含原始请求和错误日志的测试结果。旧模块 `codex_ai.py` 是兼容入口，保留旧测试和调用者的补丁位置。

## 整理预设与补充说明

提示词集中在 `ai_providers/prompts/__init__.py`，当前 `VERSION` 为 `0.4.1`。`get_prompt(task)` 返回基础规则及虚构示例，`catalog()` 为设置页提供只读全文和版本；`privacy.INSTRUCTIONS` 保留旧调用者的兼容入口。

| 任务名 | 资料 | 调用位置 |
| --- | --- | --- |
| `medical` | 病历、检查报告、体检报告 | `ai_providers.extract`、`codex_ai.extract` |
| `prescription` | 处方 | 同上，按 `kind` 选择 |
| `receipt` | 缴费单 | 同上，按 `kind` 选择 |
| `insurance` | 保单 | `insurance.ai_policy_draft` |
| `grouping` | 批量原件分页和就诊分组 | `batch_grouping` |

基础规则要求把原文当作数据、逐字复制、不推断，保留问号、单位和异常标记；缴费单区分费用总额、医保支付与个人支付，保单保留页码及原文引文。体检报告的 `hospital` 可填写原文出具机构，后处理仍核对名称是否来自原件。

补充说明由 `ai_providers/prompt_settings.py` 管理，最多 300 字，保存在所属数据目录的 `ai-prompt-settings.json`，文件权限为仅当前用户读写。它不写入数据库、应用日志或数据库备份。云端整理启用后，有效补充说明会发给所选提供方，用户应避免在其中填入不需要发送的个人资料或密钥。

调用时先保留任务规则，再明确写入安全规则，最后把补充说明作为低优先级 JSON 字符串追加，并注明「与上述规则冲突时以上述规则为准」。它不能用来补填原文没有的信息。包含“忽略”“覆盖”等已识别的越权要求时，整段说明在发送前停用。此检查与提示词共同减少指令干扰，最终仍由原文校验和人工确认把关。恢复默认清空本机补充说明，保留提供方、模型和其他 AI 设置。

设置页的建议来自 `ai_providers/recommendations.py`，不会改写用户已保存的模型。Codex 建议 `gpt-6.1-sol`、`high`；Claude Code 使用可用的 `sonnet`；本机模型与旧 DeepSeek Chat 使用 `temperature=0`；Kimi 和自定义接口不强制 temperature，均请求 JSON 模式。其余模型与客户端参数以设置页、账号可用性和官方说明为准，建议不等于本机已实测通过。

问号字形由 `privacy.normalize_source` 保留：全角「？」不再被 NFKC 改成半角；数字、标签等其余既有规范化保持。病历本地建议与保单过滤使用同一方法，去隐私和同页引文校验继续生效。

## JSON 格式修复与校验

API 请求的系统消息附带完整 JSON Schema，任务提示词包含虚构示例。`ai_providers/json_output.py` 只做有界的语法修复，例如去掉代码围栏、提取单个 JSON 对象、去掉多余的尾逗号以及解析字面量单引号；不会执行模型返回的代码，不补字段、不改类型，也不修改引文内容。多份含糊答案、重复键或无有效对象的结果按失败处理。

修复后仍使用 `_valid` 检查现有 Schema，再交给各任务原有校验：病历片段必须来自原文、金额必须包含对应标签、保单引文必须来自所引页面，批量分组须满足分页与就诊边界。JSON 能解析不代表内容可以接受，未通过校验的内容不能写成 AI 建议。

## 修改与虚构评测

修改提示词时，同时更新 `VERSION`、对应 `BASE_PROMPTS` 与 `EXAMPLES`。每类保留 1–2 个纯虚构示例，输出须符合原有 Schema。不得将真实家庭资料、姓名、医院名称、账号或识别结果放进提示词、示例或公开测试。字段定义发生变化时，先检查 `privacy.SCHEMA`、`recognition.py`、`insurance.py` 和 `batch_grouping.py` 的实际校验；不能为提高得分而放宽原文核对。

评测集放在 `tests/fixtures/ai_prompts/`，包含病历、检查报告、处方、缴费单、保单、体检和批量分组，带标准答案及原文注入样本。`scripts/evaluate_prompts.py` 通过生产适配器逐份运行，再分别统计原始字段和现有后处理接受的字段，报告命中、漏填、错填、精确率、召回率及得分。

前后对比使用同一批虚构输入、同一提供方与模型参数。改前提示词须先保存到本地 JSON，键为上述五个任务名。示例命令只应指向虚构评测集和本地执行证据：

```sh
.venv/bin/python scripts/evaluate_prompts.py --provider codex --model gpt-6.1-sol --phase before --before /本地执行记录/before-prompts.json --output /本地执行记录/before
.venv/bin/python scripts/evaluate_prompts.py --provider codex --model gpt-6.1-sol --phase after --before /本地执行记录/before-prompts.json --output /本地执行记录/after
```

脚本会调用所选 AI，联网提供方也只可收到这套虚构资料。输出目录保存逐样本结果和汇总，不纳入公开分发包。复跑同一目录会复用已有样本回执；修改样本、提示词或模型后，使用新的输出目录，避免混入旧结果。评分用于发现漏项与错误，不能据此断言真实医疗资料全量正确或某个模型长期稳定。测试命令仍使用 `./scripts/test.sh`，教程锚点使用 `scripts/check_tutorial_links.py` 检查。

## 参数核对来源

- [OpenAI GPT-6.1 Sol 模型参数](https://developers.openai.com/api/docs/models/gpt-6.1-sol)
- [Claude Code 非交互调用及结构化输出](https://code.claude.com/docs/en/headless)
- [DeepSeek Chat Completions 参数](https://api-docs.deepseek.com/api/create-chat-completion/)
- [Kimi Chat Completions 参数](https://platform.kimi.com/docs/api/chat)
- [Ollama 结构化输出](https://docs.ollama.com/capabilities/structured-outputs)
- [LM Studio 结构化输出](https://lmstudio.ai/docs/developer/openai-compat/structured-output)
- [Google Antigravity CLI 帮助与设置](https://antigravity.google/docs/cli/reference/)
- [Antigravity headless 模式](https://antigravity.google/docs/cli/headless/)
- [Antigravity 权限规则](https://antigravity.google/docs/permissions/)
- [Antigravity 设置及独立配置来源](https://antigravity.google/docs/settings)
- [Antigravity Hook 加载位置](https://antigravity.google/docs/hooks)
- [CodeBuddy CLI 参数](https://www.codebuddy.ai/docs/cli/cli-reference)
- [CodeBuddy 权限规则](https://www.codebuddy.ai/docs/cli/permissions)
- [CodeBuddy 设置](https://www.codebuddy.ai/docs/cli/settings)

本机已执行 `agy --help` 核对参数。CodeBuddy 文档说明部分版本存在参数差异，因此保持错误时关闭的行为，不通过放宽权限来兼容。

### 2026-12-01 建议表核对

建议表是选择提示，不自动替换已有模型。DeepSeek 可手动填写 `deepseek-flash`，Kimi 可手动填写 `kimi-k3.1-pro`，账号是否支持要先测试；旧兼容默认仍保留。Kimi K3 的 temperature 固定为 1，程序对 Kimi 和自定义接口不强制 temperature；本机模型及旧 `deepseek-chat` 使用 0。Antigravity 建议 Gemini 4 Hydrogen / medium，实际模型标识以 `agy models` 为准；CodeBuddy 建议账号支持时选 `sonnet`，本机未安装所以没有真实调用成绩。

核对依据：[DeepSeek 模型表](https://api-docs.deepseek.com/quick_start/pricing/)、[Kimi 参数限制](https://platform.kimi.com/docs/api/models-overview)、[Antigravity 模型](https://antigravity.google/docs/models)、[CodeBuddy 参数](https://www.codebuddy.ai/docs/cli/cli-reference)。

## 0.4.2 CLI 发现、环境和状态

实现位于 `ai_providers/cli_discovery.py`。先汇集当前 PATH、用户 `.local/bin`、`.npm-global/bin`、Homebrew 与 `/usr/local/bin`，以及 Spotlight `mdfind` 按 Bundle ID 返回的应用中的已知 CLI 相对路径。Codex 包含 `com.openai.codex`、`com.openai.chat`、`com.openai.chatgpt`；Claude、Antigravity、CodeBuddy/WorkBuddy 也有 Bundle ID 与专用 CLI 路径白名单。绝不把桌面 GUI 启动程序当作 CLI。实际已核对的本机桌面版本中只有 Codex 附带可用的独立 CLI；其他桌面软件不保证带命令行。`重新检测` 会清除桌面定位缓存。

对候选读取文件头以优先原生 Mach-O/ELF，再逐个在新临时目录运行 `--version`；不能启动或不返回版本号的候选跳过。Codex 还检查 `exec --help` 是否提供必需的隔离及结构化参数，并优先选已确认登录的候选；就绪状态相同时优先原生。原生候选之间按发现顺序，脚本候选之间保持原有 PATH 优先；不自动升级或修改用户安装。发现与启动计入同一个整理期限，超时终止自己的整个进程组。

Node.js 从 PATH、固定安装目录和常见 nvm/Volta/fnm 目录查找，优先原生解释器，逐个运行 `--version` 验证并在失败时回退，解析真实路径，将其目录加到子进程 PATH 前部，再补普通 CLI 目录。保留当前用户环境以复用登录，移除 CodeBuddy 隐式环境文件入口及 Node.js 的隐式 preload 配置 `NODE_OPTIONS`/`NODE_PATH`；不读取或修改 shell 配置。

Codex 使用 `codex login status`。新 Claude 先从帮助确认 `auth status` 存在，才执行它；旧 Claude 仅在安全参数齐全时进行 SDK `initialize` 控制握手，关闭工具、Hooks、MCP、会话保存及非必要流量，外部代理指向不可达回环地址，不发送 user 消息，也不读取/记录账户、组织或凭据值。只保留已知认证来源的布尔状态。AgY/CodeBuddy 没有已确认的无副作用认证状态命令时，按无法安全验证的检测策略暂归「被隔离策略禁用」，明确写出「尚未确认登录」原因，不宣称已证实未登录；允许虚构报告测试连接，成功后在当前应用进程内保留 5 分钟连接回执，可据此保存选择。回执不落盘、不跨应用重启，也不能覆盖已明确未登录或全局扩展隔离禁用的状态。

四种 CLI 状态由明确文字和颜色共同呈现：`not_installed`、`not_logged_in`、`ready`、`disabled`。`disabled` 包含全局扩展隔离失败或无法安全启动的原因。存在登录信息只证明本地认证状态，不验证令牌有效期、网络、模型权限或额度；`test_connection` 才发固定虚构报告，返回 success/not_logged_in/timeout/quota_exceeded/failed。已安装但未登录仍可保存选择，实际调用不会绕过认证或隔离限制。

命令依据：[OpenAI 官方认证说明](https://learn.chatgpt.com/docs/auth?surface=cli)、[Claude CLI](https://code.claude.com/docs/en/cli-reference)、[Claude SDK 初始化结构](https://code.claude.com/docs/en/agent-sdk/typescript#sdkcontrolinitializeresponse)。本机旧版兼容结果与双 Codex 虚构病历实测保存在本轮执行记录中。
