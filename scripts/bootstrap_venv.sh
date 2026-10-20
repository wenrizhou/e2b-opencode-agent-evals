#!/usr/bin/env bash
# 一键重建宿主机 venv（项目根目录 .venv）。换开发机后直接重跑本脚本即可。
#
#   bash scripts/bootstrap_venv.sh                 # 默认用 /opt/conda/bin/python3.13
#   PYTHON=/usr/bin/python3.12 bash scripts/bootstrap_venv.sh   # 备选解释器
#
# 集群网络：必须走白名单代理；镜像只有清华/腾讯云/中科大可达，阿里云、华为云、bfsu、
# files.pythonhosted.org 的 TLS 会被掐断。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${VENV:-$ROOT/.venv}"
PYTHON="${PYTHON:-/opt/conda/bin/python3.13}"
INDEX="${PIP_INDEX:-https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple}"
export http_proxy="${http_proxy:-http://whitelist-proxy.cybertron.svc.cluster.local:7891}"
export https_proxy="${https_proxy:-$http_proxy}"

if [ ! -x "$PYTHON" ]; then echo "解释器不存在: $PYTHON（可用 PYTHON=... 指定）" >&2; exit 2; fi
echo "python  = $PYTHON ($("$PYTHON" --version 2>&1))"
echo "venv    = $VENV"
echo "index   = $INDEX"

if [ ! -x "$VENV/bin/python" ]; then "$PYTHON" -m venv "$VENV"; fi
"$VENV/bin/python" -m pip install -q --upgrade pip -i "$INDEX"
"$VENV/bin/python" -m pip install -i "$INDEX" -r "$ROOT/requirements-host.txt"

echo "---- 验收 ----"
PYTHONPATH="$ROOT/arena/vendor/arena_plugin" "$VENV/bin/python" - <<'PY'
import jax, arena_rank, numpy, pandas, pymysql, e2b, dotenv, yaml
from arena_plugin.engine import ArenaEngine
from arena_plugin.core.scheduler import ScheduleConfig
from arena_plugin.core.scoring import fit_bradley_terry
print("OK | jax", jax.__version__, "| numpy", numpy.__version__, "| pandas", pandas.__version__,
      "| balance_slots =", ScheduleConfig().balance_slots)
PY
echo "venv 就绪: $VENV/bin/python"
