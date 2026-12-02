# 应用图标生成与选稿

2026-12-01，0.4.2。当前暂用 A，等待 Claude 选定；这份选择不代表已经获准发布。

| 方案 | 图形 | 取舍 |
| --- | --- | --- |
| A：家里的档案夹（推荐） | 屋顶形标签、奶白档案夹、绿色心形 | 家庭、健康和档案三个含义同时可见；16/32 px 去掉心电细线，保留清楚的轮廓。 |
| B：安心在家 | 奶白房屋、珊瑚红心形 | 家庭健康最直接，档案的含义较弱。 |
| C：家庭健康册 | 奶白底、绿色档案册、珊瑚红书签 | 更像长期保存的记录，浅色背景中边界较轻。 |

三套均为本项目原创 SVG 几何图形，没有使用图标库、生成式图片、网上下载素材或字体图形。大图采用少量渐变和轻阴影；图形位于 1024 × 1024 画布中央，外轮廓留 80 px 透明边距。这里提供的是兼容 macOS 13 起的传统 `.icns`；并非新的 Icon Composer 分层格式。现代规范更推荐分层图标和系统光效，因此不能把本次静态光影描述成系统会动态响应的 Liquid Glass 效果。[Apple 应用图标说明](https://developer.apple.com/design/human-interface-guidelines/app-icons)

## 重新生成

在开发虚拟环境安装 Pillow、Playwright，并准备本机 Chrome。现有截图开发环境已具备这些工具；图标生成和应用构建均不下载图片或字体。

```sh
.venv/bin/python scripts/generate_icons.py --variant A
```

选 B 或 C 时只需改 `--variant` 后重新执行；随后按 `docs/PACKAGING.md` 重新构建。`--chrome` 可指定本机 Chromium 可执行文件；`--evidence-dir` 可把对比图与生成记录放到执行记录目录。

脚本流程：

1. 写出 A、B、C 的 `source.svg` 和小尺寸 `small.svg`。
2. 由本机 Chromium 离线渲染 SVG 为透明 PNG，再用 Pillow 的 Lanczos 缩小。16/32 px 使用删去细节的小尺寸母版，避免细线挤在一起。
3. 为每套生成 16、32、64、128、256、512、1024 px，以及 Apple 标准 `AppIcon.iconset` 的 1×/2×十个条目；调用系统 `iconutil` 输出 `.icns`。
4. 将选中的 `.icns`、SVG 复制到 `packaging/icons/`，同步网页 192/512、180 px `apple-touch-icon.png`、16/32 px favicon PNG 和多尺寸 ICO。
5. 输出 16、32、128、512 px 并排图；图标按实际像素粘贴，小图没有放大冒充实际尺寸。`manifest.json` 保存所选方案与生成文件的 SHA-256。

`packaging/build_app.py` 使用已提交的生成资产，不要求打包时启动 Chrome。图标写入应用的 `Contents/Resources/AppIcon.icns`，`Info.plist` 的 `CFBundleIconFile` 指向它。

DMG 内放置 `.VolumeIcon.icns`。仅设置源目录的 Finder 标记会在建卷时丢失，所以构建先创建临时可写镜像，挂载后只给该临时卷设置 Custom Icon 标记，卸载后转换成只读压缩镜像。没有 DMG 窗口背景图，因此本次不新增背景素材。临时镜像不会写入用户 Dock、LaunchAgents 或系统设置。

## 许可证

| 内容 | 来源与许可 | 分发方式 |
| --- | --- | --- |
| SVG、PNG、ICNS、ICO 和生成脚本 | 本项目原创，随仓库 MIT License | 可以随应用和源码分发。 |
| 对比图英文标签 | Pillow 内置的 Aileron Regular 子集；[作者声明 No Rights Reserved](https://dotcolon.net/fonts/aileron/) | 只输出文字像素，不附带字体文件。 |
| Finder / DMG 实拍中的系统文字与界面 | macOS 系统渲染；Apple 软件许可 | 仅作为本地验收截图，不把系统字体或界面素材打入应用。 |
| Chromium / Playwright / Pillow | 各自项目许可证，只用于本机开发生成 | 不随安装包附带这些开发工具。 |

## 本次实际验证范围

三套 `.icns` 已经由 `iconutil` 反解，逐项核对尺寸和透明角；网页图标尺寸也逐项检查。临时 Finder 窗口实际显示三套 `.app` 图标，三个只读预览 DMG 分别实际显示对应方案，且每个卷都读回确认 Custom Icon 标记。

预览 `.app` 是独立的空白原生进程，仅用于系统显示图标，没有启动健康档案、读取病历或连接 AI。预览退出后不写入 Dock 固定项目。

本机是 macOS 27.2.1，已没有 `/System/Applications/Launchpad.app`；没有生成虚假的启动台截图。精确读取 Dock 图标位置时，系统拒绝了辅助功能访问；没有修改权限，也没有绕过拒绝，Dock 截图列为未完成。尺寸对比图不能替代这两种真实场景验收。
