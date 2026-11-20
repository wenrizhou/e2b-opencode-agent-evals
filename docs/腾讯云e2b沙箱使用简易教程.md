# 腾讯云e2b沙箱使用简易教程

Agent场景需要大量使用沙箱来构建数据、评测、RL等。公司采买了腾讯云的e2b沙箱，相比于e2b sdk只需少量额外配置，大大减少了环境配置的工作量，提升了沙箱的稳定性、并发性，降低了需要环境隔离、文件隔离的agent沙箱的使用成本。

腾讯云沙箱平台[console\.cloud\.tencent\.com](https://console.cloud.tencent.com/ags/sandbox/sandbox?rid=8&sandboxId=sdt-51pop08c&tab=detail)权限找：@冯自成@杨随云

腾讯云agent 服务渠道 ：联系@杨小雷@腾讯（有wx 技术对接群）

# Hello world

## 安装配置

```Plain Text
# 安装依赖库
pip install e2b e2b-code-interpreter 'tencentcloud-sdk-python>=3.1.32'
# 配置环境变量，可以私信@pyx或@ysy来获取API_KEY
export E2B_API_KEY="ark_***"
export E2B_DOMAIN="ap-beijing.internal.tencentags.com"
export TENCENTCLOUD_SECRET_ID="***"
export TENCENTCLOUD_SECRET_KEY="***"
*# e2b rate limits related environment variables*
export MAX_CONCURRENT_SANDBOX_SETUP=8192
export E2B_MAX_CONNECTIONS=20000
export E2B_MAX_KEEPALIVE_CONNECTIONS=20000
export E2B_KEEPALIVE_EXPIRY=7200
```

如果是在cybertron上运行，需要添加代理

```Plain Text
export http_proxy=http://whitelist-proxy.cybertron.svc.cluster.local:7891
```

## Code interpreter沙箱

```Python
#!/usr/bin/env python
# encoding: utf-8
"""E2B Code Interpreter 同步测试：使用 e2b_code_interpreter 创建 sandbox → 执行 Python 代码 → kill"""

import os
import time
import traceback
from dotenv import load_dotenv
from e2b_code_interpreter import Sandbox

load_dotenv()


def main():
    sbx = None
    try:
        print("正在创建 sandbox ...")
        t0 = time.time()

        sbx = Sandbox.create(
            template="some template",  # 替换为你的模板名称
            api_key=os.getenv("E2B_API_KEY"),
            domain=os.getenv("E2B_DOMAIN"),
            proxy=os.getenv("http_proxy"),
            timeout=3600,
        )

        print(f"创建成功, sandbox_id={sbx}, 耗时={time.time() - t0:.2f}s")

        # 执行 Python 代码，流式获取输出
        python_code = """
import time
print("hello python")
time.sleep(2)
print("hello python after 2 sec")
"""
        print("\n执行 Python 代码...")
        result = sbx.run_code(
            python_code,
            on_stdout=lambda data: print(f"[stdout] {data}"),
            on_stderr=lambda data: print(f"[stderr] {data}"),
            timeout=600,
        )

        print(f"\n执行结果: {result}")

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
    finally:
        if sbx:
            print(f"\n正在 kill sandbox {sbx} ...")
            sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    main()
```

## 异步code interpreter沙箱

```Python
#!/usr/bin/env python
# encoding: utf-8
"""E2B Code Interpreter 异步测试：使用 e2b_code_interpreter 创建 async sandbox → 执行 Python 代码 → kill"""

import asyncio
import json
import os
import time
import traceback
from dotenv import load_dotenv
from e2b_code_interpreter import AsyncSandbox

load_dotenv()


async def main():
    sbx = None
    try:
        print("正在创建 async sandbox (1核1G) ...")
        t0 = time.time()

        sbx = await AsyncSandbox.create(
            template="some template",
            api_key=os.getenv("E2B_API_KEY"),
            domain=os.getenv("E2B_DOMAIN"),
            timeout=3600,
            proxy=os.getenv("http_proxy"),
            metadata={
                "x-custom-config": json.dumps({
                    "resources": {"cpu": "1", "memory": "1Gi"},
                })
            },
        )

        print(f"创建成功, sandbox_id={sbx}, 耗时={time.time() - t0:.2f}s")

        # 执行 Python 代码，流式获取输出
        python_code = """
import time
print("hello python")
time.sleep(2)
print("hello python after 2 sec")
"""
        print("\n执行 Python 代码...")
        result = await sbx.run_code(
            python_code,
            on_stdout=lambda data: print(f"[stdout] {data}"),
            on_stderr=lambda data: print(f"[stderr] {data}"),
            timeout=600,
        )

        print(f"\n执行结果: {result}")

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
    finally:
        if sbx:
            print(f"\n正在 kill sandbox {sbx} ...")
            await sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    asyncio.run(main())
```

## 普通沙箱

```Python
#!/usr/bin/env python
# encoding: utf-8
"""E2B 沙箱最小测试：创建 sandbox → 执行命令 → kill"""

import json
import os
import time
import traceback
from dotenv import load_dotenv
from e2b import Sandbox

load_dotenv()


def main():
    image = "modelbest.tencentcloudcr.com/all-hands-ai/runtime/oh_v0.59.0_jqx9rkkdtc8zrris_9yzpn5kns890pwg6:latest"

    sbx = None
    try:
        print(f"正在创建 sandbox (image={image}) ...")
        t0 = time.time()

        sbx = Sandbox.create(
            timeout=300,
            api_key=os.getenv("E2B_API_KEY"),
            template="some template",
            proxy=os.getenv("http_proxy"),
            metadata={
                "x-custom-config": json.dumps({
                    "image": image,
                    "imageRegistryType": "enterprise",
                    "command": ["/bin/sh", "-c"],
                    "args": ["/mnt/envd -port 49983"],
                    "resources": {"cpu": "1", "memory": "1Gi"},
                })
            },
        )

        print(f"创建成功, sandbox_id={sbx.sandbox_id}, 耗时={time.time() - t0:.2f}s")

        print("执行命令: echo hello")
        result = sbx.commands.run("echo hello", user="root")
        print(f"命令输出: stdout={result.stdout}, exit_code={result.exit_code}")

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
    finally:
        if sbx:
            print(f"正在 kill sandbox {sbx.sandbox_id} ...")
            sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    main()
```

## 异步沙箱

```Python
#!/usr/bin/env python
# encoding: utf-8
"""E2B 沙箱异步测试：async 创建 sandbox → 执行命令 → kill"""

import asyncio
import json
import os
import time
import traceback
from dotenv import load_dotenv
from e2b import AsyncSandbox

load_dotenv()


async def main():
    image = "modelbest.tencentcloudcr.com/all-hands-ai/runtime/oh_v0.59.0_jqx9rkkdtc8zrris_9yzpn5kns890pwg6:latest"
    
    sbx = None
    try:
        print(f"正在创建 async sandbox (image={image}) ...")
        t0 = time.time()
        
        sbx = await AsyncSandbox.create(
            timeout=300,
            api_key=os.getenv("E2B_API_KEY"),
            template="some template",
            proxy=os.getenv("http_proxy"),
            metadata={
                "x-custom-config": json.dumps({
                    "image": image,
                    "imageRegistryType": "enterprise",
                    "command": ["/bin/sh", "-c"],
                    "args": ["/mnt/envd -port 49983"],
                    "resources": {"cpu": "1", "memory": "1Gi"},
                })
            },
        )
        
        print(f"创建成功, sandbox_id={sbx.sandbox_id}, 耗时={time.time() - t0:.2f}s")

        print("执行命令: echo hello")
        result = await sbx.commands.run("echo hello", user="root")
        print(f"命令输出: stdout={result.stdout}, exit_code={result.exit_code}")

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
    finally:
        if sbx:
            print(f"正在 kill sandbox {sbx.sandbox_id} ...")
            await sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    asyncio.run(main())
```

# 典型使用场景

针对目前的几类场景如SWE、GDPVal、TIR等场景，使用方法如下：

## TIR 

TIR相对其他几个场景较为简单，只需要执行python代码，不涉及过于复杂的环境和文件隔离，使用默认的e2b code interpreter sdk即可满足需求。参考前面的“异步code interpreter沙箱”。

## GDPVal

GDPVal需要自定义镜像，需要提前准备一些装好jupyter和python以及相关依赖的镜像，并在启动命令中同时启动jupyter和envd。

```Python
import asyncio
import json
import os
import time
import traceback
from dotenv import load_dotenv
from e2b_code_interpreter import AsyncSandbox

load_dotenv()


async def main():
    sbx = None
    try:
        print("正在创建 async sandbox (1核1G) ...")
        t0 = time.time()

        image = "modelbest.tencentcloudcr.com/code-interpreter/gdpval-sandbox:latest"
        sbx = await AsyncSandbox.create(
            template="some template",
            api_key=os.getenv("E2B_API_KEY"),
            domain=os.getenv("E2B_DOMAIN"),
            timeout=3600,
            proxy=os.getenv("http_proxy"),
            #metadata={
            #    "x-custom-config": json.dumps({
            #        "image": image,
            #        "imageRegistryType": "enterprise",
            #        "command": ["/bin/sh", "-c"],
            #        "args": ["/mnt/envd -port 49983"],
            #        "resources": {"cpu": "1", "memory": "1Gi"},
            #    })
            #},
        )

        print(f"创建成功, sandbox_id={sbx}, 耗时={time.time() - t0:.2f}s")

        # 执行 Python 代码，流式获取输出
        python_code = """
import sympy
import svglib
import tabula
import textblob
print('all lib imported')
"""
        print("\n执行 Python 代码...")
        result = await sbx.run_code(
            python_code,
            on_stdout=lambda data: print(f"[stdout] {data}"),
            on_stderr=lambda data: print(f"[stderr] {data}"),
            timeout=600,
        )

        print(f"\n执行结果: {result}")

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
    finally:
        if sbx:
            print(f"\n正在 kill sandbox {sbx} ...")
            await sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    asyncio.run(main())
```

## SWE/terminal 

需要通过配置来指定使用的镜像。

```Python
#!/usr/bin/env python
# encoding: utf-8
"""E2B 沙箱最小测试：创建 sandbox → 执行命令 → kill"""

import json
import os
import time
import traceback
from dotenv import load_dotenv
from e2b import Sandbox

load_dotenv()


def main():
    image = "modelbest.tencentcloudcr.com/all-hands-ai/runtime/oh_v0.59.0_jqx9rkkdtc8zrris_9yzpn5kns890pwg6:latest"

    sbx = None
    try:
        print(f"正在创建 sandbox (image={image}) ...")
        t0 = time.time()

        sbx = Sandbox.create(
            timeout=300,
            api_key=os.getenv("E2B_API_KEY"),
            template="some template",
            proxy=os.getenv("http_proxy"),
            metadata={
                "x-custom-config": json.dumps({
                    "image": image,
                    "imageRegistryType": "enterprise",
                    "command": ["/bin/sh", "-c"],
                    "args": ["/mnt/envd -port 49983"],
                    "resources": {"cpu": "1", "memory": "1Gi"},
                })
            },
        )

        print(f"创建成功, sandbox_id={sbx.sandbox_id}, 耗时={time.time() - t0:.2f}s")

        print("执行命令: echo hello")
        result = sbx.commands.run("echo hello", user="root")
        print(f"命令输出: stdout={result.stdout}, exit_code={result.exit_code}")

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
    finally:
        if sbx:
            print(f"正在 kill sandbox {sbx.sandbox_id} ...")
            sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    main()
```

# 自定义镜像

## 自定义code interpreter镜像

1\. 准备dockerfile

以下是GDPVal的自定义镜像的例子\(thanks to mingwei\)，可以在dockerfile中安装相关的依赖项。

需要注意的是：

必须安装jupyter，并且不要修改/root/\.jupyter/start\-up\.sh相关的内容，在启动时需要。

不要修改创建user用户的部分，e2b需要。

```Markdown
# Full E2B-equivalent template for GDPval
# Python 3.11 + Jupyter kernel + code-interpreter server (stateful execution)
# Mirrors build_e2b_template.py logic

FROM --platform=linux/amd64 python:3.11-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=100 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MPLBACKEND=Agg \
    JUPYTER_CONFIG_PATH=/root/.jupyter \
    IPYTHON_CONFIG_PATH=/root/.ipython \
    SERVER_PATH=/root/.server

WORKDIR /root

# ========================================
# System dependencies
# ========================================
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git wget ffmpeg jq sudo \
    libavformat-dev libavcodec-dev libavdevice-dev libavutil-dev \
    libavfilter-dev libswscale-dev libswresample-dev \
    libsndfile1 tesseract-ocr poppler-utils \
    ghostscript default-jre graphviz libgraphviz-dev libzbar0 \
    libcairo2 libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
    libffi-dev libxml2 libxslt1.1 libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 \
    fonts-dejavu-core fonts-noto-cjk xfonts-75dpi xfonts-base \
    libreoffice-core libreoffice-writer libreoffice-calc libreoffice-impress \
    build-essential cmake pkg-config libgeos-dev \
    libopenblas-dev liblapack-dev libjpeg-dev zlib1g-dev \
    fontconfig libfreetype6 libjpeg62-turbo libpng16-16 libx11-6 libxcb1 \
    && rm -rf /var/lib/apt/lists/*

# wkhtmltopdf (needs libssl1.1 on bookworm)
RUN wget -q http://security.debian.org/debian-security/pool/updates/main/o/openssl/libssl1.1_1.1.1w-0+deb11u5_amd64.deb -O /tmp/libssl1.1.deb \
    && dpkg -i /tmp/libssl1.1.deb && rm /tmp/libssl1.1.deb \
    && wget -q https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6.1-2/wkhtmltox_0.12.6.1-2.bullseye_amd64.deb -O /tmp/wkhtmltox.deb \
    && dpkg -i /tmp/wkhtmltox.deb && rm /tmp/wkhtmltox.deb

RUN pip install --upgrade pip "setuptools<71" wheel

# PyTorch CPU wheels
RUN pip config set global.index-url https://pypi.org/simple \
    && pip config set global.extra-index-url https://download.pytorch.org/whl/cpu

# ========================================
# Jupyter + IPython kernel
# ========================================
COPY jupyter_config/jupyter-requirements.txt /tmp/jupyter-requirements.txt
RUN pip install -r /tmp/jupyter-requirements.txt \
    && ipython kernel install --name 'python3' --user

# Node.js + JavaScript kernel (required by E2B server)
RUN curl -fsSL https://deb.nodesource.com/setup_20.x | bash - \
    && apt-get install -y nodejs \
    && npm install -g --unsafe-perm git+https://github.com/e2b-dev/ijavascript.git \
    && ijsinstall --install=global

# ========================================
# E2B code-interpreter server
# ========================================
RUN git clone --depth 1 https://github.com/e2b-dev/code-interpreter.git /tmp/code-interpreter \
    && cp -r /tmp/code-interpreter/template/server /root/.server \
    && rm -rf /tmp/code-interpreter

RUN python -m venv /root/.server/.venv
COPY jupyter_config/server-requirements.txt /root/.server/requirements.txt
RUN /root/.server/.venv/bin/pip install --no-cache-dir -r /root/.server/requirements.txt

# ========================================
# Jupyter configuration
# ========================================
RUN mkdir -p /root/.jupyter /root/.ipython/profile_default /root/.config/matplotlib
COPY jupyter_config/start-up.sh /root/.jupyter/start-up.sh
RUN chmod +x /root/.jupyter/start-up.sh
COPY jupyter_config/jupyter_server_config.py /root/.jupyter/jupyter_server_config.py
COPY jupyter_config/ipython_kernel_config.py /root/.ipython/profile_default/ipython_kernel_config.py
COPY jupyter_config/matplotlibrc /root/.config/matplotlib/.matplotlibrc

# ========================================
# Application requirements
# ========================================
WORKDIR /workspace
RUN mkdir -p deliverable_files

COPY docker-requirements.txt /tmp/docker-requirements.txt
RUN pip install -r /tmp/docker-requirements.txt

# ========================================
# Cleanup build tools
# ========================================
RUN apt-get purge -y build-essential cmake pkg-config libgraphviz-dev \
    libavformat-dev libavcodec-dev libavdevice-dev libavutil-dev \
    libavfilter-dev libswscale-dev libswresample-dev || true \
    && apt-get autoremove -y || true \
    && apt-get clean || true \
    && rm -rf /var/lib/apt/lists/* /root/.cache/pip /tmp/*

RUN chmod -R 777 /workspace

ARG USER=user
RUN useradd --shell /bin/bash --create-home $USER && \
    echo "${USER} ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers

EXPOSE 8888 49999 49983

CMD ["/root/.jupyter/start-up.sh"]
```

2. 编译镜像并推送

自定义镜像的命令空间建议设为code\-intepreter（建议不要修改）

```Plain Text
docker login modelbest.tencentcloudcr.com --username 100046455542 --password eyJhbGciOiJSUzI1NiIsImtpZCI6IlIyT1g6MkdUTTpFSVdaOk01NlY6Q002RDpYRUpOOjU3UE86TVU2VjpaTFlYOldEUE86WkI0VDo0UFlYIn0.eyJvd25lclVpbiI6IjEwMDAzMTAwMTIzMSIsIm9wZXJhdG9yVWluIjoiMTAwMDQ2NDU1NTQyIiwidG9rZW5JZCI6ImQ2ZjlscmZqbjcyc2VhanFnN2cwIiwiZXhwIjoyMDg3MzYyMDI5LCJuYmYiOjE3NzIwMDIwMjksImlhdCI6MTc3MjAwMjAyOX0.XRD77PrfPf6kt66ZXqxLknBLwakCCP0m0SllJKmMiDOTQ_wh61GJy1cx9ouqAd080anunAEkahshKAQJDQcB11yC_2lF4wIZ3IGZPFReKpQZYuhM0ecoy3gscE6ysMOemKj9uhBLHAUpgZISbOqXmLcdex_Q7RdKmCymbmIhawJwg1GR7jVLNYhB0A1e8AdhlRWN28ERjR449haJ06aSvMkF9tCjigDlQ8KsApYN3P1huS_4-2X2DbMTdf81tfk7EyKw4BtqeS9oG5uXZnHG1yIx8OQB-zyl_a8_XRdP9Pj1-FgutfH2dXdrX4hfbt0wtDSagUnef5ceFVAkO-j1vw
docker build . -t modelbest.tencentcloudcr.com/code-interpreter/gdpval-sandbox:latest
docker push modelbest.tencentcloudcr.com/code-interpreter/gdpval-sandbox:latest
```

## 自定义sandbox镜像

自定义sandbox镜像相对简单，只需要自定义好镜像，编译好之后推送到腾讯云即可。

```Plain Text
docker push modelbest.tencentcloudcr.com/***
```

# 其他

## 并发控制

每个沙箱最少要1CPU1G，大批量用于构建数据、评测、RL时，需要大量并发，为了保障稳定使用，供应商也需要为我们预留资源。各位可以估计一下当前大概的使用量（造数据\+评测\+RL），我们根据使用总量向腾讯要求准备足够的资源，当资源不足时，向供应商申请扩充资源。

## 镜像预热

1. 如果需要自定义镜像，镜像需要上传到tencent镜像服务上才可以使用。

2. 镜像上传之后，第一次使用时可能会超时，需要做预热。

```Plain Text
# 在pingce开发机上
cd /root/tencent_e2b/ags-cookbook/goscripts
# 然后修改一下config.toml里的namespace
go run cmd/precache/main.go
```

## 网络专线

在cybertron上访问e2b时，需要挂代理，当前cybertron上的代理并发较差，在并发量上千时容易出现大量http error。在并行集群，拉了一条网络专线，连接腾讯云e2b服务，可以支持更大网络并发。在连接e2b时不用再连接代理，在沙箱初始化时做适当修改，先创建沙箱，创建完成之后要再连接一次，创建时不用再传proxy参数。

```Python
try:
            self._sbx = await AsyncSandbox.create(**create_kwargs)
        except Exception as exc:
            _logger.error(f"AsyncSandbox.create failed: {exc!r}")
            print(f"[DEBUG] AsyncSandbox.create FAILED: {exc!r}")
            raise

        domain = os.getenv("E2B_DOMAIN")
        if domain:
            *# Instance-level connect() only resumes the sandbox; it does not rebuild*
            *# the envd client with the requested sandbox URL/domain override.*
            self._sbx = await AsyncSandbox.connect(
                self._sbx.sandbox_id,
                timeout=self.sandbox_timeout,
                api_key=self.api_key,
                domain=domain,
                sandbox_url=f"https://49983-{self._sbx.sandbox_id}.{domain}",
                *# proxy=self.proxy,*
            )
```

## 大批量沙箱

在RL训练中，经常需要每一步同时使用大量的沙箱。
e2b对每个不同的沙箱会设置一个单独的url来控制，而e2b后端是使用的http core，当沙箱数量巨大（比如超过64）时，大量的url解析会爆掉，导致大量的http error。

解决办法是使用ray actor来隔离大量的e2b沙箱访问，每个ray actor负责一部分的e2b沙箱。

## 沙箱连外网

有些使用场景需要连外网，需要对沙箱做专门配置，其中DNS的配置在网页端无法操作，请联系于是要个能用的template。

## 从e2b沙箱连接cybertron服务

参考于是的文档

[腾讯云沙箱访问Cybertron本地服务](https://modelbest.feishu.cn/wiki/NAsYwAVKwizWhpkJlVHcF1hcnYe)



