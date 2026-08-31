#!/bin/sh
set -eu

VIEWER_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VIEWER_BIND=${VIEWER_BIND:-0.0.0.0}
VIEWER_PORT=${VIEWER_PORT:-8765}
SCAN_INTERVAL=${SCAN_INTERVAL:-5}
PYTHON_BIN=$(command -v python3 || true)
SYSTEMD_USER_ROOT=${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user
UNIT_PATH=${SYSTEMD_USER_ROOT}/trajectory-viewer.service
TEMPLATE_PATH=${VIEWER_ROOT}/deploy/trajectory-viewer.service.in

if [ -z "$PYTHON_BIN" ]; then
  echo "python3 未安装或不在 PATH 中" >&2
  exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
  echo "当前机器没有 systemctl，无法安装 systemd 用户服务" >&2
  exit 1
fi

escape_sed() {
  printf '%s' "$1" | sed 's/[&|]/\\&/g'
}

ROOT_ESCAPED=$(escape_sed "$VIEWER_ROOT")
PYTHON_ESCAPED=$(escape_sed "$PYTHON_BIN")
BIND_ESCAPED=$(escape_sed "$VIEWER_BIND")
PORT_ESCAPED=$(escape_sed "$VIEWER_PORT")
INTERVAL_ESCAPED=$(escape_sed "$SCAN_INTERVAL")

mkdir -p "$SYSTEMD_USER_ROOT"
sed \
  -e "s|@VIEWER_ROOT@|$ROOT_ESCAPED|g" \
  -e "s|@PYTHON_BIN@|$PYTHON_ESCAPED|g" \
  -e "s|@VIEWER_BIND@|$BIND_ESCAPED|g" \
  -e "s|@VIEWER_PORT@|$PORT_ESCAPED|g" \
  -e "s|@SCAN_INTERVAL@|$INTERVAL_ESCAPED|g" \
  "$TEMPLATE_PATH" > "$UNIT_PATH"

systemctl --user daemon-reload
systemctl --user enable --now trajectory-viewer.service

echo "Trajectory Viewer 已作为用户服务启动"
echo "访问地址: http://${VIEWER_BIND}:${VIEWER_PORT}"
echo "查看状态: systemctl --user status trajectory-viewer.service"
echo "查看日志: journalctl --user -u trajectory-viewer.service -f"
echo ""
echo "如需退出 SSH 后以及机器重启后仍自动运行，请确认管理员已为当前用户启用 linger："
echo "  loginctl enable-linger ${USER}"
