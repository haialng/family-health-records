# 手机外网访问

外网访问默认关闭。在 Mac 本机的管理员设置页或首次向导中选择 Cloudflare 或 Tailscale。两种方式都要求 Mac 开机、联网、服务运行；Cloudflare 由独立后台服务连接，Tailscale 入口随主程序运行。休眠时不能访问。手机仍要先配对，再用家人账号登录。

## 数据经过哪里

| 方式 | 数据流向 | 手机需要什么 |
| --- | --- | --- |
| Cloudflare | 手机 HTTPS → Cloudflare 边缘 → 加密隧道 → 包内 cloudflared → 本机 127.0.0.1 的独立外网服务端口 → 档案数据库 | 浏览器、一次性配对码、家人账号 |
| Tailscale | 手机浏览器 HTTP → 两端的 Tailscale 加密网络 → Mac 的 Tailscale 地址 → 档案服务 | 安装并登录 Tailscale、配对码、家人账号 |

Cloudflare 是 HTTPS 的终止方，会处理经过代理的页面、上传文件和响应内容；这不是手机到 Mac 之间由本应用实现的端到端加密。原件和数据库仍保存在 Mac，不会把整个数据库同步到 Cloudflare。免费域名服务商提供地址和 NS 委派，不等于病历存储服务。Tailscale 协调设备连接，必要时中继加密流量；浏览器到本机监听端口仍为 HTTP，因此使用系统文件选择器拍照，不启用网页连续取景。

## Cloudflare 自动设置

应用使用远程管理的隧道（`config_src=cloudflare`），不使用本地账户证书。先由用户把可用域名接入自己的 Cloudflare 账户，状态须为有效，再创建 API 令牌。设置页的公网网址须填完整 `https://health.你的域名`，不能只填子域名。操作教程见 [手机在外面使用](tutorials/08-phone-outside.md)。

令牌权限按后台的「类型 → 项目 → 权限」选择：

| 类型 | 项目 | 权限 | 用途 |
| --- | --- | --- | --- |
| Account（账户） | Cloudflare Tunnel | Edit（编辑） | 查询、建立、配置和删除本应用的隧道，取得运行令牌 |
| Account（账户） | Account Settings | Read（读取） | 查询用户可用的账户 |
| Zone（区域） | Zone | Read（读取） | 查询域名、状态及所属账户 |
| Zone（区域） | DNS | Edit（编辑） | 查询、建立及删除本应用的 DNS 记录 |

账户资源只包含该域名所属账户；区域资源只包含该域名。不要选所有账户、所有域名或 Global API Key。Cloudflare 的 API 文档中 `Write` 对应后台的 `Edit`；界面语言变化时以权限含义核对。

自动流程先查询账户及域名，再检查完整子域名是否被占用，随后建立隧道、写入指向本机回环地址的 ingress 配置，末尾加 `http_status:404`，建立开启代理的 CNAME，最后取得隧道运行令牌。应用保存非秘密的账户、区域、隧道和 DNS 记录标识用于接续。重复点击会识别本应用的同一隧道，不用同名记录覆盖别人的服务；已有不属于本应用的 DNS 记录会停止并提示。

接口基础地址固定为 `https://api.cloudflare.com/client/v4`。对应接口：

- `GET /accounts`、`GET /zones`：账户和域名发现。
- `GET/POST /accounts/{account_id}/cfd_tunnel`：查询和建立隧道。
- `PUT /accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations`：写入远程路由配置。
- `GET /accounts/{account_id}/cfd_tunnel/{tunnel_id}/token`：取得运行令牌。
- `GET/POST /zones/{zone_id}/dns_records`：检查和建立 DNS。
- `DELETE` 对应的隧道及 DNS 记录接口：仅在用户选择同时删除、且确认归属时清理。

