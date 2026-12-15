#!/usr/bin/env python3
"""
Nuwax 女娲 每天自动登录领 1000 积分 — 多账号
机制（2026-12-11 实证）:
  租户配置 GET /api/tenant/config:
    enableDailyGiftCredit=1, dailyGiftCreditAmount=1000,
    openCaptcha=0, openImageCaptcha=0, authType=1(手机号)
  登录 POST /api/user/passwordLogin
    {"phoneOrEmail": "<11位手机号>", "password": "<明文密码>"}
    成功 code="0000", 登录态靠 HttpOnly Cookie `ticket` (7天),
    所以每个账号必须用独立 CookieJar, 不能共用 session。
  领奖励不是登录接口发的, 是登录后首次调
    GET /api/credit/summary 才发, 每账号每天只发一次,
    当天 23:59:59 过期, 活动积分, 金额 1000。
  核对: summary 的 totalCredit / activityCredit, 或
    GET /api/credit/flows 看当日流水。

账号来源(只用环境变量, 不写进代码/仓库):
  NUWAX_ACCOUNTS='[{"name":"djbadboy","phone":"138...","password":"..."},
                    {"name":"adjlevis","phone":"150...","password":"..."}]'
  或单账号: NUWAX_PHONE + NUWAX_PASSWORD (+ NUWAX_NAME 可选)
Cookie 模式(2026-12-15 起租户 openCaptcha=1, 密码登录被验证码挡住):
  浏览器手动登录后导出 ticket Cookie, 账号里带 "ticket" 字段即优先
  用 Cookie 调 summary 领积分, 不再走密码登录:
  NUWAX_ACCOUNTS='[{"name":"djbadboy","ticket":"..."},
                    {"name":"adjlevis","ticket":"..."}]'
  ticket 有效期 authExpire=10080 分钟(7天), 到期前需重新手动登录导出;
  ticket 是登录凭证, 只放 GitHub Secret / 本地环境变量, 绝不进仓库/日志。
密码绝不打印到日志, 手机号只显示前3+后4位。
只用标准库, GitHub Actions / NAS / Serv00 都能直接跑。
本脚本不发任何通知、不带消息样式: 只把结构化结果写到
nuwax_result.json, 通知文案(TG 用 HTML、微信用纯文本)全部在
.github/workflows/nuwax-daily.yml 的 "Send notification" 步骤里,
改推送样式只改工作流文件, 不用动这个脚本。
用法:
  python3 nuwax_daily.py            # 全部账号跑一遍
  python3 nuwax_daily.py --check-config   # 不登录, 只核对租户配置
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from http.cookiejar import CookieJar

# 结构化结果的输出路径, 工作流的通知步骤会读这个文件。
RESULT_PATH = os.getenv("NUWAX_RESULT_PATH", "nuwax_result.json")

BASE = "https://agent.nuwax.com"
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://agent.nuwax.com/more-page/my-subscriptions",
    "Origin": "https://agent.nuwax.com",
}


def mask(phone: str) -> str:
    p = str(phone or "")
    return p[:3] + "****" + p[-4:] if len(p) >= 7 else "****"


class Client:
    """一个账号一个独立 CookieJar。"""

    def __init__(self, ticket=""):
        self.ticket = (ticket or "").strip()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(CookieJar()))

    def req(self, method, path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        r = urllib.request.Request(BASE + path, data=body, method=method)
        for k, v in HEADERS.items():
            r.add_header(k, v)
        if self.ticket:
            r.add_header("Cookie", f"ticket={self.ticket}")
        with self.opener.open(r, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def login(self, phone, password):
        """先按原样登录, 失败再试 86 前缀(后端按手机号精确匹配, 无归一化)。"""
        for candidate in (phone, "86" + phone.lstrip("+")):
            if candidate == phone and candidate.startswith("86") and len(candidate) > 11:
                continue
            try:
                res = self.req("POST", "/api/user/passwordLogin",
                               {"phoneOrEmail": candidate, "password": password})
            except urllib.error.HTTPError as e:
                try:
                    res = json.loads(e.read().decode("utf-8", "replace"))
                except Exception:
                    res = {"code": str(e.code), "message": f"HTTP {e.code}"}
            if res.get("code") == "0000" and res.get("success") is not False:
                return True, candidate, res
            last = res
            if candidate != phone:
                break
            # 只有第一次失败才试 86 前缀; 第二次失败直接返回
            if len(str(phone)) != 11:
                break
        return False, phone, last


def load_accounts():
    raw = os.environ.get("NUWAX_ACCOUNTS", "").strip()
    if raw:
        accounts = json.loads(raw)
        if isinstance(accounts, dict):
            accounts = [accounts]
        return accounts
    phone = os.environ.get("NUWAX_PHONE", "").strip()
    password = os.environ.get("NUWAX_PASSWORD", "")
    if phone and password:
        return [{"name": os.environ.get("NUWAX_NAME", ""), "phone": phone,
                 "password": password}]
    return []


def run_account(acct, index):
    name = acct.get("name") or acct.get("phone", "")
    phone = str(acct.get("phone") or acct.get("phoneOrEmail") or "").strip()
    password = acct.get("password") or ""
    label = (f"{name}({mask(phone)})" if name and phone
             else name or mask(phone))
    base = {"index": index, "name": name, "phone": mask(phone) if phone else "",
            "status": "failed", "nickName": "", "totalCredit": None,
            "activityCredit": None, "dailyGiftCredit": None,
            "gifted_today": False, "error": ""}
    ticket = str(acct.get("ticket") or "").strip()
    if not ticket and (not phone or not password):
        base["error"] = "缺少 ticket, 也缺少手机号或密码, 跳过"
        print(f"[FAIL] {label}: {base['error']}")
        return base
    c = Client(ticket=ticket)
    if ticket:
        # Cookie 模式: 不走密码登录(验证码挡), 直接用 ticket 领积分;
        # ticket 是否还有效由下面 summary 的 code 判断。
        print(f"[INFO] {label}: 使用 ticket Cookie 模式")
    else:
        try:
            ok, used, res = c.login(phone, password)
        except Exception as e:
            base["error"] = f"登录请求失败: {e}"
            print(f"[FAIL] {label}: {base['error']}")
            return base
        if not ok:
            base["error"] = (f"登录失败 code={res.get('code')} "
                             f"message={res.get('message')}")
            print(f"[FAIL] {label}: {base['error']}")
            return base
    try:
        info = c.req("GET", "/api/user/getLoginInfo")
        base["nickName"] = (info.get("data") or {}).get("nickName") or \
            (info.get("data") or {}).get("userName") or ""
    except Exception:
        pass
    # 这一步就是领奖励的触发点: 每账号每天只发一次, 重复调不重复发
    try:
        s = c.req("GET", "/api/credit/summary")
        if str(s.get("code")) not in ("0000", "0", "None") and not s.get("data"):
            if str(s.get("code")) == "4011":
                base["error"] = ("ticket 已失效/未登录 (code=4011), "
                                 "需重新手动登录导出 ticket, 导出后不要退出登录")
            else:
                base["error"] = (f"查积分失败 code={s.get('code')} "
                                 f"message={str(s.get('message'))[:80]}")
            print(f"[FAIL] {label}: {base['error']}")
            return base
        d = s.get("data") or {}
        base["totalCredit"] = d.get("totalCredit")
        base["activityCredit"] = d.get("activityCredit")
        base["dailyGiftCredit"] = d.get("dailyGiftCredit")
    except Exception as e:
        base["error"] = f"登录成功但查积分失败: {e}"
        print(f"[FAIL] {label}: {base['error']}")
        return base
    # 查当日流水, 确认今天这 1000 是否到账
    try:
        f = c.req("GET", "/api/credit/flows?pageSize=20")
        today = date.today().isoformat()
        for item in (f.get("data") or {}).get("list", []) or \
                (f.get("data") if isinstance(f.get("data"), list) else []):
            txt = json.dumps(item, ensure_ascii=False)
            if today in txt and ("1000" in txt or "每日" in txt or "DGC" in txt):
                base["gifted_today"] = True
                break
    except Exception:
        pass
    base["status"] = "ok"
    who = f" 昵称={base['nickName']}" if base["nickName"] else ""
    print(f"[OK] {label}{who}: 登录成功, "
          f"总积分={base['totalCredit']} 活动积分={base['activityCredit']} "
          f"每日额度={base['dailyGiftCredit']}"
          f"{' 当日流水已见1000' if base['gifted_today'] else ' (流水未单独确认, 以总积分/活动积分为准)'}")
    return base


def write_result(result):
    """把结构化结果写文件, 供工作流的通知步骤读取。"""
    with open(RESULT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)


def check_config():
    c = Client()
    d = c.req("GET", "/api/tenant/config").get("data") or {}
    print("tenant:", d.get("siteName"), "version:", d.get("version"),
          "authType:", d.get("authType"),
          "openCaptcha:", d.get("openCaptcha"),
          "openImageCaptcha:", d.get("openImageCaptcha"),
          "enableDailyGiftCredit:", d.get("enableDailyGiftCredit"),
          "dailyGiftCreditAmount:", d.get("dailyGiftCreditAmount"))
    return d.get("enableDailyGiftCredit") == 1


def main():
    if "--check-config" in sys.argv:
        sys.exit(0 if check_config() else 1)
    try:
        accounts = load_accounts()
    except Exception as e:
        write_result({
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "status": "error",
            "summary": {"accounts": 0, "success": 0, "failed": 0},
            "accounts": [],
            "error": f"账号配置解析失败: {e}",
        })
        print(f"账号配置解析失败: {e}")
        sys.exit(1)
    if not accounts:
        write_result({
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "status": "error",
            "summary": {"accounts": 0, "success": 0, "failed": 0},
            "accounts": [],
            "error": "没有账号: 请设 NUWAX_ACCOUNTS(JSON 列表) 或 NUWAX_PHONE+NUWAX_PASSWORD",
        })
        print("没有账号: 请设 NUWAX_ACCOUNTS(JSON 列表) 或 NUWAX_PHONE+NUWAX_PASSWORD")
        sys.exit(2)
    print(f"共 {len(accounts)} 个账号, 开始逐个登录领每日 1000 积分")
    results = []
    for i, acct in enumerate(accounts, 1):
        results.append(run_account(acct, i))
        time.sleep(2)
    ok = sum(1 for r in results if r["status"] == "ok")
    summary = {"accounts": len(results), "success": ok,
               "failed": len(results) - ok}
    write_result({
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "status": "ok" if ok == len(results) else "partial",
        "summary": summary,
        "accounts": results,
    })
    print(f"完成: 成功 {ok}/{len(results)}")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
