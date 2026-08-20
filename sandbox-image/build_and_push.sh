#!/usr/bin/env bash
# ============================================================
# 构建并推送评测沙箱镜像到腾讯云企业镜像仓库
# 在联网的构建机上执行
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

REGISTRY="modelbest.tencentcloudcr.com"
NAMESPACE="code-interpreter"          # 教程建议的命名空间，勿改
IMAGE_NAME="tigan-agent-eval-opencode"
VERSION="${1:-0.1.0}"                 # 用语义化版本，不要用 latest

FULL_IMAGE="${REGISTRY}/${NAMESPACE}/${IMAGE_NAME}:${VERSION}"

echo "==> 目标镜像: ${FULL_IMAGE}"
command -v docker >/dev/null 2>&1 || {
  echo "错误: 未找到 docker；请在联网的 Linux amd64 构建机上执行。" >&2
  exit 1
}

# ---- 1. 登录 ----
# 凭据见教程「编译镜像并推送」章节；建议改为从环境变量读取，不要硬编码进脚本
: "${TCR_USERNAME:?请先 export TCR_USERNAME}"
: "${TCR_PASSWORD:?请先 export TCR_PASSWORD}"
echo "${TCR_PASSWORD}" | docker login "${REGISTRY}" --username "${TCR_USERNAME}" --password-stdin

# ---- 2. 构建（必须 amd64）----
docker build \
  --platform=linux/amd64 \
  --build-arg OPENCODE_VERSION="${OPENCODE_VERSION:-1.18.16}" \
  --build-arg OPENCODE_ASSET="${OPENCODE_ASSET:-opencode-linux-x64-baseline.tar.gz}" \
  -t "${FULL_IMAGE}" .

# ---- 3. 构建后自检：断网跑一遍，确认镜像里没有残留的外网依赖 ----
echo "==> 断网自检（--network none）"
docker run --rm --network none "${FULL_IMAGE}" /bin/sh -c '
  set -e
  echo "-- opencode 版本"
  opencode --version
  echo "-- opencode 配置可解析"
  EVAL_LLM_BASE_URL=http://127.0.0.1:9/v1 EVAL_LLM_API_KEY=offline-check \
    opencode debug config >/tmp/opencode-config.json
  grep -q "internal/candidate" /tmp/opencode-config.json && echo "config OK"
  echo "-- serve 命令存在"
  opencode serve --help >/dev/null && echo "serve CLI OK"
  echo "-- 本地模型目录存在性"
  test -s /opt/opencode/config/models.json && echo "models.json OK"
  echo "-- ripgrep 已内置（不需运行时下载）"
  rg --version
  echo "-- Python 交付物工具链"
  python -c "import pandas, docx, pptx, openpyxl, matplotlib; print(\"py libs OK\")"
  echo "ALL OFFLINE CHECKS PASSED"
'

# ---- 4. 推送 ----
docker push "${FULL_IMAGE}"

# ---- 5. 记录 digest 用于冻结 ----
DIGEST=$(docker inspect --format='{{index .RepoDigests 0}}' "${FULL_IMAGE}")
echo "==> 推送完成"
echo "==> 镜像 digest（写进评测 metadata 冻结清单）: ${DIGEST}"
echo "${DIGEST}" > "image-digest-${VERSION}.txt"

cat <<EOF

下一步（重要，别跳过）：
  镜像首次使用会超时，必须先做预热。按教程在 pingce 开发机上执行：
    cd /root/tencent_e2b/ags-cookbook/goscripts
    # 修改 config.toml 里的 namespace 为 ${NAMESPACE}
    go run cmd/precache/main.go

  预热完成后再跑 create_eval_sandbox.py 冒烟。
EOF
