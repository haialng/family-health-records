# 打包与安装维护

## 为什么用独立 Python

应用内放两套 [python-build-standalone](https://github.com/astral-sh/python-build-standalone/blob/main/docs/distributions.rst) 的 install-only 运行时，分别对应 Apple 芯片和 Intel。Swift 启动器按本机架构选择。这样避免把开发机虚拟环境的绝对路径带给用户，也无需让用户安装 Python、Xcode 或 Rosetta。OCR 和启动器分别交叉编译，再由 `lipo` 合成通用二进制。最低 macOS 13。

构建时才联网下载 Python 和依赖。Python 版本、上游发布日及两个 SHA-256 固定在 `packaging/python-runtime.json`，下载后先校验再解压。依赖遵循 requirements.txt 版本范围；精确重现历史依赖版本时应另存该次构建日志和 wheel 缓存。应用安装后启动不执行 pip 或 swiftc。

## 品牌与发布配置

品牌、版本与发布地址以 `packaging/brand.json` 为准。当前仓库为 [haialng/family-health-records](https://github.com/haialng/family-health-records)，源码版本为 0.4.2（本轮仅本地构建，公开版本仍为 0.4.1），Bundle ID 为 `io.github.haialng.familyhealthrecords`。`tutorial_base_url` 继续留空，应用提供离线教程；网站上线后另发新版。

`update_url` 使用 GitHub Releases latest API，读取 `tag_name` 中的版本。只有管理员在本机点击「检查更新」才访问，不随页面打开或应用启动查询。ZIP 与 `.zip.sha256` 使用 latest Release 下的固定文件名。

`install.sh` 内置发布默认值，单独下载或通过 `curl … | bash` 运行均不需要旁边有配置文件。构建器先校验默认值与 `brand.json` 一致；改发布地址后须同步脚本默认值，相关测试会核对。下载后校验 SHA-256，再校验签名；本地测试仍可指定 `INSTALL_SOURCE` 和可信的 `INSTALL_SHA256`。

```sh
curl -fsSL https://raw.githubusercontent.com/haialng/family-health-records/main/install.sh | bash
```

首次公开版仅更改 Bundle ID，数据目录仍为 `FamilyHealthRecords`，备份钥匙串服务仍为 `FamilyHealthRecords.encrypted-backup`，AI 服务仍为 `family-health-records.ai`；账户标识继续按数据路径等原规则生成。旧内部占位 ID 的应用不作为正式版本原地覆盖：安装器会明确拒绝；应先退出并移走测试副本，数据目录及恢复密钥保持原位。正式版本之间沿用下述升级流程。登录项标签随正式 Bundle ID 派生，本次发布不会接管或迁移旧测试登录项。

## 开发机打包

1. 准备 macOS、Xcode 命令行工具及开发 Python 环境。
2. 在仓库根目录安装 `requirements-dev.txt`，默认开发 Python 是 `.venv/bin/python`。
3. 运行 `./packaging/build_app.sh`；也可设 `BUILD_PYTHON=/绝对路径/python3`。
4. 输出在 `dist/`：应用、dmg、zip、zip.sha256 和 artifacts.json。构建缓存只在 `.build/packaging/`。
5. 验证：`codesign --verify --deep --strict dist/*.app`。用 `file` 和 `lipo -info` 检查包内 `Contents/Resources/app/.build/health-ocr`。
6. 重复运行会重建输出。版本或源码变化后必须重新构建，不能修改已签名应用内部文件。

## 签名与首次打开

本次发布使用 `codesign --sign -` 做 ad-hoc 签名。它校验包内内容完整性，不提供开发者身份验证，也没有 Apple 公证。不要将它写成“已公证”或“系统信任的开发者”。

1. 打开 dmg，把应用拖进“应用程序”。
2. 双击应用。系统可能说无法验证开发者。
3. 打开“系统设置 → 隐私与安全性”，找到这次拦截，点“仍要打开”。
4. 再确认打开。不同 macOS 版本措辞可能有区别。
5. 系统界面截图待补。不要伪造截图，也不要要求用户关闭系统安全检查。

本机从未经过下载隔离的新包成功打开，不能证明带 quarantine 的真实下载在全新用户账户中的行为。需要另行人工验证。

## 终端本地安装与卸载

在完整源码目录运行：

```sh
INSTALL_SOURCE='/本地路径/家庭健康档案.zip' bash install.sh
```

同路径需要 `家庭健康档案.zip.sha256`；也可用 `INSTALL_SHA256=64位摘要`。脚本检查 SHA 和应用签名，装进 `~/Applications/` 并打开。不要求管理员密码。`INSTALL_APP_NAME` 仅用于测试副本名称，`INSTALL_ROOT` 可选隔离安装目录；验收使用临时安装位置、临时数据目录和独立登录标签。

```sh
bash uninstall.sh
bash uninstall.sh --delete-data
```

默认只删应用、本应用所有的登录项和安装位置记录，保留档案。第二条命令还需要输入“删除全部档案”。不接受归属不明的同名应用或登录项。手动删除 app 也不会删数据。安装在 `/Applications/` 的拖拽副本请从访达移到废纸篓，或指定 `INSTALL_ROOT=/Applications`，系统权限不足时会明确报错。

安装位置旁的 `.app.installation.plist` 保存数据目录、端口和登录标签，不保存口令、密钥或病历。测试副本隔离设置通过 `FAMILY_HEALTH_DATA_DIR`、`FAMILY_HEALTH_PORT`、`FAMILY_HEALTH_LAUNCH_LABEL` 传入。卸载读取该文件，因此不会把测试数据误认为正式数据。`INSTALL_NO_OPEN=1` 仅供首次安装脚本测试；已有安装升级必须实际启动验证。`INSTALL_BACKGROUND=1` 用于无人值守验收，启动器以 `--background` 运行；必须同时显式指定临时 `FAMILY_HEALTH_DATA_DIR`。

## 启动与开机自启

Swift 提供 Dock 图标及屏幕顶部应用菜单“打开 / 退出 / 开机自动启动”。双击打开浏览器；再次打开同一应用只重开页面。服务按数据目录持有 `flock`，防止重复启动。退出会停止本应用服务。

开关由 `desktop_runtime.py` 管理。仅写当前用户 `~/Library/LaunchAgents/<bundle_id>.login.plist`，标签带本应用归属标记；同名非本应用文件拒绝覆盖。不操作已有其他登录项。注册时不需要管理员密码。测试必须用独立 `FAMILY_HEALTH_LAUNCH_LABEL`，验收结束关闭并核对 plist、launchctl 注册和进程均消失。

## 升级与失败回退

脚本升级先停自己的旧服务，再使用旧包 Python 调用 `app_upgrade.py prepare`，完成已校验的加密备份。尚未保存恢复密钥时拒绝升级。旧应用保存在 `.app.previous`。新包启动先迁移数据库，HTTP 就绪后安装脚本提交升级并删除旧副本。启动或迁移失败时恢复加密快照和旧应用；如停止或恢复失败，保留两版及数据，明确提示人工处理，避免让旧版打开不确定的数据。

直接拖拽 dmg 覆盖应用时，启动器也会在版本变化前创建加密备份并迁移；失败恢复数据。访达已覆盖的旧应用二进制无法由程序重新生成，因此已有档案升级统一使用安装脚本，并保留旧版安装包。每次版本变化都要改 brand.json 的版本号。

## 验证边界

本次机器可验证本机构建、签名完整性、挂载、安装、临时资料向导、重复打开、自启开关及清理。Intel 的 Python、依赖和 OCR 有对应架构产物，不能据此声称已在 Intel 实机验证。全新用户、首次钥匙串授权、首次防火墙提示和真实下载隔离拦截，需要户主在全新用户账户亲自验收；本期不创建用户或索要管理员密码。

局域网监听还受 macOS 传入连接控制影响。应用不会修改系统防火墙；监听后的 HTTP 自检失败时不会报告开启成功。请在系统设置中核对本应用的传入许可后重试，不能把端口存在当成手机可以访问的证明。

## 包内 cloudflared

Cloudflare 连接程序固定为 `2026.11.2`，版本和两个架构的上游校验值放在 `packaging/cloudflared.json`。构建器从 [Cloudflare 官方 Release](https://github.com/cloudflare/cloudflared/releases)下载 darwin arm64 和 amd64，先核对配置固定的官方资产 SHA-256，再解压并用 `lipo` 合成通用二进制，放入 `Contents/Resources/bin/cloudflared`，做 ad-hoc 签名。校验值取自官方 GitHub Release API 的 `assets[].digest`；该发布的正文 SHA 列表与实际资产不一致，因此不用正文中的旧摘要。维护者更新版本时应重新核对资产 API 摘要及下载内容，不能跳过校验。包内第三方声明记录 Apache-2.0 许可证及来源；只在构建时下载，用户运行不需要系统安装 cloudflared。

核对命令：`lipo -info dist/*.app/Contents/Resources/bin/cloudflared`，并对整个 app 做 `codesign --verify --deep --strict`。架构齐全不能代替 Intel 实机测试。外网连接仅使用该包内文件，独立配置目录与日志位于应用数据目录，不读写 `~/.cloudflared/`。

外网 LaunchAgent 与主程序的登录项标签独立，plist 不保存令牌；启动时由应用从钥匙串读取，通过环境变量传给 cloudflared。关闭和卸载只移除本应用所有的远程登录项。Mac 休眠或尚未登录时不可承诺可访问。账号令牌、真实手机 5G 和 Tailscale 的人工实测仍须单列。设置与教程见 [REMOTE_ACCESS](REMOTE_ACCESS.md)及 [手机外网教程](tutorials/08-phone-outside.md)。

0.3.3 起构建器一并复制 `docs/`，包含教程链接表、Markdown 和图片。Markdown 渲染依赖随两个架构的 Python 环境安装；发布前应运行锚点检查、离线访问控制测试并核对包内教程与仓库一致。

## 图标生成

图标源与生成说明见 [ICON_DESIGN](ICON_DESIGN.md)。应用的 `CFBundleIconFile` 为 `AppIcon`；打包器复制 `packaging/icons/AppIcon.icns`，DMG 使用相同卷图标。修改推荐方案后重新运行生成脚本，再重建三种产物。离线排版规范见 [ARTICLE_DESIGN](ARTICLE_DESIGN.md)。
