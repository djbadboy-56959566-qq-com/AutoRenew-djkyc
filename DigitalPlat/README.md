# DigitalPlat 多账号域名自动续期

GitHub Actions 每周触发，SSH 到 Serv00 s13 执行脚本：API 查询到期，Cookie 调面板接口续期，并自动刷新 Cookie 保活，结果推送 Telegram / 微信。

## 为什么这样做

- 官方 API（`domain-api.digitalplat.org`）只能查询域名和到期日；它的续期接口不覆盖免费 operated 子域名，调用返回 `registered_domain_not_found`。
- GitHub 托管 runner 的 IP 打开 Dashboard 会被 Cloudflare 整页拦截，无法在 runner 上浏览器登录。
- Serv00 s13 出口 IP 可直达 Dashboard 和面板接口，所以续期在 s13 上用已登录 Cookie 完成，GitHub 只负责定时触发和通知。
- 免费续期窗口：到期前 **120 天**内。未进窗口的域名自动跳过。

## 工作流程

1. GitHub Actions 每周一北京时间 09:15 运行（也可手动触发）。
2. 工作流 SSH 到 s13，把最新 `DigitalPlat/dp_cookie_renew.py` 同步过去执行。
3. 脚本用 `DP_API_KEY` 查询 3 个账号的域名到期日。
4. 每周访问面板接口刷新 Cookie（Set-Cookie 轮换写回 s13 保活）。
5. 剩余 ≤120 天的域名，用 Cookie 调 `POST /_panel_api/api/domains/<domain>/renew`（`renewal_type: free, years: 1`，带 CSRF）。
6. 续期后用官方 API 复查到期日，变了才记为续期成功。
7. 结果写入 `renew_result.json`，工作流读回后发 Telegram / 微信通知。

## 使用方法

### 1. GitHub Secrets

仓库 Settings → Secrets and variables → Actions，配置：

| 变量名 | 说明 |
| :--- | :--- |
| `DP_API_KEY` | 3 个账号的 API Key，英文逗号分隔，顺序与邮箱一致 |
| `DP_ACCOUNT_EMAILS` | 3 个账号邮箱，英文逗号分隔 |
| `DP_S13_SSH_KEY` | GitHub SSH 到 s13 的专用私钥（公钥加到 s13 `~/.ssh/authorized_keys`） |
| `TG_BOT_TOKEN` / `TG_CHAT_ID` | Telegram 通知，选填 |
| `WX_PUSH_URL` / `WX_PUSH_TOKEN` | 微信通知，选填 |

### 2. 导出三个账号 Cookie（只需一次）

1. 电脑浏览器装 **Cookie-Editor 汉化版**：[下载 cookie-editor-v1.13.0.4.zip](https://github.com/djkyc/browser-plug-in/releases/download/cookie-editor-v1.13.0.4/cookie-editor-v1.13.0.4.zip)（[发布页](https://github.com/djkyc/browser-plug-in/releases/tag/cookie-editor-v1.13.0.4)），解压后在浏览器扩展页开启开发者模式，加载已解压的扩展程序。不要装商店里仿冒的同名扩展。
2. 三个账号分别用无痕窗口登录 `dashboard.digitalplat.org`。
3. 在已登录页面点 Cookie-Editor → Export → **Header String**，复制后存成 txt，文件名标清账号 1/2/3。
4. 导出的应包含 `remember_token`、`panel_session`、`panel_csrf_token`、`panel_device`。
5. 把三个文件放到 s13 对应位置，权限 600：

```text
~/.dp_cookies/account1.txt
~/.dp_cookies/account2.txt
~/.dp_cookies/account3.txt
```

注意：导出后不要点退出登录，退出会使 Cookie 失效。Cookie 不要发到公开渠道，不要提交进仓库。

### 3. 运行与验证

- 定时：每周一北京时间 09:15 自动运行。
- 手动：仓库 Actions → `DigitalPlat Auto Renew` → Run workflow。
- 看结果要看域名级明细（续期成功 / 跳过 / 失败数），不能只看工作流整体 success。
- 通知里每个账号会显示 Cookie 是否有效已刷新；失效时按上面步骤重新导出对应账号 Cookie。

## 当前状态（2026-12-14）

- 3 个账号 Cookie 已配置到 s13，手动运行验证：Cookie 全部有效并刷新，13 个域名全部跳过（无到期域名），0 失败。
- 真正的自动续期调用要等第一个域名进入 120 天窗口时验证。
- 旧的 `DigitalPlat/renew.py` 浏览器登录版已停用（GitHub runner 被 Cloudflare 拦截），保留仅作参考，工作流不再调用。

## 支持的运行环境

脚本是纯 Python 标准库（无第三方依赖），只要能跑 Python 3 并能 HTTPS 访问 DigitalPlat，就能跑：

| 环境 | 支持 | 说明 |
| :--- | :---: | :--- |
| Serv00 | ✅ 已验证 | 当前部署在 s13，出口 IP 不被 Cloudflare 拦截 |
| CT8 | ✅ 理论支持 | 同 Serv00，未实测；先手动跑一次确认面板接口不被拦 |
| VPS | ⚠️ 看 IP | 机房 IP 可能像 GitHub runner 一样被 Cloudflare 拦截，先测登录页和面板接口 |
| 本地 NAS | ✅ | Docker 或系统 Python 均可，家宽 IP 一般不被拦；可用 NAS 定时任务代替 GitHub 触发 |
| OpenWrt | ✅ | 需装 `python3` 及 ssl/urllib 相关包和 CA 证书，Cookie 目录放可写分区；家宽 IP 一般不被拦 |

换运行主机时：把脚本和 `~/.dp_cookies/account<N>.txt` 拷过去，设置 `DP_API_KEY`、`DP_ACCOUNT_EMAILS` 环境变量即可；继续用 GitHub 触发的话，还要改工作流里的 SSH 主机、用户和密钥。本地定时（cron / NAS 计划任务 / OpenWrt crontab）每周跑一次也可以，不依赖 GitHub。

先验证出口 IP 是否被拦：

```bash
curl -s -o /dev/null -w "%{http_code}\n" https://dashboard.digitalplat.org/auth/login
curl -s https://dashboard.digitalplat.org/_panel_api/api/domains
```

登录页返回 200、面板接口返回 401 JSON（未登录）就是通的；返回 Cloudflare 验证页就是 IP 被拦，换主机。
