# 应用图标生成

2026-12-02，0.5.1 发布定稿。户主已选定一直使用的原版心形心电图标，默认方案为 `original`。A/B/C 留作备选，不再作为本次待选方案。该图标随 0.5.1 发布，A/B/C 仅作为源码中的备选方案。

## 保留原版图案

原件取自本仓库 `7cfba2b` 的 `static/app-icon-512.png`，SHA-1 为 `abfd409df9250be51a29edf76234495a538a17be`。随生成资源保存在 `packaging/icons/original/reference-512.png`，生成时不需要访问户主自用项目。

深绿底色为 `#175a47`，心形和心电线为 `#f2fff7`。脚本从原件的抗锯齿覆盖值恢复亚像素轮廓，使用 marching squares 和误差容限 0.32 px 的路径简化，输出三个闭合轮廓的 SVG。没有重新猜测心形曲线、改动线宽或加入图案内的渐变、高光。SVG 在 512 px 下渲染后，与原图逐像素比较；所有差异必须只出现在原边缘 1 px 邻域，颜色内部和背景必须完全一致。

网页 `app-icon-512.png` 直接保留原件字节，192 px、180 px apple-touch-icon 和 favicon 从同一原件等比缩小。它们均为无透明边的满版正方形，iOS 自行裁切圆角，手机上的图案和原版相同。`original/web.svg` 是这一图案可任意缩放的矢量版本，`web-rendered-512.png` 用于核对，不代替保留的原件。

macOS 使用同一 SVG 图案，在 1024 × 1024 画布中等比放入 824 × 824 主体，四边各留 100 px 透明空间；仅在外容器加圆角和轻微阴影，图案本身不变。这里是兼容 macOS 13 起的传统 `.icns`，并非 Icon Composer 的分层格式，也没有声称提供系统动态光效。[Apple 应用图标说明](https://developer.apple.com/design/human-interface-guidelines/app-icons)

## 重新生成

开发环境需已有 Pillow、Playwright 和本机 Chromium。生成过程离线，不下载图片或字体。

```sh
.venv/bin/python scripts/generate_icons.py
```

默认只生成 `original`，不改动 A/B/C。`--evidence-dir /tmp/icon-review` 可指定尺寸对比图和生成回执位置，`--chrome` 可指定 Chromium 路径。确需查看旧备选时，可用 `--variant A`、`B` 或 `C`，最后再运行一次默认命令恢复已定稿的原版。

脚本先写 SVG，由 Chromium 渲染 1024 px PNG，再用 Pillow Lanczos 生成 16、32、64、128、256、512 px。原版小尺寸保留完整图案，不像备选方案那样删减心电线。标准 `AppIcon.iconset` 含 16、32、128、256、512 的 1×/2×十个条目，再由系统 `iconutil` 打包。选中资源复制到 `packaging/icons/AppIcon.icns` 和 `selected.svg`。`manifest.json` 记录 `selected: original`、`pending_final_selection: false` 和生成资产 SHA-256。

`packaging/build_app.py` 使用已提交的资源，构建时不需要启动 Chrome。应用 `Contents/Resources/AppIcon.icns` 与 `Info.plist` 的 `CFBundleIconFile` 对应。DMG 使用相同 `.VolumeIcon.icns`；构建先创建临时可写镜像，挂载后设置该临时卷的 Custom Icon 标记，卸载后转为只读压缩镜像。没有既有 DMG 背景，本次也不新增背景。

## 许可证

| 内容 | 来源与许可 | 分发方式 |
| --- | --- | --- |
| 原版图案、派生 SVG/PNG/ICNS/ICO 和脚本 | 本项目原有资源及原创处理，沿用仓库 MIT License | 随应用和源码分发。 |
| A/B/C 备选 | 本项目原创几何图形，MIT License | 保留在源码中，不是默认图标。 |
| 对比图英文标签 | Pillow 内置 Aileron Regular 子集；[作者声明 No Rights Reserved](https://dotcolon.net/fonts/aileron/) | 仅输出文字像素，不附字体文件。 |
| Finder / DMG 实拍中的系统界面 | macOS 渲染，Apple 软件许可 | 仅作本地验收截图，不附系统字体或界面素材。 |
| Chromium、Playwright、Pillow | 各工具项目许可证 | 仅用于开发生成，不随安装包附带。 |

## 验证范围

16、32、128、512 px 并排图采用实际像素，不把小图放大。`iconutil` 反解核对十个条目与透明边；网页资产核对尺寸、满版背景与原版字节。原版另做真实 Finder 与只读 DMG 窗口截图，预览 `.app` 是独立空白原生进程，不启动业务、不读病历。截图和差异统计保存在本期执行记录的 `续办/icons/`。

Dock 位置读取在前轮被辅助功能权限拒绝，本轮没有修改权限或换途径绕过；本机也没有 Launchpad.app。这两类场景的尺寸图不能冒充实际截图。全部预览进程和临时挂载在采图后清理。
