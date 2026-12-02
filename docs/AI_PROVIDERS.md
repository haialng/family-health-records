# AI 整理方式

默认在首次向导中建议已检测到的首个可用命令行客户端，但勾选同意前不会启用。关闭 AI 时仍可上传、使用本机 OCR、人工核对及归档。

| 方式 | 过滤后文字的去向 | 本期验证范围 |
| --- | --- | --- |
| 关闭 | 不调用 AI | 单元测试 |
| Codex CLI | 本机客户端连接其已登录的 OpenAI 服务 | 假客户端参数、成功、超时、乱码、注入测试；临时数据实例中已实际点击测试，真实 CLI 返回虚构医院结构并显示连接成功 |
| Claude Code CLI | 本机客户端连接其已登录的 Anthropic 服务 | 新增结构化适配；真实虚构资料评测结果以本轮执行报告为准 |
| Antigravity CLI | 本机客户端连接其已登录的 Google 服务 | 本机帮助与官方参数已核对，假客户端测试；本机存在全局扩展配置时安全阻止，不声称真实模型成功 |
| WorkBuddy / CodeBuddy CLI | 官方独立 `codebuddy` 客户端连接腾讯服务 | 已接入官方命令行并做假客户端验证；作者实测未跑通，登录后调用仍提示需要登录，标为「作者未完成实测」；推荐优先用 Codex |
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

CodeBuddy 只调用官方独立 CLI，不调用 WorkBuddy 办公 App 附带的私有授权版本。使用空 `--tools`、显式空 strict MCP、`--setting-sources none`、空 hooks/插件设置和 `--no-session-persistence --max-turns 1`。不传 `--json-schema`：它依赖 StructuredOutput 工具，与禁用所有工具冲突；Schema 附在标准输入中的提示词里，结果仍由应用本地全量校验。具体目录、认证和 hooks 信任边界见后文「WorkBuddy 独立 CLI」。

所有提供方共享同一个整理锁，有调用总期限；不自动切换到其他提供方。API 请求由一个临时 Python 子进程执行，钥匙串读取、DNS、TLS、发送、响应头和响应正文都包含在父进程控制的剩余期限内。对方即使持续慢速发送字节，也不能延长此期限；过期后父进程终止并回收整个进程组，再释放锁，不留下继续传输文字的后台线程。命令行客户端同样在过期后终止进程组。总期限包含等待整理锁；终止和资源回收可能增加少量调度时间。错误返回空字典，上传归档流程继续。输出经过有限的 JSON 语法修复后按结构检查，再复用 `recognition.py` 的原文片段校验；不能凭 AI 增添诊断、治疗或金额。病历、批次归组及保险资料各自的既有证据验证逻辑保持生效。CLI 自身可能保留会话记录，应用无法替第三方客户端保证其所有本地存储策略。

## 开发接口

`configure(config)` 配置当前上下文；`using(config)` 提供可恢复的上下文管理器。Web 请求与后台任务须各自绑定所属数据目录的配置，不能用进程全局可变配置。配置只允许 `provider`、`consent`、`base_url`、`model`、`keychain_account`、`codebuddy_site`、应用强制给定的 `codebuddy_profile` 和运行时的 `supplement`。`codebuddy_site` 限 `cn`/`global`；`codebuddy_profile` 由数据目录推导，不接受页面自填路径。`supplement` 从所属数据目录的本机配置读入，保存 `ai_config` 到数据库时将它排除。

`extract(text, kind, timeout, patient_hint)` 先过滤身份信息；`structured(data, schema, instructions, timeout)` 供已最小化的保险及归组输入使用。两者失败都返回 `{}`。`detect(config=None)` 返回方式、可用性及阻止原因；Web 层传入所属数据目录的运行配置，CodeBuddy 的状态不跨目录混用。`test_connection(config)` 返回不含原始请求和错误日志的测试结果。旧模块 `codex_ai.py` 是兼容入口，保留旧测试和调用者的补丁位置。

## 整理预设与补充说明

提示词集中在 `ai_providers/prompts/__init__.py`，当前 `VERSION` 为 `0.5.0`。`get_prompt(task)` 返回基础规则及虚构示例，`catalog()` 为设置页提供只读全文和版本；`privacy.INSTRUCTIONS` 保留旧调用者的兼容入口。

