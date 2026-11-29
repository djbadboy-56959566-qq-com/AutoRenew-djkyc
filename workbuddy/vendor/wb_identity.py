"""wb_identity 轻量垫片 —— 仅为 wb_tasks 提供它实际用到的三个常量。

原模块（workbuddy2api-hub）依赖 wb_settings 等本地服务，云端跑不了；
这里按原值照抄（来源：wb_identity.py 2026-11 版）。
"""
CN_CHAT_BASE = "https://copilot.tencent.com"
DESKTOP_VERSION_CN = "5.11.3"
DESKTOP_CLI_CN = "2.176.0"
DESKTOP_UA_CN = (
    f"WorkBuddy/{DESKTOP_VERSION_CN} WorkBuddy/{DESKTOP_VERSION_CN} CLI/{DESKTOP_CLI_CN}"
)
