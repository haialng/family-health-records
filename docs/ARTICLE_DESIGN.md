# 教程与说明文字排版

0.5.1 沿用个站已选定的 B「现代文档风」。Markdown 是 GitHub、应用离线页和个站共用的正文来源；本轮没有接入新的前端框架，也没有复制第三方主题源码。

## 阅读范围与样式

`static/documentation.css` 只在离线教程、首次设置向导、设置中心和设置页加载。教程正文桌面为 17px、行高 1.8，748px 外框扣除 100px 留白后约 38 个汉字。390px 窄屏为 16px、行高 1.8，内容按可用宽度排，不强行保持桌面字数。

段距 1em；H2 上方 2.5em、下方 1em，编号与左色条说明当前小节。H3 为 19px。操作步骤保留有序列表语义，用编号圆点与竖线串联。段落、步骤和原图均不裁剪内容。

说明文字使用同样的字号与行高，主动作、状态、详细原因和教程链接分开显示。向导进度以列表与 `aria-current="step"` 表示；仅调整展示，不改变保存、登录或跳过行为。

## Markdown 规则

每篇在 H1 标题之后、所有正文和表格之前放小结，使用 GitHub 原生提示块，保留原有收益、耗时和准备条件：

```markdown
> [!NOTE]
> 这篇做完：完成什么，大约几分钟。准备条件写在这里。
```

其他提示一一映射如下。`tutorials.py` 先解析 Markdown，再生成允许范围内的静态组件；所有链接、图片和 HTML 仍经过现有白名单清理。

| 源标记 | 离线显示 | 用途 |
| --- | --- | --- |
| `> [!NOTE]` | ⓘ 提示 | 操作补充；以「这篇做完」开头时显示小结 |
| `> [!TIP]` | ◇ 隐私说明 | 资料去向、备份或账号相关说明 |
| `> [!WARNING]` | ⚠ 注意 | 操作前应检查的风险或条件 |

步骤先说动作，再放图，最后放已有的结果核对句。嵌在步骤里的段落和图片使用 4 个空格缩进，兼容 Python Markdown 与 GitHub。渲染层也兼容旧稿的 3 格缩进，不改写显示文字。显式 `<a id="...">` 锚点和 `links.json` 既有映射不得更名。

图片使用原尺寸与宽高比，窄图只缩小、不放大；并排手机图维持已有合成图，居中显示，不拆分或拉伸。原有图片替代文字作为图注。表格仅在容器内横滚，表头有底色、偶数行有斑马纹；不会使整页横向溢出。按键可用 `<kbd>⌘</kbd>`。`static/tutorials.js` 为代码块添加复制按钮，Clipboard 无权限时选中原代码并提示手动复制；不发送或读取任何报告。

中英文空隙与标点压缩使用浏览器原生 `text-autospace`、`text-spacing-trim` 和字体的 `halt`，不支持时自然降级，不运行改写正文的脚本。深色模式跟随 `prefers-color-scheme`，不写系统设置或本机偏好。

## 参考与许可

本次直接复用 2026-11-30 个站调研中已核验的取舍：VitePress 与 Starlight 的标题和提示层次、GitHub Markdown CSS 的表格与代码块、Heti 的中文阅读节奏。这些项目均为 MIT 许可；本次 CSS、HTML 渲染与脚本为原创实现，没有打包其 CSS、JS 或字体。系统无衬线字体沿用应用现有字体栈，未分发字体文件。

- [VitePress](https://github.com/vuejs/vitepress)（MIT）
- [Starlight](https://github.com/withastro/starlight)（MIT）
- [GitHub Markdown CSS](https://github.com/sindresorhus/github-markdown-css)（MIT）
- [Heti](https://github.com/sivan/heti)（MIT）

验收时分别检查 1440px 与 390px 的 01、03、05 篇、设置中心和 AI 向导；另检查深色模式、步骤图片归属、代码复制、表格横滚与原有锚点。
