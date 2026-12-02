# 使用教程

第一次用，先从安装开始，再完成首次设置。图里的家人和账号都是虚构的；手机图若标了 Chrome 窄屏，就是手机大小的网页示例；标为 iPhone 模拟器的配对页、空白登录表单和菜单入口是 iOS 实际画面。

1. [装好：安装家庭健康档案](01-install.md)——把应用装进 Mac，遇到首次打开拦截时知道去哪里处理。
2. [第一次设置](02-first-run.md)——建管理员账号，添加家人，先决定要不要用 AI。
3. [第一次设置：设置中心、家人账号和离线教程](09-settings-center.md)——补上跳过的设置，让家人有自己的登录名和密码。
4. [第一次设置：选择 AI 整理方式](05-ai.md)——看清报告文字会发给谁，再选择关闭、本机整理或云端整理。
5. [家里手机扫码使用](03-phone-at-home.md)——连同一个 Wi-Fi，配对后用手机上传报告。
6. [外面手机直接打开档案](08-phone-outside.md)——准备 Cloudflare 或 Tailscale，让手机流量下也能访问。
7. [外面手机把资料送到云盘收件箱](04-cloud-inbox.md)——先把报告送回家，等 Mac 导入后再核对归档。
8. [备份、恢复和换电脑](06-backup-restore.md)——另存恢复密钥，做好备份，需要时找回档案。
9. [升级和卸载](07-update-uninstall.md)——换新版本前先备份，卸载前分清是否留下资料。
10. [出问题了怎么办：导出诊断日志](10-diagnostics.md)——先预览，再把诊断包发到 GitHub Issues。

外部网站后台需要本人登录后补图，教程已标出文件名。安卓、手机云盘和需另外安装的客户端保留文字步骤，菜单以设备实际显示为准。补图清单保存在本次中文执行记录中。

## 给懂电脑的人：重新生成应用截图

在项目开发环境安装 Playwright 后运行：

```sh
.venv/bin/python -m pip install playwright
.venv/bin/python scripts/capture_tutorials.py --background --evidence-dir /绝对路径/本次执行记录
.venv/bin/python scripts/compose_mobile_tutorials.py
```

脚本用临时虚构家庭和独立浏览器打开实际网页，不调用 AI，不写钥匙串，不安装登录项，不读取真实档案。默认用本机 Google Chrome，也可传 `--browser /绝对路径/Chromium`。截图写入 `docs/tutorials/images/`，清单与核验结果写入指定执行记录目录；结束会清理自己的临时服务和资料。

手机网页图按 390×844 视口、2 倍像素截取，单张宽 780 像素，长页只截当前步骤且不超过约两屏。图片里不烧入说明条，来源和演示限制写在正文图注。`compose_mobile_tutorials.py` 用已裁好的原图重建三张并排图，保持比例、两张等高；真实 iOS 图需另行采集并裁去外部说明条。

截图里的地址、二维码和恢复密钥需要遮住，不能把真实病历换进公开教程。按钮的固定对应表见 [links.json](links.json)，维护说明见 [TUTORIAL_LINKS](../TUTORIAL_LINKS.md)。
