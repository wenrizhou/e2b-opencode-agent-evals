#!/bin/sh
set -eu

SYSTEMD_USER_ROOT=${XDG_CONFIG_HOME:-${HOME}/.config}/systemd/user
UNIT_PATH=${SYSTEMD_USER_ROOT}/trajectory-viewer.service

systemctl --user disable --now trajectory-viewer.service 2>/dev/null || true
rm -f "$UNIT_PATH"
systemctl --user daemon-reload
echo "Trajectory Viewer 用户服务已移除；data/ 中的轨迹文件未被删除。"
