#!/usr/bin/env python
# encoding: utf-8
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from e2b import Sandbox

ROOT = Path("/user/guojianfeng/2026-project/0812-e2b-test/sandbox-image")
load_dotenv(ROOT / ".env")
load_dotenv(ROOT.parent / ".env", override=False)

SID = os.getenv("REUSE_SANDBOX_ID", "")  # 空则新建干净沙箱
API_KEY = os.getenv("E2B_API_KEY")
DOMAIN = os.getenv("E2B_DOMAIN")
PROXY = os.getenv("http_proxy") or os.getenv("HTTP_PROXY")
IMAGE = os.getenv("EVAL_IMAGE")
TEMPLATE = os.getenv("E2B_TEMPLATE", "sdt-51pop08c")
MODEL = os.getenv("EVAL_LLM_MODEL", "deepseek-v4-flash-0731")

kwargs = dict(api_key=API_KEY, timeout=3600)
if DOMAIN:
    kwargs["domain"] = DOMAIN
if PROXY:
    kwargs["proxy"] = PROXY

llm = {
    "EVAL_LLM_BASE_URL": os.getenv("EVAL_LLM_BASE_URL"),
    "EVAL_LLM_API_KEY": os.getenv("EVAL_LLM_API_KEY"),
    "OPENAI_API_KEY": os.getenv("EVAL_LLM_API_KEY"),
    "OPENCODE_CONFIG": "/opt/opencode/config/opencode.json",
    "OPENCODE_MODELS_PATH": "/opt/opencode/config/models.json",
    "OPENCODE_DISABLE_MODELS_FETCH": "1",
    "OPENCODE_DISABLE_AUTOUPDATE": "1",
    "OPENCODE_DISABLE_SHARE": "1",
    "OPENCODE_DISABLE_APP_PROXY": "1",
    "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
    "OPENCODE_DISABLE_LSP_DOWNLOAD": "1",
}
PATH = 'export PATH="/opt/opencode/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"'


def run(sbx, cmd, timeout=60, background=False, envs=None):
    return sbx.commands.run(
        f"{PATH}; {cmd}",
        user="root",
        envs=envs or {},
        timeout=timeout,
        background=background,
    )


def main():
    if SID:
        try:
            sbx = Sandbox.connect(SID, **kwargs)
            print("reused", SID)
        except Exception as e:
            print("reconnect fail", type(e).__name__, e)
            SID_local = ""
        else:
            SID_local = SID
    else:
        SID_local = ""

    if not SID_local:
        custom = {
            "image": IMAGE,
            "imageRegistryType": "enterprise",
            "command": ["/bin/sh", "-c"],
            "args": ["/opt/eval/start-services.sh"],
            "resources": {"cpu": "2", "memory": "4Gi"},
        }
        create_kwargs = dict(kwargs)
        create_kwargs.update(
            timeout=3600,
            template=TEMPLATE,
            allow_internet_access=True,
            metadata={"x-custom-config": json.dumps(custom)},
            envs={
                "PATH": "/opt/opencode/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                **{k: v for k, v in llm.items() if v},
            },
        )
        sbx = Sandbox.create(**create_kwargs)
        print("created", sbx.sandbox_id)

    cfg = (ROOT / "opencode.json").read_text()
    sbx.files.write("/opt/opencode/config/opencode.json", cfg)
    print("config synced, provider=openai")

    # 清掉可能卡住的旧会话 DB / 进程
    try:
        run(sbx, 'pkill -9 -f "[o]pencode" || true', timeout=20)
    except Exception:
        pass
    run(
        sbx,
        "rm -f /root/.local/share/opencode/opencode.db "
        "/root/.local/share/opencode/opencode.db-wal "
        "/root/.local/share/opencode/opencode.db-shm "
        "/tmp/oc3.out /tmp/oc3.log",
        timeout=20,
    )

    print("debug config:")
    print(run(sbx, "opencode debug config 2>&1 | head -n 60", timeout=120, envs=llm).stdout[:2000])

    base = os.getenv("EVAL_LLM_BASE_URL", "").rstrip("/")
    chat_ok = False
    for i in range(5):
        body = run(
            sbx,
            f"curl -sS -m 30 -X POST '{base}/chat/completions' "
            "-H 'Content-Type: application/json' "
            '-H "Authorization: Bearer $EVAL_LLM_API_KEY" '
            f"-d '{{\"model\":\"{MODEL}\",\"messages\":[{{\"role\":\"user\",\"content\":\"hi\"}}],\"stream\":false,\"max_tokens\":16}}'",
            timeout=60,
            envs=llm,
        ).stdout
        print(f"chat#{i+1}", (body or "")[:250])
        if body and '"choices"' in body and not body.strip().startswith('{"error"'):
            chat_ok = True
            break
        time.sleep(3)
    print("chat_ok", chat_ok)

    run(
        sbx,
        'mkdir -p /workspace/smoke; printf "def add(a,b):\\n    return a+b\\n" > /workspace/smoke/m.py; '
        "rm -f /workspace/smoke/test_m.py /tmp/oc3.out /tmp/oc3.log",
        timeout=20,
    )
    run(
        sbx,
        "cd /workspace/smoke && opencode run --print-logs --log-level INFO --format json "
        f"-m openai/{MODEL} --title smoke "
        '"Read m.py and create test_m.py with a unit test for add" > /tmp/oc3.out 2> /tmp/oc3.log',
        background=True,
        timeout=0,
        envs=llm,
    )

    for i in range(48):
        time.sleep(5)
        r = run(
            sbx,
            'ALIVE=$(pgrep -f "[o]pencode run" | wc -l); echo ALIVE=$ALIVE; '
            "test -s /workspace/smoke/test_m.py && echo HAS_FILE; "
            "wc -c /tmp/oc3.out /tmp/oc3.log; "
            'grep -E "created |stream |error|ERROR|llm|provider" /tmp/oc3.log | tail -n 8',
            timeout=30,
        )
        out = r.stdout or ""
        print(f"#{(i+1)*5}s", out[-1000:])
        if "HAS_FILE" in out:
            break
        if "ALIVE=0" in out and i > 4:
            break

    print("FINAL")
    print(
        run(
            sbx,
            "ls -la /workspace/smoke; echo ---; cat /workspace/smoke/test_m.py 2>&1 | head -40; "
            "echo ---; tail -n 80 /tmp/oc3.log; echo ---OUT---; tail -c 2000 /tmp/oc3.out",
            timeout=30,
        ).stdout[-5000:]
    )
    print("SANDBOX", sbx.sandbox_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
