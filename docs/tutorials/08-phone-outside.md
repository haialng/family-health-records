<a id="outside"></a>
# 手机在外面使用：5G、别人家的 Wi-Fi 都能打开

> [!NOTE]
> 这篇做完：家里的 Mac 设置好后，手机离开家也能打开档案和上传报告。第一次留出约 30—60 分钟，注册账号和等域名生效的时间另算；准备 Mac、手机和一份虚构资料，Mac 接通电源并保持联网。

## 先选一种方式

| 方式 | 手机需要什么 | Mac 需要什么 |
| --- | --- | --- |
| Cloudflare | 浏览器 | Cloudflare 账号和可接入它的域名 |
| Tailscale | 安装并连接 Tailscale，与 Mac 登录同一账号 | 安装并连接 Tailscale，不需要域名 |
| 云盘收件箱 | 手机云盘 | 能接收资料，但不能靠它直接浏览家中档案 |

想让手机只用浏览器，往下按 Cloudflare 的步骤做。家里已经用 Tailscale，就跳到 [Tailscale](#tailscale)；只想把照片送回家，看 [云盘收件箱](04-cloud-inbox.md)。

> [!TIP]
> Cloudflare 会接触经它转交的浏览和上传内容，开启前要接受这个数据去向。外网功能默认关闭，两种方式都需要 Mac 开机并保持唤醒。

## 准备 Cloudflare 账号

1. 打开 [Cloudflare 官网](https://www.cloudflare.com/)，从[注册入口](https://dash.cloudflare.com/sign-up)建立自己的账号，按要求完成邮箱验证或验证码。后面添加域名时选「Free」免费计划，不需要为本教程购买套餐。

    ![Cloudflare 公开首页](images/cloudflare-home-public.png)

    注册完成页截图待补（需登录后截取）：`cloudflare-account-ready.png`，只展示空白后台，遮住账号资料。

<a id="free-domain"></a>
## 没有域名，先申请一个

域名就是给家里档案取的网上地址。已有可用域名，直接去 [接入 Cloudflare](#nameservers)；没有的话，下面两家选一家。免费名称可能暂停申请或被收回，申请时记下到期日，之后要自己续期。

### DNSHE

1. 打开 [DNSHE 官网](https://www.dnshe.com/)，注册并完成自己的账号验证，然后进入「免费域名」搜索想要的名字。

    ![DNSHE 公开首页](images/dnshe-home-public.png)

    截图待补（需登录后截取）：搜索页 `dnshe-free-domain-search.png`。

2. 只选页面明确显示免费的项目，核对名称和费用后注册，记下到期日。官方列出 `us.ci`、`cc.cd`、`de5.net` 和 `ccwu.cc`，具体能申请哪个，要看当时页面。[官方后缀说明](https://github.com/dnshe/DNSHE-FreeDomains)。

    截图待补（需登录后截取）：注册确认 `dnshe-free-domain-confirm.png`；到期日 `dnshe-domain-expiry.png`。

2026 年起的新免费注册默认有效 1 年，到期前 180 天可免费续期，别当成申请一次就不用再管。[DNSHE 官方公告](https://my.dnshe.com/announcements/6/DNSHE-Free-Domain-Registration-Duration-Adjustment-Notice-Introduction-of-an-Annual-Registration-System.html)。

### DigitalPlat

1. 打开 [DigitalPlat Domains](https://domain.digitalplat.org/)，点「Register a domain」，完成自己的注册和验证。

    ![DigitalPlat 公开首页的注册入口](images/digitalplat-home-public.png)

2. 选择免费额度支持的名称，注册前核对费用和有效期，完成后记下到期日。要求付款就先停下，换其他免费名称、已有域名或 Tailscale，不必购买额外额度。

    截图待补（需登录后截取）：免费注册确认 `digitalplat-free-domain-confirm.png`；到期日 `digitalplat-domain-expiry.png`。

[官网](https://domain.digitalplat.org/)列出 `.qzz.io`、`.dpdns.org`、`.us.kg`、`.xx.kg` 和 `.qd.je`，免费额度只支持其中部分后缀。官方计划页写明到期前 120 天开放续期按钮，新注册的初始期限仍以确认页为准。[官方额度与续期说明](https://direct.digitalplat.org/buy-slot)。账号核验填写真实本人信息，需要授权的地方由本人决定。

<a id="nameservers"></a>
## 把域名交给 Cloudflare 管理

如果域名已用于网站或邮箱，先让熟悉它的人核对原有记录，改错会影响原来的服务。[Cloudflare 官方说明](https://developers.cloudflare.com/fundamentals/manage-domains/add-site/)中目前的菜单叫「Onboard a domain」，中文可能显示为接入域名。

1. 在 Cloudflare 的「Domains」点「Onboard a domain」，填刚取得的完整域名，先不加 `health.`，按页面继续并选「Free」。

    截图待补（需登录后截取）：接入域名 `cloudflare-add-domain.png`；域名与计划 `cloudflare-domain-plan.png`。

2. 复制分配给这个域名的两个「Nameservers」。回 DNSHE 或 DigitalPlat 的域名管理页，在「Nameservers」或「名称服务器」中换成这两个地址并保存。这里改的是名称服务器，不是在普通 DNS 记录表里另加两条同名记录。

    截图待补（需登录后截取）：Cloudflare 分配地址 `cloudflare-assigned-nameservers.png`；注册商保存页 `domain-nameservers-save.png`。

3. 回 Cloudflare 检查状态，等到显示「Active」或「有效」再往下做。一直没生效就稍后再查；若它不接受这个免费后缀，换支持的名称或改用 Tailscale。

    截图待补（需登录后截取）：`cloudflare-domain-active.png`。

<a id="api-token"></a>
## 取得应用需要的「API 令牌」

它相当于允许应用管理这个域名的专用通行证，只填应用专门的密码框，不要放进病历备注。

1. 在 Cloudflare 个人资料的「API Tokens」点「Create Token」，选自定义方式。名称可以写「家庭档案外网」，按下表添加权限，资源范围只选自己的目标账户和这一个域名，不选所有资源，也不改用「Global API Key」。

    | 类型 | 项目 | 权限 |
    | --- | --- | --- |
    | Account／账户 | Cloudflare Tunnel | Edit／编辑 |
    | Account／账户 | Account Settings | Read／读取 |
    | Zone／区域 | Zone | Read／读取 |
    | Zone／区域 | DNS | Edit／编辑 |

    同页截图待补（需登录后截取）：创建页 `cloudflare-create-api-token.png`；名称 `cloudflare-token-name.png`；权限 `cloudflare-token-permissions.png`；资源范围 `cloudflare-token-scope.png`。依据见 [隧道权限](https://developers.cloudflare.com/tunnel/get-started/)及[域名读取权限](https://developers.cloudflare.com/api/resources/zones/methods/list/)。

2. 确认创建后复制完整令牌，接着回 Mac 应用填写。它通常只显示一次，截图时必须遮住全文。

    截图待补（需登录后截取）：`cloudflare-token-created.png`。

## 回 Mac 开启 Cloudflare

1. 在「设置中心」的「手机在外面访问」点「去设置」，在「选择访问方式」选「Cloudflare 自动建立（推荐）」。「Cloudflare 公网网址」填完整地址，例如 `https://health.你的域名`，把令牌粘到「自动方式：API 令牌」，读完数据去向后点「保存并开启所选方式」。Mac 若询问钥匙串权限，由本人处理。令牌只保存在钥匙串里，保存后不会重新显示。

    ![在同一张表单选择方式、填网址和令牌，再保存](images/outside-settings.png)

    `health` 是给档案另起的名字，若已用于其他网站就换一个，应用不会覆盖原记录。首次设置向导里也有这张表单。

2. 保存后点「检查公网连接」。

    ![虚构已保存设置中的二维码、检查和配对控件；图中未连接外网](images/outside-ready.png)

    最近连通检查成功，再给手机配对；失败就按提示核对域名和权限，不要反复新建连接。

<a id="manual-token"></a>
## 已有手动方案的家庭

自动方式用不了，或原本就用手动方案时，再看这一节。Cloudflare 当前菜单是「Networking → Tunnels」，旧页面也可能在「Zero Trust → 网络 → 隧道」。[官方步骤](https://developers.cloudflare.com/tunnel/get-started/)。

1. 在应用选择「Cloudflare 手动令牌」，记下「手动隧道的公共主机名须指向」后面显示的整段地址。

    ![手动方式显示的目标地址要照自己 Mac 上的内容抄](images/outside-manual.png)

2. 在 Cloudflare 建一条新的「Cloudflared」远程管理隧道，从「Install and Run」中复制运行令牌本身。应用已经带有连接程序，网站给出的安装命令不用运行。

    截图待补（需登录后截取）：新建隧道 `cloudflare-manual-tunnel.png`；运行令牌 `cloudflare-manual-token.png`，令牌全文要遮住。

3. 在这条隧道的「Routes」添加「Published application」，选自己的域名和新子域名，服务类型选「HTTP」，目标照抄应用刚才显示的地址，点「Add route」保存。不要拿浏览器地址栏里管理员页面的地址当目标。

    截图待补（需登录后截取）：公共路由 `cloudflare-published-route.png`；服务目标 `cloudflare-route-service.png`。

4. 回应用填写「Cloudflare 公网网址」和「手动方式：隧道运行令牌」，点「保存并开启所选方式」，再按上一节检查公网连接。

## 手机配对，再用家人账号登录

1. 手机关掉 Wi-Fi，用流量扫描自己 Mac 当前显示的外网二维码。同时在 Mac 的「设备名称」填这台手机的称呼，点「生成外网一次性配对码」。码 30 分钟内有效，只能用一次，用过或过期就重新生成。

2. 手机打开「授权这台设备」后，在「设备配对码」填刚生成的码，点「授权设备」。

3. 接着用管理员给这位家人建立的账号登录，再上传一张虚构报告试试。配对只认设备，不能拿配对码当账号密码；还没账号先看 [家人账号](09-settings-center.md#family-accounts)。

    ![左：输入配对码授权设备；右：用家人账号登录](images/mobile-pair-login.png)

    左右分别是配对和登录表单。图为 Chrome 窄屏演示，使用临时家庭 Wi-Fi 连接采集；没有实测手机流量下的公网连接。配对码已遮挡，登录表单为空。

    能上传并回看这份虚构资料，再开始使用真实报告。登录名和密码输错太多次会暂时限制尝试，稍后再试。

Cloudflare 的 HTTPS 页面能请求相机权限，是否允许取决于手机浏览器和系统设置。图里的手机页面来自浏览器窄屏演示，并非 iOS 模拟器，也不能用图中已遮住的码连接自己的档案。

<a id="tailscale"></a>
## 不用域名：Tailscale

1. 从 [Tailscale 官方下载页](https://tailscale.com/download)安装 Mac 和手机版，两边登录同一账号并连接。Mac 引导中的网络扩展等授权，由本人决定，具体步骤见 [官方首次使用说明](https://tailscale.com/docs/how-to/quickstart)。

2. 回应用选「Tailscale」，点「保存并开启所选方式」。手机保持 Tailscale 连接，扫描当前二维码，按上一节完成配对和登录，再用流量试传虚构资料。

应用会检测 Tailscale 的安装和登录状态，并显示本机地址，不替你修改它。显示未安装、未登录、没有地址或「未实测」时，按提示处理，不能当作已经连通。这个方式用 HTTP，上传时点文件选择器调起系统拍照或相册，不能用网页里的连续取景相机。

<a id="home-server"></a>
## Mac 留在家里，怎样少出问题

Cloudflare 由应用自己的后台服务保持连接，Tailscale 方式还需要家庭健康档案主程序继续运行。下面先说应用里能做的事，系统睡眠和自动登录由本人决定，应用不会代改。

<a id="keep-awake"></a>
### 接通电源后防止休眠

1. 在应用勾选「接电源时防止休眠」，点「只保存防休眠设置」。

    ![接电防休眠可以单独保存，显示器仍可关闭](images/power-settings.png)

    状态应显示「生效中：接电源时防止系统休眠，显示器仍可关闭。」；如果提示正在用电池，接上电源后再看。这个开关不能让关机的 Mac 自动开机，也不保证合盖或手动睡眠后仍能访问。

2. 再到 Mac「系统设置」查看睡眠选项。笔记本一般在「电池 → 选项」，台式机找「能源」「能耗」或「节能」。台式机还可查看「断电后自动启动」，或「接入电源时启动」中的「断电后」；部分机型没有这一项，通常表示断电前已开机的 Mac 在来电后开机。

    ![能源中的防自动休眠选项，只查看未改动](images/mac-energy-options.png)

    ![台式 Mac 的接通电源启动选项，只查看未改动](images/mac-power-return.png)

    图中为英文系统示例，是否调整由本人决定。

「唤醒以供网络访问」不能保证从外面唤醒这款应用，断电恢复也要按自己的设备实际检查。[Apple 睡眠说明](https://support.apple.com/zh-cn/guide/mac-help/mchle41a6ccd/mac)、[电池选项](https://support.apple.com/zh-cn/guide/mac-help/mchlfc3b7879/27/mac/27)、[网络唤醒条件](https://support.apple.com/zh-cn/guide/mac-help/mh27905/mac)、[台式机能源说明](https://support.apple.com/zh-cn/guide/mac-help/mchlp1168/27/mac/27)、[Mac mini 说明](https://support.apple.com/zh-cn/guide/mac-mini/apd05a94454f/2026/mac/27)。

### 重启后，先登录这台 Mac

1. 在应用「应用与更新」查看「开机自动启动（登录这台 Mac 后）」。它要等原来的 macOS 用户登录后才启动，Cloudflare 的后台登录项也一样，Tailscale 还要保持自己的连接。

    ![开机自动启动实际是在用户登录后启动](images/desktop-settings.png)

2. 在「系统设置 → 用户与群组」看自动登录的现状，想好重启后是否需要家人登录一次。开启 FileVault（文件保险箱）时不能自动登录，关闭 FileVault 会降低电脑丢失时的数据保护；本教程不建议为省这一步关闭 FileVault，也不建议开启自动登录。

    ![用户与群组中的自动登录入口，只查看未改动](images/mac-login-options.png)

    ![文件保险箱状态与说明，只查看未改动](images/mac-filevault-status.png)

    [Apple 自动登录条件](https://support.apple.com/zh-cn/102316)、[FileVault 说明](https://support.apple.com/zh-cn/guide/mac-help/mh11785/mac)。

3. 备份和恢复密钥保存好后，找方便中断的时间做一次重启检查。登录原 macOS 用户后，先不手动打开应用，等网络恢复，再用手机流量打开地址看一份虚构档案。普通重启的这次检查不包括断电恢复，后者仍要另行安排。

## 打不开时先查哪儿

提示「子域名已占用」，就换个新名字，保留原网站和邮箱记录。

原地址突然失效，先到服务商查域名是否到期。换好域名后重新设置外网，二维码和主屏幕快捷入口也要更新，本机档案不用搬走；手动方式还要更新 Cloudflare 后台的公共主机名。

显示运行中但手机打不开，先唤醒 Mac，再点「检查公网连接」。域名有效且 Mac 联网仍失败，就换一个正常手机网络试传，不要关闭系统安全控制。刚重启时，先确认已经登录原 macOS 用户；网络还没恢复就稍等，提示缺少令牌或设置无效则修正后重新开启。

## 暂时不用或彻底关闭

1. 在本机设置点「关闭外网访问」。如果也想让 Mac 正常休眠，取消「接电源时防止休眠」，点「只保存防休眠设置」。这些按钮就在前面两张设置图里，不用另外找。

Cloudflare 会移除本应用自己的后台登录项；Tailscale 方式只关闭应用的访问，不退出 Tailscale。不再用的手机，在对应设备旁点「撤销」。

自动方式还可在关闭前勾选「同时删除应用建立的 Cloudflare 隧道和 DNS 记录」；手动方式自己回 Cloudflare 删除对应连接和公共主机名，先核对归属，别删其他服务。卸载应用不会注销 Cloudflare 或免费域名账号。

## 给懂电脑的人

手动路由目标照抄应用显示的 `http://127.0.0.1:端口`，不能用管理员页面端口代替。不运行 `cloudflared tunnel login`，也不运行网站给出的系统服务安装命令；应用使用包内程序，自己的设置与系统已有连接分开。

Cloudflare 向外发起连接，不需要打开传入端口或关闭防火墙。接电防休眠由应用自己的服务临时保持，显示器仍能关闭，关网页也不等于退出应用。

系统选项以这台 Mac 的实际显示为准。免费域名公开规则核对日期为 2026-11-30，即时可申请名称和注册有效期仍以注册确认页为准。重启后的登录、断电来电和真实 5G 使用都需亲自检查，本机页面能打开不能代替这些检查。
