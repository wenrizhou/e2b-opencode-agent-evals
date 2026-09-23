"""构建期验证 OpenHands 读取二进制附件时不会崩溃。"""

import asyncio
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

from binaryornot.check import is_binary
from docx import Document
from openhands.events.action import FileReadAction
from openhands.events.observation import ErrorObservation
from openhands.runtime.action_execution_server import ActionExecutor


async def main():
    root = Path(tempfile.mkdtemp(prefix='openhands-file-check-'))
    document = root / 'sample.docx'
    fixture = Document()
    fixture.add_paragraph('Synthetic travel document for regression checks.')
    fixture.save(document)
    fixtures = {
        'ascii.txt': b'hello\n',
        'empty.txt': b'',
        'utf8.txt': '中文附件\n'.encode('utf-8'),
        'utf16.txt': '中文附件\n'.encode('utf-16'),
    }
    for name, content in fixtures.items():
        path = root / name
        path.write_bytes(content)
        if is_binary(str(path)):
            raise RuntimeError(f'文本文件被误识别为二进制: {name}')
    if not is_binary(str(document)):
        raise RuntimeError('DOCX 未被识别为二进制')
    # 读取二进制文件的分支只使用工作目录，无需启动模型或终端。
    executor = object.__new__(ActionExecutor)
    executor.bash_session = SimpleNamespace(cwd=str(root))
    observation = await executor.read(FileReadAction(path=str(document)))
    if not isinstance(observation, ErrorObservation):
        raise RuntimeError('DOCX 未返回预期的工具错误观察')
    if observation.content != 'ERROR_BINARY_FILE':
        raise RuntimeError(f'非预期的 DOCX 读取结果: {observation.content}')
    print(json.dumps({
        'check': 'openhands_binary_file_read',
        'ok': True,
        'text_files': len(fixtures),
        'docx_observation': observation.content,
    }))


if __name__ == '__main__':
    asyncio.run(main())
