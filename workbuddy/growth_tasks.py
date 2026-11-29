"""growth_tasks.py —— 成长任务推进器（云端版）

整合 workbuddy2api-hub 的 wb_tasks 事件上报引擎（vendor/ 内 vendored），
用明文凭据文件驱动：接任务、上报事件推进进度、领奖、活跃上报点亮连登、
夜猫子任务（自动判断 23:00-08:00 窗口）、连登兑换与抽奖。

用法:
    python growth_tasks.py <creds.json> [creds2.json ...]
输出:
    一段 JSON: {"result": "OK|PARTIAL|ERROR", "report": "...", "needs_attention": bool}
"""
import json
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import wb_tasks  # noqa: E402
import wb_identity  # noqa: E402

BILL_BASE = "https://www.codebuddy.cn"


class StubAccount:
    """最小账号对象：只实现 wb_tasks 实际访问的成员。"""

    def __init__(self, session, label=""):
        auth = session.get("auth") or {}
        acct = session.get("account") or {}
        self.access_token = auth.get("accessToken") or ""
        self.uid = acct.get("uid") or ""
        self.nickname = label or (self.uid[:8] if self.uid else "")
        self.realm = "cn"
        self.proxy = ""
        self.enterprise_id = None
        self.credits = {}
        self.logs = []

    def headers(self, purpose="chat"):
        return {
            "Accept": "application/json",
            "Authorization": "Bearer " + self.access_token,
            "Content-Type": "application/json",
            "X-User-Id": self.uid,
            "User-Agent": wb_identity.DESKTOP_UA_CN,
        }

    def chat_base_url(self):
        return wb_identity.CN_CHAT_BASE

    def is_enterprise(self):
        return False

    def fetch_credits(self):
        """积分余额：问 billing 汇总接口，字段拿不到就留 0（仅用于汇报展示）。"""
        try:
            req_url = BILL_BASE + "/billing/meter/get-user-resource-summary"
            import urllib.request
            req = urllib.request.Request(req_url, headers=self.headers("billing"))
            import vendor.wb_accounts as _acc
            with _acc.urlopen(req, timeout=15) as resp:
                d = json.loads(resp.read().decode("utf-8"))
            data = d.get("data") or d
            remain = None
            if isinstance(data, dict):
                for key in ("remain", "Remain", "remaining", "Remaining",
                            "CreditRemain", "creditRemain"):
                    if key in data:
                        remain = data[key]
                        break
            self.credits = {"remain": int(float(remain)) if remain is not None else 0}
        except Exception as e:
            self.logs.append("查积分余额失败: %s" % e)
            self.credits = {"remain": 0}


def report_activity(account):
    """对话活跃上报：点亮连登（= 原工具 Account.report_activity 的核心三步）。"""
    event = wb_tasks.build_event(account, "chat")
    if not wb_tasks.report_events(account, [event]):
        return {"ok": False, "msg": "对话活跃上报被上游拒绝"}
    days = wb_tasks.fetch_streak_days(account)
    if days is None:
        return {"ok": True, "msg": "对话活跃上报成功（连登天数未知）"}
    if days <= 0:
        return {"ok": True, "msg": "对话活跃上报成功，但连登仍是 0 天（可能被上游静默丢弃）"}
    return {"ok": True, "msg": "对话活跃上报成功（连续打卡 %d 天）" % days}


def run_one(creds_path, label):
    with open(creds_path, encoding="utf-8") as f:
        session = json.load(f)
    account = StubAccount(session, label)
    logs = []
    ok = True

    # 1. 成长任务：接单 + 事件上报推进 + 领奖（一次性/活动任务全收）
    try:
        res = wb_tasks.run_growth_tasks(account, gap=1.0, claim=True)
        logs.extend(res.get("logs") or [])
        if res.get("ok") is False and res.get("msg"):
            logs.insert(0, "! " + res["msg"])
            ok = False
    except Exception as e:
        logs.append("! 成长任务执行异常: %s: %s" % (type(e).__name__, e))
        ok = False

    # 2. 对话活跃上报（连登来源）
    try:
        res = report_activity(account)
        logs.append(("✓ " if res["ok"] else "! ") + res["msg"])
        ok = ok and res["ok"]
    except Exception as e:
        logs.append("! 活跃上报异常: %s" % e)
        ok = False

    # 3. 猫猫旅行（每日：派出/查状态/归来自动领奖）+ Buddy 盲盒（能量够就开）
    for name, fn in (("猫猫旅行", wb_tasks.do_cat_travel),
                     ("Buddy 盲盒", wb_tasks.do_buddy_open)):
        try:
            res = fn(account)
            logs.append(("✓ " if res.get("ok") else "! ") + (res.get("msg") or name))
        except Exception as e:
            logs.append("! %s异常: %s" % (name, e))

    # 4. 夜猫子任务（白天自动诚实跳过）
    try:
        res = wb_tasks.run_night_growth(account)
        logs.extend(res.get("logs") or [])
        if res.get("msg"):
            logs.append(res["msg"])
    except Exception as e:
        logs.append("! 夜猫子任务异常: %s" % e)

    # 5. 连登管家：补签 / 新手礼包 / 档位兑换 / 抽奖（幂等）
    try:
        res = wb_tasks.run_streak_bonus(account)
        logs.append(res.get("msg") or "连登管家完成")
    except Exception as e:
        logs.append("! 连登管家异常: %s" % e)

    report = "[%s] " % (account.nickname or account.uid[:8]) + "；".join(
        l for l in logs if l.strip()) if logs else "无日志输出"
    return {"ok": ok, "logs": logs, "report": report}


def main():
    paths = sys.argv[1:]
    if not paths:
        print(json.dumps({"result": "ERROR", "report": "未提供凭据文件",
                          "needs_attention": True}, ensure_ascii=False))
        return 2
    results = []
    for p in paths:
        label = os.path.splitext(os.path.basename(p))[0]
        label = label.replace("WB_CREDS_", "").replace("creds-", "")
        try:
            results.append(run_one(p, label))
        except Exception as e:
            results.append({"ok": False, "logs": [], "report": "[%s] 执行失败: %s" % (label, e)})

    all_ok = all(r["ok"] for r in results)
    reports = " | ".join(r["report"] for r in results)
    out = {
        "result": "OK" if all_ok else ("PARTIAL" if any(r["ok"] for r in results) else "ERROR"),
        "report": reports,
        "needs_attention": not all_ok,
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
