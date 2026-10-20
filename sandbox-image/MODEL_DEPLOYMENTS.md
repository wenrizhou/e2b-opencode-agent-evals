# 当前模型部署记录

更新日期：2026-09-22。模型与部署 ID 已按用户提供的部署列表截图核对。下列 job 入口此前均已从开发机和临时 E2B 沙箱完成 chat 请求探活（HTTP 200）。这是当时的验证结果，不代表部署持续在线；尚未验证完整 agent 工具调用。`1037221` 此前使用了误记的模型名探活，纠正后的 `Qwen3.5-35B-A3B` 模型 ID 尚未重新探活。

| EVAL_LLM_MODEL | 保留的部署 job ID |
| --- | --- |
| Qwen3.6-27B | 1037703 |
| gemma-4-31B-it | 1040467 |
| Qwen3.8-27B | 1038202 |
| Qwen3.5-9B | 1037254 |
| Qwen3.6-35B-A3B | 1037223 |
| Qwen3.5-35B-A3B | 1037221 |

截图核对纠正：`1037221` 对应 `Qwen3.5-35B-A3B`，不是 `Qwen3.6-35B-A3B` 的第二个部署。当前记录为六个模型、六个部署。

## 访问方式

API base URL：`http://modelbest-svc-bj.modelbest.co/beijing/job/<部署 job ID>/expose/v1`。

开发机负责调度沙箱，沙箱内 OpenCode 通过平台暴露入口访问模型，不再使用开发机上的 E2B 控制通道模型中继。例如：

```bash
export E2B_MODEL_RELAY=0
export EVAL_LLM_BASE_URL='http://modelbest-svc-bj.modelbest.co/beijing/job/1037703/expose/v1'
export EVAL_LLM_MODEL='Qwen3.6-27B'
export EVAL_LLM_API_KEY='EMPTY'
export E2B_VALIDATE_API_KEY=false
```

使用表中的模型名，不使用 `default` 或旧 Router 的 `/user/linbiyuan/models/...` 模型 ID。URL 不额外添加 `:9090`；平台入口映射后端暴露端口。客户端在 base URL 后追加 `/chat/completions`。

## 已停用

用户确认已停止以下任务，后续命令不要使用：

- `1037240`：Qwen3.6-27B，开发机探活返回 404。
- `1037257`：gemma-4-31B-it，开发机探活返回 404。
- `1037239`：Qwen3.8-27B，开发机探活返回 404。
- `1037238`：Qwen3.5-9B，曾探活成功，随后被用户停止。

## 实验记录

从旧控制通道中继改为此入口属于访问路径变化。后续实验使用独立输出目录并记录 job ID、base URL 和代码版本；保持镜像、上下文上限、提示词、工具及超时等评测条件固定。本次仅记录部署信息，没有启动轨迹生成或修改评测配置。
