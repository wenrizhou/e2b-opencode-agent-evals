"""OpenHands 0.56 原生持久化会话；每轮只投递本轮用户消息。"""

import asyncio
import json
import sys
from pathlib import Path

from openhands.agenthub.codeact_agent.codeact_agent import CodeActAgent
from openhands.core.config import parse_arguments, setup_config_from_args
from openhands.core.main import run_controller
from openhands.events.action import MessageAction


async def main():
    request = json.loads(Path(sys.argv[1]).read_text())
    sys.argv = [sys.argv[0]]
    config = setup_config_from_args(parse_arguments())
    # 上游固定加载 Jupyter；工具关闭时也关闭插件，避免无用内核阻塞启动。
    if not config.get_agent_config().enable_jupyter:
        CodeActAgent.sandbox_plugins = [
            plugin
            for plugin in CodeActAgent.sandbox_plugins
            if plugin.name != 'jupyter'
        ]
    # 使用调用方的稳定 sid，避免 CLI 用随机 jwt_secret 再次散列会话名。
    sid = request['session_id']
    if request['resume']:
        from openhands.controller.state.state import State
        from openhands.storage import get_file_store

        # 上游 create_controller 会吞掉恢复异常；这里先验证，禁止静默重开。
        State.restore_from_session(
            sid,
            get_file_store(config.file_store, config.file_store_path),
        )
    state = await run_controller(
        config=config,
        initial_user_action=MessageAction(content=request['message']),
        sid=sid,
        exit_on_message=True,
        headless_mode=True,
    )
    if state is None or state.last_error:
        raise RuntimeError(f'OpenHands 执行失败: {state}')
    if str(state.agent_state.value) not in ('finished', 'stopped'):
        raise RuntimeError(f'OpenHands 未完成当前轮次: {state.agent_state}')


if __name__ == '__main__':
    asyncio.run(main())
