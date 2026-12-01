# 教程链接的单一来源

`docs/tutorials/links.json` 同时供应用和个人网站读取。文件是 UTF-8 JSON 对象：键为稳定设置标识，值为不带 `.md` 的教程名、`#`、显式小节锚点。

```json
{
  "outside.cloudflare_token": "08-phone-outside#api-token"
}
```

教程文件在 `docs/tutorials/08-phone-outside.md`，对应标题前一行必须写：

```html
<a id="api-token"></a>
```

文件名只用英文字母、数字、短横线；锚点以小写英文字母开始，之后只用小写英文、数字、短横线。一个文件内的同名显式锚点只出现一次。改中文标题不改锚点；重排内容时保留旧锚点，避免已发布按钮失效。不依赖网站或 Markdown 工具为中文标题生成的 id。

## 应用如何使用

模板调用 `tutorial_url('outside.cloudflare_token')`，应用读取链接表，不在按钮内写教程名或锚点。设置页和向导使用相同函数。`packaging/brand.json` 的 `tutorial_base_url` 当前留空；配置时填无查询、片段或账号信息的 HTTPS 目录地址。

有网站且未勾选「只用离线教程」时生成：

```text
https://教程网站/教程目录/08-phone-outside?v=当前应用版本#api-token
```

版本来自同一品牌配置。仅生成普通导航链接，用户点击后由浏览器打开；应用不主动探测网站。无网站或 `settings.tutorial_offline_only='1'` 时生成同源 `/tutorials/08-phone-outside#api-token`。网站暂不可达时用户可回设置中心打开离线偏好，不进行后台联网试探。

`/tutorials` 是离线目录，Markdown 经白名单渲染后由 `/tutorials/<教程名>` 提供。图片从同源 `/tutorials/images/<文件名>` 提供；两者都须已登录。教程引用的打包等说明仅按代码中的固定文档白名单映射到 `/tutorials/reference/<标识>`，同样校验登录，不接受任意文件路径。手机沿用已经配对并登录的局域网或外网入口，不把手机导航到 `127.0.0.1`。本机页面由回环入口提供；应用不因教程另开监听。教程页顶部明确显示「这是随应用附带的教程，可能比网站上的旧」。离线副本不加载外部图片、脚本或字体。

## 个站如何读取

个站任务应从同一仓库读取 `docs/tutorials/links.json` 和 `*.md`、`images/`，保留显式 `<a id="…"></a>`。每个文件提供同名无扩展名网页路径，如 `/08-phone-outside`；相对教程链接转换为网站对应页面，图片转换为站内资源。不要在个站再手抄一份设置键映射。`?v=` 参数可用于显示版本提示，不能据参数执行代码或把它拼入文件系统路径。

个站发布属于另一任务，本仓库没有配置或访问个人网站，也不负责实际发布。网址写回品牌配置后须重新打包，离线副本随客户端版本发布。

## 新增设置项时的三件事

1. 在教程文件的对应标题前写稳定显式锚点，再把设置键与目标加到 `links.json`；复用已有小节时也只引用这张表。
2. 给设置中心卡片、实际设置表单、相关向导和手机页面加 `tutorial_url(键)` 按钮，核对三种网址情况；设置中心状态继续只读本机配置。
3. 运行 `.venv/bin/python scripts/check_tutorial_links.py` 与 `.venv/bin/python -m pytest -q tests/test_tutorials.py`，再用临时虚构实例点击教程并检查小节定位及图片。教程截图改变时重跑 `scripts/capture_tutorials.py`，随后重建安装包。

检查脚本逐项验证目标教程存在且不是符号链接、显式锚点存在且唯一；同一检查也在 pytest 中执行。`tests/test_tutorials.py` 另外覆盖链接分支、登录、渲染、图片和路径越界。
