# Nuwax 女娲 每天自动登录领 1000 积分（多账号）

每天北京时间 01:05 自动跑，两个账号各领 1000，当天过期。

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
| `NUWAX_ACCOUNTS` | 所有账号，一个 Secret 放全部，格式如下 |
| `NUWAX_TG_BOT_TOKEN` | Telegram 机器人 token（Nuwax 专用的，和别的任务区分开） |
| `NUWAX_TG_CHAT_ID` | Telegram 接收 ID（Nuwax 专用的） |
| `NUWAX_WX_PUSH_URL` | 微信推送地址 wxsend（Nuwax 专用的） |
| `NUWAX_WX_PUSH_TOKEN` | 微信推送 token（Nuwax 专用的） |

推送这 4 个 Secret 都带 `NUWAX_` 前缀，和仓库里别的任务（DigitalPlat、FurryBox 那些用的 `TG_BOT_TOKEN` / `WX_PUSH_URL`）区分开，改 Nuwax 的推送不影响别的任务。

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

- 如果哪天租户开了验证码（现在是关闭的），登录会失败，日志会显示，到时再补验证码流程。
- 每日 1000 当天过期，不用攒，领了当天用。
