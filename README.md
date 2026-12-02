# 家庭健康档案

## 安装与启动

Mac 客户端适用于 **macOS 13 或更高版本**，内置 Apple 芯片和 Intel 的 Python、依赖及识别程序。使用客户端不需要预装 Python 或 Xcode。

- **下载 DMG**：到 [GitHub Releases](https://github.com/haialng/family-health-records/releases/latest) 下载 `family-health-records-macos.dmg`，打开后把应用拖进「应用程序」，再双击。首次被系统拦截时，按 [安装图文教程](docs/tutorials/01-install.md) 打开「系统设置」→「隐私与安全性」→「仍要打开」。应用使用 ad-hoc 签名，尚无 Apple 开发者签名和公证。
- **终端安装**：粘贴下面这行命令。脚本从 GitHub Release 下载 ZIP 和校验文件，验证 SHA-256 与包内签名，安装到 `~/Applications/` 并打开，不需要管理员密码。已有档案升级也用它，失败时可保留旧应用供回退。

```sh
curl -fsSL https://raw.githubusercontent.com/haialng/family-health-records/main/install.sh | bash
```

升级时，脚本的安装目录须与旧应用一致。若旧应用装在 `/Applications/`，使用 `curl -fsSL https://raw.githubusercontent.com/haialng/family-health-records/main/install.sh | INSTALL_ROOT=/Applications bash`；默认命令会安装到 `~/Applications/`。

想先看脚本内容，可以先下载，阅读后再运行：

```sh
curl -fsSL https://raw.githubusercontent.com/haialng/family-health-records/main/install.sh -o install.sh
less install.sh
bash install.sh
```

本地 ZIP 也可用 `INSTALL_SOURCE="/绝对路径/家庭健康档案.zip" bash install.sh` 安装，同目录需有对应的 `.zip.sha256` 文件。构建、签名和隔离测试方法见 [PACKAGING](docs/PACKAGING.md)。

双击客户端会打开默认浏览器。再次双击复用同一后台实例。按首次向导建立管理员、添加家人、选择 AI、查看存放和备份。可以在应用菜单退出，在设置中开关当前用户登录后的自动启动。卸载脚本默认保留档案，详见 [升级与卸载](docs/tutorials/07-update-uninstall.md)。

[使用教程](docs/tutorials/README.md)覆盖首次设置、手机、云盘、AI 和换电脑。应用资料截图使用虚构资料，应用网页截图可用 `scripts/capture_tutorials.py` 重新生成。系统与手机截图保留现有版本；教程中发布前的空地址说明，以本页的最新下载地址和安装命令为准。

## 设置中心与教程

管理员导航栏常驻「设置中心」。首次向导除建立管理员外都能跳过，之后到设置中心继续：家人账号、AI、恢复密钥、云同步、手机访问、防休眠、开机启动、升级及维护均有入口。基础设置、按需开启和工具分组展示；首页只显示基础设置未完成数量，可点「不再提醒」；设置中心仍保留数量和各项状态。状态来自本机保存的配置及最近结果，不能代替连通测试。

各项「查看教程」会定位到对应小节。`packaging/brand.json` 的 `tutorial_base_url` 目前留空，默认打开随应用附带的离线副本；管理员也能选择「只用离线教程」。以后配置网站地址后，点击才打开带版本参数的网站链接。离线副本及图片随客户端提供，须登录后阅读；手机通过已经开启的应用入口阅读同一份副本。网站打不开时可在设置中心切回离线教程，应用不会自动联网检测网站。

离线教程采用现代文档风，统一正文行宽、编号步骤、提示与隐私说明、表格及复制按钮，支持深色和手机窄屏。排版规则见 [ARTICLE_DESIGN](docs/ARTICLE_DESIGN.md)。

教程链接及稳定锚点统一放在 [links.json](docs/tutorials/links.json)，维护约定和个站读取方式见 [教程链接维护说明](docs/TUTORIAL_LINKS.md)。

## 能做什么

在 Mac 上保存家人的病历、检查报告、处方、缴费单和保险资料。照片和 PDF 在本机识别。为已分配给家人的资料开启 AI 后，应用按原文核对并自动归档，可以回看异常依据和原件。支持就诊汇总、费用统计、筛选、打印和 Excel 导出。

当前源码版本为 **0.5.1**，在 0.5.0 自动归档核对的基础上，增加诊断日志导出，修复桌面版内置 CLI 发现和 npm 客户端运行环境，写清安装、登录与隐私停用原因，并更新应用图标和教程排版。

一份 PDF 可以按原文确认的不同就诊或检查日期拆成多份资料，同一份资料的无日期续页结合原件上下文归到对应记录，每份都保留对应原页和原 PDF 入口。健康评估默认显示最近两条待复查提醒，以及同项目同单位最近六个检查日的结果。内置 AI 提示词可在设置中心的「整理指令」查看，也随源码发布。 [查看预设与来源校验](docs/AI_PROVIDERS.md#整理预设与补充说明)

## 数据存放和备份

默认数据目录为 `~/Library/Application Support/FamilyHealthRecords/`。原件、识别文字、账号和档案存入该目录中的 `family.sqlite3`，不会写入代码仓库。运行时的日志和备份也应保存在数据目录或自己指定的位置。测试和试用可另设目录和端口：

```sh
FAMILY_HEALTH_DATA_DIR="$(mktemp -d)" FAMILY_HEALTH_PORT=18887 ./start.command
```

**数据库本身永远不放进云盘。** 在设置页先保存恢复密钥（复制、打印或下载文本，勾选「我已保存好」），再开启每天加密备份。应用运行期间自动备份到本机，可复制到 iCloud、OneDrive 或自定义同步文件夹，本机和云盘各保留最近七份；也可点击「立即备份」。密钥同时保存在本机登录钥匙串。

云盘只放「备份」「收件箱」「复诊汇总」三类文件。收件箱按家人称呼子目录匹配。根目录资料可在完成成员分配后归档，开启 AI 的已分配资料可以自动核对。复诊 PDF 完全离线生成，默认关闭；开启前需确认明文会保存到云盘服务器。应用关闭或 Mac 休眠时自动任务暂停，下次启动继续。

设置页和首次设置都有「从备份恢复」入口，选择 `.fhb` 并输入恢复密钥，先校验，再自动备份当前数据后恢复。恢复后用原有账号登录，并重新配置这台 Mac 的 AI、云盘与备份。

详细的数据去向、限制、失败处理和跨 Mac 恢复步骤见 [云同步与恢复说明](docs/CLOUD_SYNC.md)。

## AI 选项与隐私

可以完全关闭 AI，使用本机识别并人工核对。设置页可检测客户端、切换提供方和使用虚构报告测试连接。

- **Codex、Claude Code、Antigravity、WorkBuddy／CodeBuddy**：装在本机的命令行客户端，会把过滤后的文字发往 OpenAI／Anthropic／Google／腾讯服务器，首次启用前需要明确同意。
- **DeepSeek、Kimi、自定义 OpenAI 兼容接口**：将过滤后的文字发送到选定接口。密钥保存在 macOS 钥匙串，不存入档案数据库。
- **Ollama、LM Studio**：连接本机回环地址上的模型服务；使用本机部署的模型时，整理推理可以完全在本机进行。需先自行安装模型服务并下载模型。

所有提供方复用身份信息过滤与原文证据校验；过滤不能保证移除自由文字中的所有身份线索，启用云端 AI 前请理解数据去向。AI 输出只作为待核对建议，未知或失败时继续保留原件和本机识别结果。CLI 在临时空目录执行，禁用工具并限制超时，OCR 文字仅作为输入数据传递。

AI 会按病历和检查报告、处方、缴费单、保单、批量分组选择内置提示词。设置页的「整理指令」可查看版本与全文，也可填写最多 300 字的补充说明；补充说明保存在本机独立配置中，不进入档案正文、应用日志或档案备份。恢复默认只清空补充说明。步骤见[整理指令和补充说明](docs/tutorials/05-ai.md#organizing-instructions)。

WorkBuddy 已接入官方独立 CodeBuddy 命令行，但作者实测未跑通，标为「作者未完成实测」，推荐优先使用 Codex。专用环境中已看到浏览器登录成功，随后 CLI 调用仍提示需要登录，原因还没查清。办公 App 的登录不能直接共用；设置页可打开「登录 WorkBuddy 账号」，也支持将官方 API Key 保存到钥匙串。尝试登录前先退出 WorkBuddy 桌面版，终端询问是否信任文件夹时选第 1 项，在终端输入 `/login`，终端自身显示登录成功才算完成。浏览器成功页面不能代替 CLI 的登录结果，登录后仍要通过虚构报告测试；步骤与隐私边界见 [WorkBuddy 教程](docs/tutorials/05-ai.md#codebuddy)。

各提供方参数、官方依据和实际测试范围见 [AI 提供方说明](docs/AI_PROVIDERS.md)，提示词位置、修改与虚构评测方法也在其中。

## 手机在家里访问

在 Mac 管理员设置页开启「允许家里的手机访问」。手机和 Mac 连同一个 Wi-Fi，扫码、输入一次性配对码，再用家人账号登录。设置页可以撤销设备。默认关闭，关闭后会关闭本次应用的局域网监听。HTTP 页面使用系统拍照或相册选择，不使用网页取景。Mac 要保持开机且客户端运行。

出门后可按 [外网访问教程](docs/tutorials/08-phone-outside.md)选择 Cloudflare 或 Tailscale，也可使用 [云盘收件箱](docs/tutorials/04-cloud-inbox.md)。[扫码与添加到主屏幕](docs/tutorials/03-phone-at-home.md)包含 iPhone、安卓步骤。

## 手机在外面访问

设置页和首次向导可选两条路，默认关闭。Cloudflare 使用免费账号及可接入 Cloudflare 的域名，也支持已有付费域名；客户端内置连接程序，填 API 令牌和完整 HTTPS 公网网址后自动建立隧道，或粘贴手动建立的隧道运行令牌。手机通过 HTTPS 扫码、一次性配对、家人账号登录后使用，API 和运行令牌只存 macOS 钥匙串。Cloudflare 会处理代理经过的网页和上传内容。隧道由 Mac 向外连接，无需开放传入端口。

Tailscale 不需要域名，Mac 和手机都要安装并登录同一账号；应用只检测状态、监听本机 Tailscale 地址，不修改其网络配置。手机沿用配对与账号登录，HTTP 上传使用系统拍照或相册。

Mac 仍须开机、联网并运行应用。免费域名可能暂停申请、失效或收回，需要按服务商规则续期。图文步骤、权限勾选和关闭方法见 [第八篇教程](docs/tutorials/08-phone-outside.md)，数据流向、令牌与隔离设计见 [REMOTE_ACCESS](docs/REMOTE_ACCESS.md)。本地替身测试、临时 quick tunnel、公网手机与户主账号实测分别记录，不能相互替代。

## 出问题了怎么办：导出诊断日志

管理员在这台 Mac 打开「设置中心」→「导出诊断日志」，先看包内说明，也可以展开 `summary.txt` 摘要。确认导出后，应用会把 `家庭健康档案-诊断-日期时间.zip` 保存到「下载」，并在访达里选中。首次向导出错和 AI 测试失败的提示里也有入口。

包里包含版本、系统、服务和 AI 检测状态、最近错误类别及耗时，以及再次脱敏的日志和配置副本。病历正文、OCR 文字、AI 输入输出、图片、PDF、数据库、备份、补充说明和账号凭据都不打包；配置中的密码、密钥和 token 只保留是否设置。导出在本机完成，不联网，也不会自动上传。

到 [GitHub Issues 新建问题](https://github.com/haialng/family-health-records/issues/new)，写清遇到什么、之前点了哪些按钮，再把 zip 拖进去。完整图文步骤见[出问题了怎么办：导出诊断日志](docs/tutorials/10-diagnostics.md#export-diagnostics)。

## 从源码启动与测试

开发需要 Python 3.10 或更高版本和 Apple 命令行工具（Swift 编译器）。如未安装编译工具，先运行 `xcode-select --install`。在源码目录运行：

```sh
./start.command
```

脚本创建独立虚拟环境、安装依赖、编译 OCR 并启动服务。首次安装依赖需要联网。默认打开 `http://127.0.0.1:8787`。关闭运行脚本的终端或按 Ctrl+C 停止这次源码实例。开发脚本与打包客户端使用相同的数据规则；试验请指定临时数据目录。

测试命令：

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
./scripts/test.sh
```

七个迁移回归脚本和新增单元测试均使用临时目录与虚构资料。OCR/PDF 回归需要先运行启动脚本完成 Swift 编译，或执行 `mkdir -p .build && swiftc ocr.swift -o .build/health-ocr`。

项目使用 [MIT 许可证](LICENSE)。

## 客户端与图标维护

Codex 桌面版自带命令行和单独安装的 CLI 都可以使用，前提是命令行能启动、已有登录信息、账号有模型权限和额度。应用用 Bundle ID 查找桌面版，优先可运行的原生程序；npm 安装的客户端会查找 Node.js 并只补到子进程的 PATH。检测不发送档案，实际连接用内置虚构报告检查。状态会区分「未安装」「还没登录」「待测试连接」「需要检查安装」「为保护隐私已停用」及「已安装且可用」，卡片列出原因、下一步和教程。无法确认登录或尚未做测试时显示「待测试连接」；只有确实发现 Hook、插件、MCP 或 rules 时才显示「为保护隐私已停用」，并写明类别和目录。客户端启动不了、缺少 Node.js 或版本不兼容时提示检查安装；登录状态存在仍需测试连接。细节见 [AI_PROVIDERS](docs/AI_PROVIDERS.md)。

应用和网页图标采用用户选定的原版深绿底心形图案，由 SVG 生成；macOS 版加标准圆角、透明留边和轻微投影，网页与手机图标保持满版。A/B/C 仅保留为备选。替换与重新生成方法见 [ICON_DESIGN](docs/ICON_DESIGN.md)。