| 任务名 | 资料 | 调用位置 |
| --- | --- | --- |
| `medical` | 病历、检查报告、体检报告 | `ai_providers.extract`、`codex_ai.extract` |
| `prescription` | 处方 | 同上，按 `kind` 选择 |
| `receipt` | 缴费单 | 同上，按 `kind` 选择 |
| `insurance` | 保单 | `insurance.ai_policy_draft` |
| `grouping` | 批量原件分页、日期拆分和就诊分组 | `batch_grouping` |
| `archive_review` | 自动核对归档的来源、逐项异常结果及无法核实的片段 | `archive_review_ai.review_documents` |
| `archive_review_focused` | 重试时补充具体阅读依据 | 同上，处理重试任务时使用 |

基础规则要求把原文当作数据、逐字复制、不推断，保留问号、单位和异常标记；缴费单区分费用总额、医保支付与个人支付，保单保留页码及原文引文。体检报告的 `hospital` 可填写原文出具机构，后处理仍核对名称是否来自原件。

补充说明由 `ai_providers/prompt_settings.py` 管理，最多 300 字，保存在所属数据目录的 `ai-prompt-settings.json`，文件权限为仅当前用户读写。它不写入数据库、应用日志或数据库备份。云端整理启用后，有效补充说明会发给所选提供方，用户应避免在其中填入不需要发送的个人资料或密钥。

调用时先保留任务规则，再明确写入安全规则，最后把补充说明作为低优先级 JSON 字符串追加，并注明「与上述规则冲突时以上述规则为准」。它不能用来补填原文没有的信息。包含“忽略”“覆盖”等已识别的越权要求时，整段说明在发送前停用。此检查与提示词共同减少指令干扰，自动归档前会执行逐项原文校验，原件无法核实的内容在详情中标注。关闭 AI 时可使用人工确认流程。恢复默认清空本机补充说明，保留提供方、模型和其他 AI 设置。

设置页的建议来自 `ai_providers/recommendations.py`，不会改写用户已保存的模型。Codex 建议 `gpt-6.1-sol`、`high`；Claude Code 使用可用的 `sonnet`；本机模型与旧 DeepSeek Chat 使用 `temperature=0`；Kimi 和自定义接口不强制 temperature，均请求 JSON 模式。其余模型与客户端参数以设置页、账号可用性和官方说明为准，建议不等于本机已实测通过。

问号字形由 `privacy.normalize_source` 保留：全角「？」不再被 NFKC 改成半角；数字、标签等其余既有规范化保持。病历本地建议与保单过滤使用同一方法，去隐私和同页引文校验继续生效。

## JSON 格式修复与校验

API 请求的系统消息附带完整 JSON Schema，任务提示词包含虚构示例。`ai_providers/json_output.py` 只做有界的语法修复，例如去掉代码围栏、提取单个 JSON 对象、去掉多余的尾逗号以及解析字面量单引号；不会执行模型返回的代码，不补字段、不改类型，也不修改引文内容。多份含糊答案、重复键或无有效对象的结果按失败处理。

修复后仍使用 `_valid` 检查现有 Schema，再交给各任务原有校验：病历片段必须来自原文、金额必须包含对应标签、保单引文必须来自所引页面，批量分组须满足分页与就诊边界。JSON 能解析不代表内容可以接受，未通过校验的内容不能写成 AI 建议。

## 修改与虚构评测

修改提示词时，同时更新 `VERSION`、对应 `BASE_PROMPTS` 与 `EXAMPLES`。每类保留 1–2 个纯虚构示例，输出须符合原有 Schema。不得将真实家庭资料、姓名、医院名称、账号或识别结果放进提示词、示例或公开测试。字段定义发生变化时，先检查 `privacy.SCHEMA`、`recognition.py`、`insurance.py` 和 `batch_grouping.py` 的实际校验；不能为提高得分而放宽原文核对。

评测集放在 `tests/fixtures/ai_prompts/`，包含病历、检查报告、处方、缴费单、保单、体检和批量分组，带标准答案及原文注入样本。`scripts/evaluate_prompts.py` 通过生产适配器逐份运行，再分别统计原始字段和现有后处理接受的字段，报告命中、漏填、错填、精确率、召回率及得分。

前后对比使用同一批虚构输入、同一提供方与模型参数。改前提示词须先保存到本地 JSON，键为相关任务名。示例命令只应指向虚构评测集和本地执行证据：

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

