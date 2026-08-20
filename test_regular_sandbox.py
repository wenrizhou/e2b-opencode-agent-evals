#!/usr/bin/env python
# encoding: utf-8
"""E2B 普通沙箱测试：创建 sandbox → 执行命令 → kill

基于教程「普通沙箱」章节；补充 domain（腾讯云必需），
template 可通过环境变量 E2B_TEMPLATE / AGS_TEMPLATE 覆盖。
"""

import json
import os
import sys
import time
import traceback
from pathlib import Path

from dotenv import load_dotenv
from e2b import Sandbox

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

# 将结果同时写入文件，便于留存
LOG_PATH = ROOT / "regular_sandbox_result.log"


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, data):
        for s in self.streams:
            s.write(data)
            s.flush()

    def flush(self):
        for s in self.streams:
            s.flush()


def main():
    image = (
        "modelbest.tencentcloudcr.com/all-hands-ai/runtime/"
        "oh_v0.59.0_jqx9rkkdtc8zrris_9yzpn5kns890pwg6:latest"
    )
    # 教程占位 "some template"；优先用环境变量，其次试控制台链接中的工具 ID
    template = (
        os.getenv("E2B_TEMPLATE")
        or os.getenv("AGS_TEMPLATE")
        or "sdt-51pop08c"
    )
    api_key = os.getenv("E2B_API_KEY")
    domain = os.getenv("E2B_DOMAIN")

    print(f"E2B_DOMAIN={domain}")
    print(f"E2B_API_KEY set={bool(api_key)} prefix={(api_key or '')[:8]}...")
    print(f"template={template}")
    print(f"image={image}")

    sbx = None
    try:
        print(f"\n正在创建 sandbox (image={image}) ...")
        t0 = time.time()

        create_kwargs = dict(
            timeout=300,
            api_key=api_key,
            template=template,
            proxy=os.getenv("http_proxy") or None,
            # 腾讯云 API Key 为 ark_ 前缀，新版 e2b SDK 默认只认 e2b_，需关闭校验
            validate_api_key=False,
            metadata={
                "x-custom-config": json.dumps(
                    {
                        "image": image,
                        "imageRegistryType": "enterprise",
                        "command": ["/bin/sh", "-c"],
                        "args": ["/mnt/envd -port 49983"],
                        "resources": {"cpu": "1", "memory": "1Gi"},
                    }
                )
            },
        )
        if domain:
            create_kwargs["domain"] = domain

        sbx = Sandbox.create(**create_kwargs)

        print(
            f"创建成功, sandbox_id={sbx.sandbox_id}, "
            f"耗时={time.time() - t0:.2f}s"
        )

        print("执行命令: echo hello")
        result = sbx.commands.run("echo hello", user="root")
        print(f"命令输出: stdout={result.stdout!r}, exit_code={result.exit_code}")

        print("执行命令: uname -a")
        result2 = sbx.commands.run("uname -a", user="root")
        print(
            f"命令输出: stdout={result2.stdout!r}, exit_code={result2.exit_code}"
        )

        print("\n✅ 普通沙箱测试通过")
        return 0

    except Exception as e:
        print(traceback.format_exc())
        print(f"出错: {type(e).__name__}: {e}")
        return 1
    finally:
        if sbx:
            print(f"正在 kill sandbox {sbx.sandbox_id} ...")
            sbx.kill()
            print("已 kill")


if __name__ == "__main__":
    with open(LOG_PATH, "w", encoding="utf-8") as logf:
        sys.stdout = Tee(sys.__stdout__, logf)
        sys.stderr = Tee(sys.__stderr__, logf)
        code = main()
    sys.stdout = sys.__stdout__
    sys.stderr = sys.__stderr__
    print(f"\n日志已写入: {LOG_PATH}")
    sys.exit(code)