官方依据：[隧道建立、路由和 DNS](https://developers.cloudflare.com/tunnel/get-started/)、[账户查询](https://developers.cloudflare.com/api/resources/accounts/methods/list/)、[区域查询及 Zone Read 权限](https://developers.cloudflare.com/api/resources/zones/methods/list/)、[API 权限表](https://developers.cloudflare.com/fundamentals/api/reference/permissions/)。核对日期：2026-11-29。

## 手动隧道

用户也可在 Cloudflare 后台建立远程管理隧道及公共主机名，然后只把隧道运行令牌粘贴到应用。后台路由的服务地址必须与应用显示的独立回环地址和端口一致，不能指向管理员入口。手动模式没有管理 API 令牌，应用不能替用户删除云端隧道或 DNS；关闭后自行在后台删除。

## 令牌、进程与自启

API 令牌和隧道运行令牌分别存入 macOS 登录钥匙串，复用 `/usr/bin/security` 的输入流封装，按数据目录隔离。数据库只保存非秘密配置与资源标识；页面不回显已保存令牌。令牌不写入数据库、应用日志、LaunchAgent plist 或命令行参数。运行时从钥匙串读取运行令牌，使用子进程环境变量 `TUNNEL_TOKEN` 传给 cloudflared。

应用只使用 `.app/Contents/Resources/bin/cloudflared`，不查找系统 PATH 中的同名程序。独立配置目录为数据目录下的 `remote-access/`，启动显式指定配置位置、隔离子进程 HOME 并禁用自动更新。cloudflared 原始输出直接丢弃，只保存固定状态消息和运行 PID，避免第三方错误输出夹带令牌。不会读取、修改或迁移 `~/.cloudflared/`，也不控制其他 cloudflared 进程。

不用 `cloudflared tunnel login`，因为它会在默认目录写入账户级 `cert.pem`，权限范围和使用方式也不同于本应用所需的单条远程管理隧道。证书权限说明见 [Cloudflare 隧道权限](https://developers.cloudflare.com/tunnel/features/locally-managed-tunnels/tunnel-permissions/)。

开启 Cloudflare 后，应用创建有自身归属标记的独立用户级 LaunchAgent，标签为 `org.familyhealth.records.remote.<数据目录摘要前16位>`，与主程序登录项分开。当前用户登录后启动；钥匙串未解锁、网络不可用等情况会影响连接。关闭会停掉并移除本应用的远程登录项；卸载同样清理它。只关闭本机入口不会自动删除云端资源，自动模式可另选同时删除隧道和 DNS。应用不会接管归属不符的同名标签。

## 接电防休眠、登录与恢复

「接电源时防止休眠」在设置页和首次向导中默认关闭；选择 Cloudflare 或 Tailscale 时提示建议同时打开。电池供电时不启动防休眠，页面说明原因。允许显示器关闭，不代替合盖行为、关机恢复或系统级电源策略。

实现通过参数数组调用 `/usr/bin/caffeinate -s`，不经过 shell。本机 `man caffeinate` 已核对：`-s` 断言只在交流电源下有效；`-d` 才是阻止显示器睡眠，因此不加 `-d`。`-w PID` 可把断言生命周期限制到持有进程，持有进程退出后释放。只管理本应用创建的子进程，同一数据目录互斥，开关关闭、持有服务退出与卸载时回收；不按进程名批量结束其他 caffeinate。Cloudflare/手动隧道开启时由 `remote_runtime.py` worker 持有；外网关闭或使用 Tailscale 时由主程序持有，Tailscale 的监听本来就在主程序内。设置页显示生效状态或未生效的具体原因。

外网 LaunchAgent 使用 `KeepAlive={SuccessfulExit: false}`、`RunAtLoad=true` 和重启节流。本机 `man launchd.plist` 已核对：该条件仅对失败退出保持重启；成功退出码 0 不触发这一条件。缺令牌、无效配置等须用户处理的错误写固定状态并成功退出，避免反复拉起；修正后在设置页重新开启。cloudflared 意外退出等可恢复故障让 worker 失败退出，保留自动重启。刚登录时网络未就绪不作为固定配置错误：主程序本机监听不等待公网，cloudflared 在进程内重试连接，worker 不因暂时没连上公网而主动退出。运行进程仍不等于外网已连通。

两个登录项都在当前用户登录后运行，不能跨过登录界面或 FileVault 解锁。系统睡眠、网络唤醒、断电来电开机，以及自动登录与 FileVault 的取舍，由户主亲自决定和操作；应用不修改这些系统设置。真实重启、断电和手机流量恢复测试另行验收，步骤和 Apple 官方资料见 [把 Mac 当家里的服务器](tutorials/08-phone-outside.md#7-把-mac-当家里的服务器)。系统界面截图待补。

## 访问控制和状态

公网入口使用 `family_remote=True, secure=True`，仅绑定 127.0.0.1 的独立端口。HTTPS 设备与会话 Cookie 带 Secure；一次性配对码有有效期，配对后仍需账号密码。未配对设备只能进入配对流程，不能浏览档案、上传或登录账号。管理员可在 Mac 撤销设备。首次向导、本机设置及管理员敏感操作继续遵守原有本机与账号权限限制，不因代理请求看似来自回环地址而放宽。登录失败有频率限制。

设置页显示公网地址、二维码、cloudflared 运行状态及最近一次连通检查结果。只有开启或手动点击检查才请求公网地址，不定时向外探测病历。进程在运行不代表手机一定连得上；公网样本验收、户主账号设置与手机 5G 实测分别记录。

Cloudflare 隧道由 Mac 主动向外连接，不需要打开路由器端口或放行传入连接；请不要为它关闭防火墙。限制出站连接的网络仍可能阻断隧道。依据见 [隧道连接原理](https://developers.cloudflare.com/tunnel/concepts/)。

## Tailscale

应用只检测安装位置、登录状态及本机 Tailscale 地址，不代替用户安装或登录，不执行 `tailscale up`、`serve`、`funnel` 等修改配置的命令。选择并开启后，只额外监听本机实际拥有的 `100.64.0.0/10` 地址及 Tailscale 的 `fd7a:115c:a1e0::/48` IPv6 地址，不监听所有网卡，也不把任意 CGNAT 地址当作安装证明。配对、家人账号、撤销和来源校验沿用局域网规则。

手机和 Mac 都须加入同一 Tailscale 网络且策略允许互访。没有安装或无法读取有效状态时显示原因；没有真实 Tailscale 环境的开发验收标记「未实测」，不会拿替身测试当作实机通过。依据见 [Tailscale 安装步骤](https://tailscale.com/docs/how-to/quickstart)和 [IP 地址说明](https://tailscale.com/docs/concepts/ip-and-dns-addresses)。

免费域名的后缀、有效期和续期条件会变化，具体当前核对与风险放在 [第八篇教程](tutorials/08-phone-outside.md)。本应用不代注册账号、域名，不代处理验证码或购买项目。