建议表是选择提示，不自动替换已有模型。DeepSeek 可手动填写 `deepseek-flash`，Kimi 可手动填写 `kimi-k3.1-pro`，账号是否支持要先测试；旧兼容默认仍保留。Kimi K3 的 temperature 固定为 1，程序对 Kimi 和自定义接口不强制 temperature；本机模型及旧 `deepseek-chat` 使用 0。Antigravity 建议 Gemini 4 Hydrogen / medium，实际模型标识以 `agy models` 为准；CodeBuddy 建议账号支持时选 `sonnet`，独立 CLI 的真实账号调用尚未验收。

核对依据：[DeepSeek 模型表](https://api-docs.deepseek.com/quick_start/pricing/)、[Kimi 参数限制](https://platform.kimi.com/docs/api/models-overview)、[Antigravity 模型](https://antigravity.google/docs/models)、[CodeBuddy 参数](https://www.codebuddy.ai/docs/cli/cli-reference)。

## 0.5.1 CLI 发现、环境和状态

实现位于 `ai_providers/cli_discovery.py`。先汇集当前 PATH、用户 `.local/bin`、`.npm-global/bin`、Homebrew 与 `/usr/local/bin`，以及 Spotlight `mdfind` 按 Bundle ID 返回的应用中的已知 CLI 相对路径。Codex 包含 `com.openai.codex`、`com.openai.chat`、`com.openai.chatgpt`；Claude、Antigravity 也有 Bundle ID 与专用 CLI 路径白名单。WorkBuddy 按 `com.tencent.workbuddy.mac` 识别办公 App，但它的内置 CLI 不进入运行候选；CodeBuddy 只选独立安装入口。绝不把桌面 GUI 启动程序当作 CLI。其他桌面软件是否带有适用命令行，取决于具体版本。`重新检测` 会清除桌面定位缓存。

对候选读取文件头以优先原生 Mach-O/ELF，再逐个在新临时目录运行 `--version`；不能启动或不返回版本号的候选跳过。Codex 还检查 `exec --help` 是否提供必需的隔离及结构化参数，并优先选已确认登录的候选；就绪状态相同时优先原生。原生候选之间按发现顺序，脚本候选之间保持原有 PATH 优先；不自动升级或修改用户安装。发现与启动计入同一个整理期限，超时终止自己的整个进程组。

Node.js 从 PATH、固定安装目录和常见 nvm/Volta/fnm 目录查找，优先原生解释器，逐个运行 `--version` 验证并在失败时回退，解析真实路径，将其目录加到子进程 PATH 前部，再补普通 CLI 目录。Codex 等按既有规则保留当前用户环境以复用登录，移除隐式环境文件入口及 Node.js 的隐式 preload 配置 `NODE_OPTIONS`/`NODE_PATH`；CodeBuddy 单独使用白名单环境和本应用专用 HOME/config，不继承普通客户端认证变量。不读取或修改 shell 配置。

Codex 使用 `codex login status`。新 Claude 先从帮助确认 `auth status` 存在，才执行它；旧 Claude 仅在安全参数齐全时进行 SDK `initialize` 控制握手，关闭工具、Hooks、MCP、会话保存及非必要流量，外部代理指向不可达回环地址，不发送 user 消息，也不读取/记录账户、组织或凭据值。只保留已知认证来源的布尔状态。AgY 没有已确认的无副作用认证状态命令时，显示「待测试连接」，明确写出「尚未确认登录」原因，不宣称已证实未登录；允许虚构报告测试连接，成功后在当前应用进程内保留 5 分钟连接回执，可据此保存选择。CodeBuddy 使用后文单独的虚构病历验证规则。回执不落盘、不跨应用重启，也不能覆盖已明确未登录或全局扩展隔离禁用的状态。

CLI 卡片按实际原因显示状态，内部 state 值与对用户的提示分开：

| 显示文字 | 适用情况 | 下一步 |
| --- | --- | --- |
| 未安装 | 没找到命令行客户端 | 按教程安装，再重新检测 |
| 还没登录 | 客户端明确报告未登录，或尚未建立本应用的专用登录目录 | 本人完成登录，再测试连接 |
| 待测试连接 | 已安装但还没通过虚构测试，或 Codex／Claude／Antigravity 无法安全确认登录 | 先用内置虚构报告测试，不将未知状态当成隐私停用 |
| 需要检查安装 | 找到客户端却启动不了、缺少 Node.js，或版本不兼容 | 检查安装和版本，保留原有配置 |
| 为保护隐私已停用 | 确实发现 Hook、插件、MCP 或 rules | 卡片写明类别与目录，按说明换干净的专用目录；不删除其他客户端配置 |
| 已安装且可用 | 已得到对应的认证或虚构样本验证证据 | 保存后测试连接，实际调用仍受网络、权限与额度影响 |

存在登录信息只证明本地认证状态，不验证令牌有效期、网络、模型权限或额度；`test_connection` 才发固定虚构报告，返回 success/not_logged_in/timeout/quota_exceeded/failed 等类别。已安装但未登录仍可保存选择，实际调用不会绕过认证或隔离限制。

命令依据：[OpenAI 官方认证说明](https://learn.chatgpt.com/docs/auth?surface=cli)、[Claude CLI](https://code.claude.com/docs/en/cli-reference)、[Claude SDK 初始化结构](https://code.claude.com/docs/en/agent-sdk/typescript#sdkcontrolinitializeresponse)。本机旧版兼容结果与双 Codex 虚构病历实测保存在本轮执行记录中。


## WorkBuddy 独立 CLI

已接入官方命令行，作者实测未跑通，当前标为「作者未完成实测」，推荐优先使用 Codex。2026-12-02 的专用环境中已看到浏览器登录成功并生成认证文件，但相同环境下的 CLI 调用仍返回需要登录，沙盒内外都未得到成功推理；原因尚未查清。认证文件存在不能当作认证有效或模型可用的证据。

### 接入与配置归属

0.5.1 采用官方 npm 包 `@tencent-ai/codebuddy-code`，安装命令为 `npm install -g @tencent-ai/codebuddy-code`。应用不会代装 Node.js 或 CLI。腾讯官方 [快速入门](https://www.codebuddy.cn/docs/cli/quickstart)列有安装与浏览器登录步骤，[斜杠命令](https://www.codebuddy.cn/docs/cli/slash-commands)确认 `/login` 是交互命令。这里不把 `codebuddy login` 写成可执行子命令。

仅检测到办公 App 时，说明其登录不能直接给本应用使用，提示安装独立 CLI 并单独登录。本机 WorkBuddy 5.11.3 的 Bundle ID 为 `com.tencent.workbuddy.mac`；其内部入口 `Contents/Resources/app.asar.unpacked/cli/bin/codebuddy` 使用 App 私有授权链路，不能用于本适配器。不读取 App token、不复制凭据、不仿造 IPC；检测到 App 只证明 App 安装存在。

应用在所属数据目录新建 `ai/codebuddy-profile/`，每次将 `HOME` 和 `CODEBUDDY_CONFIG_DIR` 同时指向它。设置页「登录 WorkBuddy 账号」仅打开 Terminal，在同一专用环境运行独立 CLI。先退出 WorkBuddy 桌面版；终端询问是否信任文件夹时选第 1 项，再在交互界面输入 `/login`，由本人完成浏览器认证。必须回到终端核对 CLI 自身显示登录成功，不能只看浏览器的成功页面。不会在默认 HOME 登录后复制登录信息。打开终端不等于已登录，登录完成也不等于模型已可用。登录动作不自动保存站点或切换 AI 提供方；返回后由用户重新选择 WorkBuddy 与同一站点，保存并测试，避免登录时顺带改变原有 AI 设置。

支持由现有钥匙串接口提供官方 `CODEBUDDY_API_KEY`，只注入本次子进程 env，不出现在 argv、数据库或日志中。站点限定中国站与海外站：中国站注入 `CODEBUDDY_INTERNET_ENVIRONMENT=internal`，海外站不注入该变量，依据 [官方身份与访问管理](https://www.codebuddy.cn/docs/cli/iam)。站点与密钥必须对应，不保证办公 App 与 CLI/API 的积分、套餐或计费权益相同。

### 运行与 hooks 边界

独立配置目录由本应用创建，不加载普通 HOME 或项目配置。每次运行前检查专用目录；发现自定义 hooks、plugins、MCP 或 rules 就拒绝运行，并保留原因。凭据文件只交由官方 CLI 自己处理，应用不打开其内容。检查只针对本应用专用目录，不修改其他客户端配置。

本任务的隔离口径将 CLI 产品内部自带的 hooks 视为 CLI 本身的一部分，信任它与信任 CLI 等同。`--settings '{"hooks":{},"enabledPlugins":{}}'` 不足以证明内部 hooks 全部禁用，文档和界面不得声称全禁。调整依据为 2026-12-01 任务书追加 4；不能把原研究报告里更严格、未能满足的全禁口径误写成已经实测通过。

macOS 的模型打印调用另加系统文件访问沙箱，拒绝读取真实 HOME 与本应用数据目录，只放行专用登录目录、当前空工作目录和所需程序文件；禁止派生子进程（`process-fork`），阻止快速脱离进程组的后台程序。轮询只能回收已观察到的后代，不能保证抓住任意瞬时 double-fork，因此以系统禁止派生作为打印调用的保守约束。若实际 CLI 版本依赖额外子程序，则返回 `unsupported_isolation`，保留禁用状态，不解除限制重试；真实账号路线兼容性需按验收清单确认。人工登录没有病历输入，Terminal 登录流程与模型打印限制分开。

每次使用新的空临时 cwd；输入资料、提示和 Schema 经 stdin；白名单环境只包含运行所需变量、专用 HOME/config 和显式选择的认证方式。设置 `CODEBUDDY_DISABLE_PARENT_MEMORY=1`、`CODEBUDDY_API_KEY_HELPER_DISABLED=1`、`CODEBUDDY_DISABLE_CUSTOM_MODELS_FILE=1`；登录环境还保留 `CODEBUDDY_DISABLE_PLUGIN_INSTALLS=1` 和 `CODEBUDDY_SKIP_BUILTIN_MARKETPLACE=1`，避免登录时下载模型运行不允许的插件，不继承 App 的 product、gateway、IPC、token 或普通 CLI 环境。运行参数必须包含：

```text
-p --output-format json
--tools ""
--strict-mcp-config --mcp-config '{"mcpServers":{}}'
--setting-sources none
--settings '{"hooks":{},"enabledPlugins":{}}'
--no-session-persistence --max-turns 1
```

不使用 `--json-schema`；业务输出通过既有有界 JSON 解析、Schema 与原文校验。发现参数缺失、Node.js 不可运行或版本不兼容时拒绝运行，不能删去隔离参数重试。发现、配置检查、钥匙串读取与请求共享总期限，输出有大小上限；超时终止本次进程树。`--no-session-persistence` 约束会话 transcript，不等于 CLI 不写日志、trace 或状态文件，专用登录目录与一次性临时工作目录须分开管理。

### 检测与验证证据

分别保存 installed、capabilities、auth 与 sample_validation；`--version`、`--help`、App 登录画面、凭据文件存在、daemon 状态都不能推出 ready。日常重新检测不发模型请求；没有明确认证回执时说明尚需完成本人登录与虚构样本验证。

连接测试只使用内置虚构病历，必须同时核对退出码、stdout、stderr 和 JSON 封装。`Authentication required` 即使退出码为 0 也记为未登录，不能当成空成功结果；非 JSON/空输出、网络错误、额度/权限错误与超时分别处理，不凭普通 403 断言 token 过期。只有合法成功封装、业务 Schema 通过、虚构医院与「胃炎？待排」均保留原文，且隔离检查通过，才记录可用。可用回执仅在当前进程保留 5 分钟，按专用目录、CLI 路径、站点、钥匙串条目标识和模型区分；后续失败会清除可用状态，不跨应用重启保存。测试不会自动 `/login`，也不调用可能先登出的 ACP authenticate。

单项证据须分开标注：JSON 封装、Schema、工具禁用、MCP、hooks 信任口径、会话持久化与工作目录限制，各自区分参数/静态核对、假 CLI 实际断言及真实 CLI 样本。假 CLI 成功不能充当真实账号模型成功或 OS 文件访问拒绝证明。作者真实账号测试未跑通：浏览器登录成功后，CLI 仍返回需要登录，未得到成功推理。后续先查清认证恢复问题，再验收虚构样本；当前不宣称可用。

开发核对来源为 [CLI 参数](https://www.codebuddy.cn/docs/cli/cli-reference)、[身份说明](https://www.codebuddy.cn/docs/cli/iam)、[快速入门](https://www.codebuddy.cn/docs/cli/quickstart)及本地 `WorkBuddy安装/登录接入研究.md` 的已安装公开代码证据；在线文档和实际版本不同步时，以已验证能力为准并保持错误时关闭。
