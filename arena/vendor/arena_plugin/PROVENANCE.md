# arena_plugin 出处

| 项 | 值 |
|---|---|
| 上游 | `git@codeup.aliyun.com:modelbest/eval/arena_plugin.git` |
| 基线 commit | `fe2c342d55ccd540a612f3de41af7b43d4031cc4`（2026-05-09，`Merge remote-tracking branch 'origin/fix/completion-rate-gate'`） |
| 许可证 | MIT（`pyproject.toml` → `license`） |
| 本目录 = | 上述 commit **+ `LOCAL_CHANGES.patch` 里的改动** |

## 为什么不是干净的 commit

榜单实际是用打了补丁的版本跑出来的。直接 `git checkout fe2c342` 拿到的代码和这里
**不一样**，所以补丁一并存进来，`LOCAL_CHANGES.patch` 是 `git diff` 的原样输出：

```bash
# 想从干净的上游还原出本目录：
git clone git@codeup.aliyun.com:modelbest/eval/arena_plugin.git
cd arena_plugin && git checkout fe2c342
git apply /path/to/tigan-leaderboard/third_party/arena_plugin/LOCAL_CHANGES.patch
```

## 补丁改了什么

四个文件，都是**调度 / 采样**相关，**不碰 Bradley-Terry 拟合本身**：

- `core/question_assignment.py` — 出题从「一批之内不重复」升级成「**同一对模型在整个
  session 内优先出没见过的题**」。原来的实现只看当前批次，跨批次会让同一对模型反复
  撞同一道题；改完之后，一对模型把 630 题用完之前不会重复，用完了也优先挑用得最少的。
- `engine.py` — 从 `session.sqlite` 里重建 `(模型对) -> {题号: 次数}` 的历史计数，喂给
  上面那个函数。新增 `_question_id_from_battle_raw` / `_pair_question_counts_from_battles`
  两个辅助函数。
- `core/scheduler.py` / `core/state.py` — 见下面两节。

对榜单的影响是**信息量**层面的：同样的对战场数，题目铺得更开、场次花在更有区分度的
对手上，CI 收得更快。BT 的似然函数、参数、置信区间算法都没动，所以
`scripts/build_baseline.py` 的逐字节复现校验照样通过。

## scheduler.py：pair 采样权重的三处修正

上游是纯加权和 `α·coverage + β·closeness + γ·uncertainty + δ·new_boost`，在 41 个模型、
四万场历史的成熟榜单上会退化。实测（`scripts/preview_schedule.py`）2000 场预算里 **56%
打在分差 200+ 的悬殊对战上**，这类结果几乎必然，对分开相邻名次没有信息量；而分差 25
分以内的只占 7%。三个原因，逐条改：

1. **`DEFAULT_COLD_START_EXPOSURE_THRESHOLD` 850 → 120。** 高于每模型 800 场的预算，
   整轮加模型出不了均摊覆盖阶段，closeness 从头到尾不生效。
2. **`uncertainty()` 改为按候选池的 `[w_min, w_max]` 线性拉伸**（新增 `w_min` 参数，
   默认 0 即上游行为）。只除以 `w_max` 时，成熟榜单上各模型 CI 挤在 18–32，这一项对每个
   pair 都是 0.7~0.95，是个**近似常数**——而权重要拿去做归一化采样，常数项不改变任何
   pair 的相对优势，只把分布往均匀推。
3. **closeness 从加法项改为乘性闸门**（`MixCoefficients.multiplicative_closeness`，
   默认 `False` 即上游行为）：`floor + closeness × (β + α·cov + γ·unc + δ·new_boost)`。
   加法形式下 coverage / uncertainty 构成权重地板，分差 200 的 pair 权重里 closeness 只
   贡献 13%，调系数比例只能改善不能解决。乘性把「值不值得打」（分差）和「打了收益多大」
   （场次少 / CI 宽 / 新模型）分成两层。`exploration_floor` 留一条均匀底噪，保证长程
   pair 不断供——BT 的分数尺度需要跨分段比较来锚定。
   同时 `new_model_boost` 的 mix 从 `β=0.30 / γ=0.35`（uncertainty 比 closeness 还重）
   改为 `β=0.60 / γ=0.20`。`cold_start` 保持加法：那时新模型分数还没定位，要的是广覆盖。

改完实测：分差 25 分内 7.0% → 19.2%，200+ 56.4% → 30.8%，41 个模型全部覆盖、最少的
仍有 23 场。**这些默认值在 `config.json` → `scheduling.mix` 里可以覆盖**，
`scripts/run_arena_loop.py` 和 `plan_battles.py` 会在开跑时把本轮口径打进日志。

注意 v12 及更早的榜单是用**旧口径**跑出来的。分数仍然可比（BT 没变），但后续版本相邻
名次的 CI 会收得更快。

## state.py + scheduler.py：A/B 位配平

上游的 A/B 位**完全等于模型名的字典序**，从来没有随机化：`active_models()` 返回
`sorted(...)`，`_all_candidate_pairs` 取 `active[i], active[j]`（i<j）。

这本身不会影响 BT（BT 不建模位置），但裁判**确实**偏好 A 位——本仓库两次独立的受控
实验（同题同对左右各判一次）分别测得 A 位胜率 55.6%（630 组，95%CI [52.4%, 58.8%]）
和 55.7%（前 6 名 2694 场，95%CI [53.3%, 58.1%]），约 +5.7pp。于是位置红利被**固定**
发给名字靠前的一方。

更糟的是 Python 的字符串排序把大写字母（65–90）全排在小写（97–122）之前，而本仓库
41 个模型里 26 个自训 / 开源模型首字母大写（`MiniCPM5-*`、`Qwen3*`、`Nanbeige*`、
`LFM2.5-*`、`VibeThinker-*`），15 个前沿模型首字母小写（`claude-*`、`glm-*`、`gpt-*`、
`kimi-*`、`gemma-*`、`tigan-*`）。`max(大写名) < min(小写名)` 恒成立，所以**每一场
自训 vs 前沿的对战，自训模型都站 A 位**、白拿 +5.7pp，两者的真实差距被系统性低估。
实测全榜 rating 与 A 位占比的皮尔逊相关是 **-0.562**，二十多个模型的 A 位占比是 0% 或
100%。

改法：

- `state.py` 新增 `pair_a_first` 计数（`apply_battle` 顺带记录朝向）、`slot_counts()`
  和 `orient()`。`orient()` 按每对的历史缺口决定谁站 A 位，持平时用 `rng` 掷硬币——
  所以它不只是"以后不再累积偏差"，还会主动把已经偏掉的对拉回 50/50。
- `scheduler.py` 新增 `ScheduleConfig.balance_slots`（默认 `True`，置 `False` 即回到
  上游行为），在生成 `ScheduledPair` 前调 `state.orient()`。只改朝向、不改选中哪一对：
  coverage / closeness / uncertainty 三个分量都是对称的。

对应 `config.json` → `scheduling.balance_slots`。

v13 及更早的榜单里都掺着这个偏差，只有 v13 的前 6 名内部那 1927 场是配平的
（`scripts/build_h2h_pairs.py` 排的双向对战）。要彻底清掉得给全榜补配平对战。

## 换成别处的 arena_plugin 会怎样

`config.json` → `env.arena_plugin_root` 或环境变量 `ARENA_PLUGIN_ROOT` 可以指到别处，
`doctor.py` 会给 WARN。指到**没打这个补丁**的版本，脚本能跑，但出题分布会变回旧行为，
你的对战和榜上 24 个模型的就不是同一套采样了——分数还是可比的（BT 不变），只是相同
场次下的置信区间会更宽。
