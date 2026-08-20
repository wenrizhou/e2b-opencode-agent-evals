# ============================================================
# Agent 多轮体感评测沙箱镜像
#   harness: OpenCode (版本冻结)
#   用途   : 腾讯云 e2b「普通沙箱」自定义镜像
#   要点   : 运行时无外网，所有资源在 build 阶段固化进镜像
# ============================================================
# Docker Hub 在部分办公网络会 TLS 超时，使用其 public ECR 官方镜像副本。
ARG BASE_IMAGE=public.ecr.aws/docker/library/python:3.11-slim-bookworm
FROM ${BASE_IMAGE}

# ---- 冻结版本：改这里等于换 harness，历史 run 需作废重跑 ----
ARG OPENCODE_VERSION=1.18.16
# baseline 可同时运行在支持/不支持 AVX2 的 amd64 宿主上，优先保证 e2b 兼容性。
ARG OPENCODE_ASSET=opencode-linux-x64-baseline.tar.gz

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg \
    LANG=C.UTF-8

# ============================================================
# 1. 系统依赖
#    ripgrep 必须用 apt 装 —— OpenCode 的文件搜索依赖它，
#    否则会在运行时联网下载，沙箱内断网直接失效
# ============================================================
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl wget git jq sudo procps \
      ripgrep \
      fonts-noto-cjk fonts-dejavu-core \
      libreoffice-core libreoffice-writer libreoffice-calc libreoffice-impress \
      poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# ============================================================
# 2. Python 交付物工具链（写文档/表格/图表的题目要用）
# ============================================================
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# ============================================================
# 3. OpenCode 本体（build 期联网下载，运行期不再需要网络）
# ============================================================
RUN mkdir -p /opt/opencode/bin /opt/opencode/config \
    && cd /tmp \
    && wget -q "https://github.com/anomalyco/opencode/releases/download/v${OPENCODE_VERSION}/${OPENCODE_ASSET}" \
    && sha256sum "${OPENCODE_ASSET}" > /opt/opencode/config/asset.sha256 \
    && mkdir -p /tmp/oc \
    && tar -xzf "${OPENCODE_ASSET}" -C /tmp/oc \
    && find /tmp/oc -name opencode -type f -exec cp {} /opt/opencode/bin/opencode \; \
    && chmod 755 /opt/opencode/bin/opencode \
    # e2b commands.run 常不继承 Dockerfile ENV PATH，故再落到 /usr/local/bin
    && ln -sf /opt/opencode/bin/opencode /usr/local/bin/opencode \
    && rm -rf /tmp/oc "/tmp/${OPENCODE_ASSET}" \
    && /opt/opencode/bin/opencode --version

# ============================================================
# 4. 【关键】模型目录离线化
#    本镜像只使用 opencode.json 中显式定义的内部 provider，不需要
#    公网 models.dev 目录。固化一个有效的空目录并禁止运行时拉取，
#    避免构建和运行阶段依赖 models.dev。
# ============================================================
RUN printf '{}\n' > /opt/opencode/config/models.json \
    && python -c "import json;d=json.load(open('/opt/opencode/config/models.json'));print('local model catalog ok, providers=',len(d))" \
    && sha256sum /opt/opencode/config/models.json >> /opt/opencode/config/asset.sha256

# ============================================================
# 5. OpenCode 运行时配置：全部断网开关 + 本地模型目录
# ============================================================
ENV PATH="/opt/opencode/bin:${PATH}" \
    OPENCODE_DISABLE_AUTOUPDATE=1 \
    OPENCODE_DISABLE_SHARE=1 \
    OPENCODE_DISABLE_APP_PROXY=1 \
    OPENCODE_DISABLE_DEFAULT_PLUGINS=1 \
    OPENCODE_DISABLE_LSP_DOWNLOAD=1 \
    OPENCODE_DISABLE_MODELS_FETCH=1 \
    OPENCODE_MODELS_PATH=/opt/opencode/config/models.json \
    OPENCODE_CONFIG=/opt/opencode/config/opencode.json

COPY opencode.json /opt/opencode/config/opencode.json

# ============================================================
# 6. 启动脚本
#    离线搜索 / mock MCP 尚未实现；实现后再 COPY services/。
# ============================================================
COPY start-services.sh /opt/eval/start-services.sh
RUN chmod +x /opt/eval/start-services.sh

# ============================================================
# 7. 工作区
# ============================================================
WORKDIR /workspace
RUN mkdir -p /workspace/deliverable_files && chmod -R 777 /workspace

# ============================================================
# 8. e2b 要求：必须存在 user 用户（照抄教程，勿改）
# ============================================================
ARG USER=user
RUN useradd --shell /bin/bash --create-home $USER \
    && echo "${USER} ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers

# 预热 opencode 的 XDG 目录，避免运行时首次写入报权限错
RUN mkdir -p /root/.config/opencode /root/.local/share/opencode /root/.cache/opencode \
    && mkdir -p /home/$USER/.config/opencode /home/$USER/.local/share/opencode /home/$USER/.cache/opencode \
    && chown -R $USER:$USER /home/$USER

# 49983 = envd（e2b 必需）；39527 = opencode serve（供宿主驱动）
EXPOSE 49983 39527

# 注意：普通沙箱模式下 CMD 会被 x-custom-config.args 覆盖，
# 此处仅作为本地 docker run 调试用
CMD ["/bin/sh", "-c", "sleep infinity"]
