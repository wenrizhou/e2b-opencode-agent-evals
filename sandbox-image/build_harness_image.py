"""从本地 Harbor 固定提交构建多 harness 镜像，不推送 registry。"""

import argparse
import io
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from harness_runtime import HARBOR_COMMIT, HARNESS_VERSIONS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--harbor-repo', required=True, type=Path)
    parser.add_argument('--base-image', required=True)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--platform', default='linux/amd64')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    archive = subprocess.check_output(
        [
            'git',
            '-C',
            str(args.harbor_repo),
            'archive',
            HARBOR_COMMIT,
        ]
    )
    with tempfile.TemporaryDirectory(prefix='eval-harness-build-') as tmp:
        context = Path(tmp)
        source = context / 'harbor'
        source.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(source, filter='data')
        for name in (
            'Dockerfile.harbor',
            'harness_worker.py',
            'harness_runtime.py',
            'openhands_turn.py',
            'dsh_session.py',
            'prepare_harness_image.py',
            'check_openhands_files.py',
        ):
            shutil.copy2(root / name, context / name)
        subprocess.run(
            [
                'docker',
                'build',
                '--platform',
                args.platform,
                '--build-arg',
                f'BASE_IMAGE={args.base_image}',
                '-f',
                str(context / 'Dockerfile.harbor'),
                '-t',
                args.tag,
                str(context),
            ],
            check=True,
        )
    # 检查断网下可启动，实际工具调用与多轮语义由 E2B 冒烟任务验证。
    for name in HARNESS_VERSIONS.keys() - {'opencode'}:
        subprocess.run(
            [
                'docker',
                'run',
                '--rm',
                '--network=none',
                '--platform',
                args.platform,
                '--entrypoint',
                '/opt/harbor-venv/bin/python',
                args.tag,
                '/opt/eval/harness_worker.py',
                '--check',
                name,
            ],
            check=True,
        )


if __name__ == '__main__':
    main()
