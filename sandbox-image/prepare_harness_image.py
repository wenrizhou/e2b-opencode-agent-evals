"""构建时预热 tokenizer，并记录镜像实际安装的全部依赖。"""

import json
import os
import subprocess
from pathlib import Path

from harness_runtime import HARBOR_COMMIT, HARNESS_VERSIONS


def main():
    manifest = {
        'harbor_commit': HARBOR_COMMIT,
        'versions': HARNESS_VERSIONS,
        'adapter_version': 1,
        'openhands_tools': {
            'browsing': False,
            'jupyter': False,
            'mcp': False,
            'prompt_extensions': False,
            'llm_editor': False,
            'native_tool_calling': False,
        },
        'dependencies': {},
    }
    os.environ['TIKTOKEN_CACHE_DIR'] = '/opt/eval/tiktoken'
    for name in ('harbor', 'openhands', 'dsh'):
        python = f'/opt/{name}-venv/bin/python'
        packages = subprocess.check_output(
            [
                python,
                '-c',
                'import json; from importlib.metadata import distributions; '
                'print(json.dumps({d.metadata["Name"]: d.version '
                'for d in distributions()}))',
            ],
            text=True,
        )
        manifest['dependencies'][name] = json.loads(packages)
        if name != 'dsh':
            subprocess.run(
                [
                    python,
                    '-c',
                    'import tiktoken; '
                    '[tiktoken.get_encoding(n) '
                    'for n in ("cl100k_base", "o200k_base")]',
                ],
                check=True,
            )
    Path('/opt/eval/harness-manifest.json').write_text(
        json.dumps(manifest, indent=2) + '\n',
    )
    for name in HARNESS_VERSIONS.keys() - {'opencode'}:
        subprocess.run(
            [
                '/opt/harbor-venv/bin/python',
                '/opt/eval/harness_worker.py',
                '--check',
                name,
            ],
            check=True,
        )
    # 包导入也在 build 期检查，避免开始跑题才暴露遗漏依赖。
    subprocess.run(
        [
            '/opt/openhands-venv/bin/python',
            '-c',
            'from openhands.core.main import run_controller; '
            'from openhands.runtime.impl.local.local_runtime '
            'import LocalRuntime',
        ],
        check=True,
    )


if __name__ == '__main__':
    main()
