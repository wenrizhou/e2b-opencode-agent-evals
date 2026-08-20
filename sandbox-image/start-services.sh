#!/bin/sh
# ============================================================
# 沙箱启动脚本
#
# 关键约束：e2b 的普通沙箱靠 /mnt/envd 提供控制通道，
# 它必须作为常驻前台进程存活；我们的服务只能后台起。
#
# 在 x-custom-config 里这样用：
#   "command": ["/bin/sh", "-c"],
#   "args": ["/opt/eval/start-services.sh"]
# ============================================================
set -e

LOG=/tmp/eval-services.log
echo "[start] $(date -Is)" > "$LOG"

# ---- 1. 离线搜索服务（HTTP，供 mcp_search.py 或 harness 直接调用）----
if [ -f /opt/eval/services/search_server.py ]; then
  nohup python /opt/eval/services/search_server.py \
    --corpus /workspace/.fixture/corpus \
    --port 8765 >> "$LOG" 2>&1 &
  echo "[start] search_server pid=$!" >> "$LOG"
fi

# ---- 2. opencode server 模式（供宿主侧用户模拟器驱动）----
# 端口经 e2b 暴露为 https://39527-<sandbox_id>.<domain>
if [ "${EVAL_OPENCODE_SERVE:-0}" = "1" ]; then
  nohup opencode serve --hostname 0.0.0.0 --port 39527 >> "$LOG" 2>&1 &
  echo "[start] opencode serve pid=$!" >> "$LOG"
fi

# ---- 3. envd 必须前台常驻，放最后 exec ----
echo "[start] exec envd" >> "$LOG"
exec /mnt/envd -port 49983
