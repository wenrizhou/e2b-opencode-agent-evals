# 经 beijing-router 走 OpenAI 协议生成 tigan630 答案

本文覆盖**不占 GPU**、通过 router 调模型 API 的答案生成流程。本地起引擎
（vllm / sglang / hf）那条路见 `推理指南.md`，两者的 infer_type、排错点都不一样，
不要混着看。

适用场景：模型已经部署在 router 上，只需要拿 630 题的答案（人工评测 / judge
的输入），不需要自己占卡。已实跑验证过 16 个 checkpoint、共 20 份答案。

## 目录

- [1. 这条链路长什么样](#1-这条链路长什么样)
- [2. 跑之前必做的探活](#2-跑之前必做的探活)
- [3. 跑起来](#3-跑起来)
- [4. 生效的参数](#4-生效的参数)
- [5. 运行期怎么看进度（重要）](#5-运行期怎么看进度重要)
- [6. 导出答案 jsonl](#6-导出答案-jsonl)
- [7. 交付前的校验清单](#7-交付前的校验清单)
- [8. 已知现象：空答案](#8-已知现象空答案)
- [9. 排错清单](#9-排错清单)

---

## 1. 这条链路长什么样

```
run_opd_tigan630_router_api.sh
  └─ run_model.py --infer_type api_general_think_sft_t1.0 --model_path <模型目录>
       └─ run.py --models api_general_think_sft --datasets tigan_630_202606_gen
            └─ openicl_infer.py
                 ├─ 阶段 A：串行调 router 的 tokenize 接口算 630 条 prompt 长度
                 └─ 阶段 B：并发 16 调 /chat/completions 出答案
```

模型配置是 `opencompass/configs/mb_internal/models/api_general_{think,nothink}_sft.py`，
`type=AdaptiveAPI`，**不加载本地权重、不起推理引擎**。日志里会打
`CUDA_VISIBLE_DEVICES=0,1,...`，那是 `run_model.py` 给所有 infer_type 统一拼的
样板环境变量，这条路上用不到 GPU。想确认走的是 API，看推理日志里这句：

```
AdaptiveAPI model detected, using AdaptiveParallelGenInferencer
```

**关键概念：请求里的 `model` 字段就是模型在文件系统上的绝对路径**，不是别名。
router 按这个路径字符串找 worker。

## 2. 跑之前必做的探活

router 按**路径字符串**注册 worker。同一份权重在不同挂载点下
（`/user/<用户>/...` 与 `/beijing_ceph/user/<用户>/...`）是两个不同的字符串，
**只有实际部署时用的那个能通**，另一个返回：

```json
{"error":{"type":"Service Unavailable","code":"no_available_workers",
 "message":"No available workers (all circuits open or unhealthy)"}}
```

这不是冷启动，重试不会好。实跑遇到过两次：

| 批次 | 可用路径 |
| --- | --- |
| JOB_743465 iter_000104 | 只有 `/beijing_ceph/...` |
| JOB_743465 iter_000109/114/119 | 只有 `/user/...` |
| JOB_743494 八个 checkpoint | 都是 `/beijing_ceph/...` |
| MiniCPM5-2.6B-0819_JOB_743494.iter_000124(16tch) | 只有 `/user/...` |

**同一批模型的可用路径可能不一致**，所以每个模型都要单独探，探到哪个用哪个。
两个挂载点下权重文件大小一致（同一份 checkpoint），换路径不影响结果；输出目录名
取 `basename`，也不受影响。

```bash
M=/beijing_ceph/user/xxx/exps/opd/JOB_xxxxx_mg2hf/JOB_xxxxx.iter_000104.<...>.mg2hf

no_proxy=beijing-router.modelbest.co,localhost,127.0.0.1 \
NO_PROXY=beijing-router.modelbest.co,localhost,127.0.0.1 \
curl -sS -w '\nHTTP=%{http_code}\n' \
  -X POST https://beijing-router.modelbest.co/v1/chat/completions \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer EMPTY' \
  -d "{\"model\":\"$M\",\"messages\":[{\"role\":\"user\",\"content\":\"你好\"}],
       \"stream\":false,\"max_tokens\":32}"
```

`HTTP=200` 才能跑。`no_proxy` 必须带上 router 域名，否则会被集群代理拦掉。

顺手确认一下模型目录里有 tokenizer（`tokenizer.json` + `tokenizer_config.json`），
脚本会把 `TOKENIZER_MODEL` 指向模型目录。

## 3. 跑起来

```bash
cd /user/zhangyixuan/share_user_data/user/guojianfeng/2026-project/0727-Lmarena

# think + nothink（默认）
MODES="think nothink" setsid nohup bash scripts/run/run_opd_tigan630_router_api.sh \
    /path/to/model_A /path/to/model_B \
    > logs/我这批.log 2>&1 < /dev/null &

# 只要 think
MODES=think setsid nohup bash scripts/run/run_opd_tigan630_router_api.sh \
    /path/to/model_A > logs/我这批-think.log 2>&1 < /dev/null &
```

**必须用 `setsid`**。只用 `nohup ... &` 起的后台任务会被连带回收——实跑踩过：三条
lane 起来后日志只打了个头就没了，`outputs/` 下什么都没生成。

多个模型的并行方式：**一个模型起一条 lane**（每条 lane 内部按 `MODES` 串行跑
think 再 nothink），而不是把多个模型塞进一条 lane 串行。

```bash
for it in 000089 000099 000104; do
    M=/beijing_ceph/user/xxx/exps/opd/JOB_xxxxx_mg2hf/JOB_xxxxx.iter_${it}.<...>.mg2hf
    MODES=think setsid nohup bash scripts/run/run_opd_tigan630_router_api.sh "$M" \
        > logs/JOBxxxxx_think_${it}.log 2>&1 < /dev/null &
    sleep 2
done
```

可覆盖的环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MODES` | `think nothink` | 要跑的模式 |
| `API_CONCURRENCY` | 16 | 单条 lane 的并发 |
| `OUT` | `<BASE>/outputs` | opencompass 产物根目录 |
| `EXTRA` | 空 | 如 `--rerun` 强制重跑 |

**实测容量**：8 条 lane × 并发 16 = 128 路请求，429 / 503 全为 0，router 没限流，
约 15 分钟出 8×630 条。单条 lane 约 15～25 分钟。所以 8 条并行是安全的。

## 4. 生效的参数

infer_type 用 `api_general_{think,nothink}_sft_t1.0`。`_t1.0` 后缀由
`run_model.py` 解析成 `TEMPERATURE=1.0`（规则表见 `run_model.py` 的
`_INFER_SUFFIX_RULES`）。

⚠️ **必须显式带 `_t1.0`**：think 配置默认温度 0.6、**nothink 默认 0.7**，两者不同。
不带后缀就会一个 0.6 一个 0.7，两种模式没法比。

脚本固定下发的：

| 参数 | 值 | 来源 |
| --- | --- | --- |
| `temperature` | 1.0 | infer_type 的 `_t1.0` 后缀 |
| `top_p` | 0.95 | 脚本 `TOP_P=0.95` |
| `max_out_len` | `None`（不传 `max_tokens`） | 脚本 `unset MAX_OUT_LEN` |
| `max_seq_len` | 131072 | 配置默认 |
| `concurrency` | 16 | `API_CONCURRENCY` |
| `retry` | 24 | `API_RETRY` |
| `timeout` | 1800 | 配置默认 |
| `mode` | `'none'` | 配置写死，不在客户端截断输入 |
| `check_repetition` / `repetition_abort` | `False` | 脚本 `CHECK_REPETITION=0` / `REPETITION_ABORT=0` |
| `stream_token_budget` | 81920 | 配置默认，见 [第 8 节](#8-已知现象空答案) |
| `enable_thinking` | think `True` / nothink `False` | 各自配置的 `extra_body` |

这套参数与 `MiniCPM5-2.6B-0810...` 那次基准跑**逐项一致**（对比过 18 项）。想复核：

```bash
# 每次 run 都会把完整配置 dump 到 configs/ 下，那是唯一权威
ls outputs/<模型名>/<时间戳>-<infer_type>-tigan_630_202606_gen/configs/*.py
```

**数据集**：`tigan_630_202606_gen`。名字里是 `202606`，但它的 `path` 实际指向
`tigan-630-202607.jsonl`，也就是《精选630题-2026-7月》的转换版。别被名字误导，
也别为了"看起来对"去新建一份同内容的配置。

## 5. 运行期怎么看进度（重要）

这条链路**跑完之前基本看不到东西**，非常容易误判成卡死：

- `progress.json` 里 `total: 1 / completed: 0` 是**任务级**计数（整个 630 题算
  一个 task），不是题目级，跑完前一直是 0；
- `predictions/` 是整个 task 结束才落盘，中途没有部分结果；
- 推理日志打完 `AdaptiveParallelGenInferencer` 那句后会**长时间静默**。

阶段 A（串行 tokenize）尤其像卡住：单连接、CPU 占用低、日志不动，实测约 8 分钟。
判断当前阶段用 py-spy：

```bash
PY=/user/linbiyuan/venvs/sglang_qwen35/bin/py-spy
$PY dump --pid $(pgrep -f openicl_infer.py | head -1)
```

| 栈顶特征 | 阶段 |
| --- | --- |
| `_server_tokenize_full` / `_get_token_len_via_server` | A：串行算 token 长度，正常 |
| `as_completed (adaptive_parallel_gen_inferencer.py)` | B：并发生成中，正常 |

辅助判断（不用 py-spy）：

```bash
# 活跃连接数：1 个 = 阶段 A；十几个 = 阶段 B。CPU 时间应持续增长
for p in $(pgrep -f openicl_infer.py); do
    echo "pid $p cpu=$(ps -o times= -p $p)s sockets=$(ls -l /proc/$p/fd | grep -c 'socket:')"
done
```

⚠️ 别用 `ss` 判断有没有连接：这个容器里 `ss` 读不到 netns，永远报 0 established，
会把正常运行误判成没发请求。用上面的 `/proc/<pid>/fd` 数 socket。

完成标志（在 lane 日志里）：

```
>>> [...] api_general_think_sft_t1.0 exit=0
[iter_000124-think] n=630 reason=630 missing=0
```

`n` 是总条数，`reason` 是带推理段的条数。think 应该 `reason=630`；nothink 的
`missing` 很大是**正常**的（本来就不该有推理段）。

## 6. 导出答案 jsonl

```bash
python scripts/tools/export_tigan630_answers.py \
    --model-glob 'JOB_743494.iter_*' \
    --modes think \
    --out-dir outputs_format/job_743494
```

- `--model-glob` 匹配 `outputs/` 下的模型目录名；
- `--modes` 可写 `think`、`nothink` 或两个都写；
- `--out-dir` 建议按批次分子目录，别都堆在 `outputs_format/` 根下。

输出文件名规则：模型名以 `JOB_` 开头时缩写成 `<JOB号>.<iter号>`，否则保留完整
模型名。后者是为了 `MiniCPM5-2.6B-0819_JOB_743494.iter_000124.<...>.16tch` 这种
——JOB 号只是名字中段，缩写会丢前缀，还会和同 JOB 同 iter 的另一个模型
（`_160s`）撞名，而它们其实是两个不同模型。

`答案` 字段取的是 `results/` 里**剥掉推理段后**的 `pred`，不是 `predictions/` 里的
原始输出；原始文本另存在 `raw`。剥离后为空也照实写空——think 模型跑飞时
`</think>` 不出现，剥离后本来就该是空，退回原始输出会把一整段跑飞的推理当答案，
平均长度和空答案率全都失真。

## 7. 交付前的校验清单

```bash
python - <<'EOF'
import json, glob, re, statistics
tiku = [json.loads(l) for l in open('tigan-630-202607.jsonl', encoding='utf-8')]
for f in sorted(glob.glob('outputs_format/<你这批>/*.jsonl')):
    rows = [json.loads(l) for l in open(f, encoding='utf-8')]
    assert {r['temperature'] for r in rows} == {1.0}
    assert {r['top_p'] for r in rows} == {0.95}
    okq = all(r['题目'].strip() == tiku[i]['题目'].strip() for i, r in enumerate(rows))
    okid = all(r['id'] == tiku[i]['id'] for i, r in enumerate(rows))
    hr = sum(1 for r in rows if (r['reasoning_content'] or '').strip())
    leak = sum(1 for r in rows if re.search(r'</?think>', r['答案'] or ''))
    ne = [r['答案'] for r in rows if (r['答案'] or '').strip()]
    print(f"{f.split('/')[-1][:50]:52s} n={len(rows)} 题目={okq} id={okid} "
          f"reason={hr} 非空={len(ne)} 均长={statistics.mean(map(len, ne)):.0f} 残留={leak}")
EOF
```

要过的几条：

1. 每份 **630 条**，`题目` / `id` 与题库**逐行对齐**；
2. `temperature=1.0`、`top_p=0.95` 逐条一致；
3. think：`reasoning_content` 应 630/630；nothink：`reasoning_tokens` 应**全为 0**
   （这是"服务端确实没走 thinking"的硬证据，比看 `reasoning_content` 可靠）；
4. `答案` 里 `<think>` / `</think>` 残留应为 **0**；
5. 跨 checkpoint 逐题答案完全相同的条数应很低（实测 3～12 / 630，且多是双空或
   极短的确定性答案）。**这条能抓出 router 把多个路径路由到同一个权重**，
   一定要查。

nothink 会有少量（实测 30～41 / 630）条目带 `reasoning_content` 但
`reasoning_tokens=0`：模型偶发在正文里自带推理结构，被后处理拆走了。这是 nothink
配置注释里写明的兜底路径，只要 `答案` 里没有 `<think>` 残留就正常。

## 8. 已知现象：空答案

每份稳定有 **0.6%～4%** 的空答案（实测 3～25 / 630）。成因几乎全是同一个：

模型陷入重复循环，输出撞满 `stream_token_budget=81920` 被掐断 → 没有正常
`finish_reason=stop`（而是 `None`）→ `</think>` 没出现 → 剥离推理段后为空。

判据是 **`completion_tokens` 恰好等于 81920**（别用 `res_length` 判断，它会在
81920 上下浮动几十）。少见的另一种：`finish_reason=stop` 但模型始终没闭合
`</think>`，整段输出被当推理剥掉。

参照基准：`MiniCPM5-2.6B-0810` 自己那两次跑是 think 34 条、nothink 24 条，比后面
这些批次都高。所以这是**该配置下已有的模型行为，不是跑挂了**。

还有一点值得注意：同一 iter 的两个不同版本，空答案的**题目基本不重合**（实测 11
条与 10 条只有 3 条交集）。说明不是某些题必然触发跑飞，而是 T=1.0 采样下的随机
行为。想把这些题补齐，可以调大 `STREAM_TOKEN_BUDGET` 单独重跑，但那样就和基准
配置不一致了，横向对比前想清楚。

## 9. 排错清单

| 症状 | 原因 | 处理 |
| --- | --- | --- |
| 503 `no_available_workers` | 该路径字符串下没有健康 worker | 换另一个挂载点前缀（`/user/...` ↔ `/beijing_ceph/...`）重新探活；都不通就是没部署 |
| 后台任务起来就消失，日志只有开头 | 用 `nohup ... &`，进程组被回收 | 改用 `setsid nohup ... < /dev/null &` |
| `init.sh: USER_NAME: unbound variable` | 外层脚本开了 `set -u` | 别开 `set -u`（`init.sh` 第 77 行用了未定义变量） |
| `init.sh` 打 Usage 后整个脚本退出 | `fix_lis_proxy.sh` 读到了外层的 `$1` | `source init.sh` 之前先 `set --` 清空位置参数 |
| 日志静默十几分钟、`progress.json` 全 0 | 正常：阶段 A 串行 tokenize + 产物只在结束时落盘 | 用 py-spy 确认阶段，见第 5 节 |
| `ss` 显示没有任何连接 | 容器里 `ss` 读不到 netns | 用 `/proc/<pid>/fd` 数 socket |
| curl 连不上 router | 走了集群代理 | 请求带 `no_proxy` / `NO_PROXY` 含 router 域名 |
| think 和 nothink 结果几乎一样 | infer_type 没带 `_t1.0`，温度一个 0.6 一个 0.7；或模式写错 | 查 run 目录 `configs/*.py` 里的 `temperature` 和 `enable_thinking` |
| 空答案偏多 | 重复循环撞 80k 预算 | 见第 8 节，先和基准比再判断是否异常 |

---

## 附：一次完整的实跑

以 JOB_743494 八个 checkpoint 的 think 为例。

```bash
cd /user/zhangyixuan/share_user_data/user/guojianfeng/2026-project/0727-Lmarena
S=opd.C26_mopd_v3b_fv_pg_rkl_lr1e6_160s.mg2hf
ROOT=/beijing_ceph/user/xiaoruhang/exps/opd/JOB_743494_mg2hf

# 1. 探活
for it in 000089 000099 000104 000109 000114 000124 000129 000144; do
    printf "iter_%s: " $it
    no_proxy=beijing-router.modelbest.co,localhost,127.0.0.1 \
    NO_PROXY=beijing-router.modelbest.co,localhost,127.0.0.1 \
    curl -sS -o /dev/null -w '%{http_code}\n' \
      -X POST https://beijing-router.modelbest.co/v1/chat/completions \
      -H 'Content-Type: application/json' -H 'Authorization: Bearer EMPTY' \
      -d "{\"model\":\"$ROOT/JOB_743494.iter_${it}.$S\",
           \"messages\":[{\"role\":\"user\",\"content\":\"hi\"}],
           \"stream\":false,\"max_tokens\":8}"
done

# 2. 八条 lane 并行
for it in 000089 000099 000104 000109 000114 000124 000129 000144; do
    MODES=think setsid nohup bash scripts/run/run_opd_tigan630_router_api.sh \
        "$ROOT/JOB_743494.iter_${it}.$S" \
        > logs/JOB743494_think_${it}.log 2>&1 < /dev/null &
    sleep 2
done

# 3. 等完成（约 15 分钟）
for it in 000089 000099 000104 000109 000114 000124 000129 000144; do
    printf "iter_%s: " $it
    grep -E 'exit=|n=630' logs/JOB743494_think_${it}.log | tail -2 | tr '\n' ' '
    echo
done

# 4. 导出 + 校验（校验脚本见第 7 节）
python scripts/tools/export_tigan630_answers.py \
    --model-glob 'JOB_743494.iter_*' --modes think \
    --out-dir outputs_format/job_743494

# 5. 打包
cd outputs_format && tar -czf job_743494.tar.gz job_743494
```

结果：八份各 630 条，630/630 带推理段，空答案 4～10 条，跨 checkpoint 逐题相同
最多 10/630。
