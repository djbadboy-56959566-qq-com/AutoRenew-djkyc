# Nuwax 女娲 每天自动登录领 1000 积分（多账号）

每天北京时间早上 08:47 自动跑，两个账号各领 1000，当天过期。

## 机制（2026-12-11 实证，不是猜的）

- 租户配置 `GET /api/tenant/config`：`enableDailyGiftCredit=1`，`dailyGiftCreditAmount=1000`，`openCaptcha=0`，`openImageCaptcha=0`，`authType=1`（手机号）。
- 登录：`POST /api/user/passwordLogin`，`{"phoneOrEmail": "手机号", "password": "明文密码"}`，成功 `code="0000"`。前端不加密密码，只靠 HTTPS；登录态靠 HttpOnly Cookie `ticket`，所以每个账号必须独立会话。
- 领奖励：登录后首次调 `GET /api/credit/summary` 才发，每账号每天只发一次，当天 23:59:59 过期。订阅页上没有领取/签到按钮，打开订阅页就是因为它调了这个接口。
- 账号：djbadboy、adjlevis 两个，都是手机号+密码登录。昵称、系统生成的 `user179…` 用户名不是登录标识，优先用绑定手机号。

## 文件

- `Nuwax/nuwax_daily.py`：登录脚本，只写结果到 `Nuwax/nuwax_result.json`，不发通知
- `.github/workflows/nuwax-daily.yml`：每天跑，样式在工作流里，读结果再发 TG + 微信

## 设 Secrets

仓库 → Settings → Secrets and variables → Actions：

| Secret | 值 |
|---|---|
| `NUWAX_ACCOUNTS` | 所有账号，一个 Secret 放全部，格式如下（2026-12-11 已填好） |
| `TG_BOT_TOKEN` | 已有，Telegram 机器人 token（仓库里别的任务也在用，共用） |
| `TG_CHAT_ID` | 已有，你的 Telegram ID（共用） |
| `WX_PUSH_URL` | 已有，微信推送地址 wxsend（共用） |
| `WX_PUSH_TOKEN` | 已有，微信推送 token（共用） |

推送用仓库里已有的 `TG_BOT_TOKEN` / `TG_CHAT_ID` / `WX_PUSH_URL` / `WX_PUSH_TOKEN`，不用再加 Nuwax 专用的；账号变量 `NUWAX_ACCOUNTS` 是 Nuwax 专用的，和别的任务区分开。

`NUWAX_ACCOUNTS` 格式：

```json
[{"name":"djbadboy","phone":"138xxxxxxxx","password":"你的密码"},
 {"name":"adjlevis","phone":"150xxxxxxxx","password":"你的密码"}]
```

密码不要发到聊天里，直接贴进 Secrets。

## 测试

Actions 页点 Run workflow 手动跑一次，看日志：每个账号一行 `[OK] … 总积分=… 活动积分=…`，跑完 TG 和微信各收一条汇总。

## 消息推送（以前的样式）

脚本本身不发通知，只把结构化结果写到 `Nuwax/nuwax_result.json`；通知全在工作流的 `Send notification` 步骤里（`if: always()`，脚本失败也照常发报错）：

- TG 用 HTML：标题加粗、账号用 `<code>`、项目和运行记录是可点链接，`disable_web_page_preview=true`
- 微信用纯文本：一个 HTML 标签都没有，项目地址、运行记录单独放一行
- 内容：`✅ 成功 x · 🔴 失败 x · 共 x 个账号`，每个账号一行总积分 / 活动积分 / 每日 +1000，失败的写失败原因；手机号只显示前 3 + 后 4 位，密码绝不进消息

## 注意

- 2026-12-15 租户已开验证码（openCaptcha=1），密码登录被挡（code=0001）。现改 Cookie 模式：浏览器手动登录后用 Cookie-Editor 导出 `ticket`，Secret `NUWAX_ACCOUNTS` 改为 `[{"name":"djbadboy","ticket":"..."},{"name":"adjlevis","ticket":"..."}]`，脚本带 ticket 直接调 summary 领积分，不走密码登录。
- ticket 有效期 7 天（authExpire=10080 分钟），本轮约 2026-12-22 到期；到期前需重新手动登录导出两个账号 ticket 并更新 Secret，脚本日志会明确报“ticket 可能已过期”。ticket 只放 Secret，绝不进仓库/日志/聊天。
- 每日 1000 当天过期，不用攒，领了当天用。
