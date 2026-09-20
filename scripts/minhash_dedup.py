#!/usr/bin/env python3
"""
MinHash 近似去重脚本 — 针对单轮纯文本用户输入数据。

基于 tooluse-pipeline 中 calculate_minhash.py 的算法思想，完全用 Python
标准库实现，不依赖 xxhash / numpy / polars / tqdm 等第三方包。

算法流程：
  1. 从 JSONL 读取每条记录，按 --feature 口径提取去重字符串
     (user=只看用户问题, system=只看系统提示, full=两者都拼)
  2. 字符串归一化（合并空白、转小写、可选去标点）
  3. 切分字符级 n-gram（默认 n=6）
  4. 对每个 n-gram 用 sha256 做 base hash，再做 LCG 线性变换
  5. 对每条样本取 512 个哈希函数的最小值 → MinHash 签名
  6. 两两比较签名，计算 Jaccard 近似相似度
  7. 按相似度阈值（默认 0.85）找重复对
  8. Union-Find 聚类，每个簇只保留一条
  9. 输出去重结果 + 被排除的数据（含 _dedup_type 分层标注）+ 统计报告

用法：
  # 只看用户问题去重（默认，推荐）
  python3 minhash_dedup.py \
    --input data/.../exact_unique.jsonl \
    --output-dir data/.../dedup_output/ \
    --feature user \
    --threshold 0.85

  # system+user 都看（旧行为）
  python3 minhash_dedup.py \
    --input data/.../exact_unique.jsonl \
    --output-dir data/.../dedup_output/ \
    --feature full \
    --threshold 0.85
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import struct
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


# ============================================================================
# 字符串归一化
# ============================================================================

def normalize_whitespace(text: str) -> str:
    """将连续空白字符合并为单个空格，去除首尾空白。"""
    return re.sub(r"\s+", " ", text).strip()


def normalize_string(
    text: str,
    collapse_whitespace: bool = True,
    lowercase: bool = True,
    remove_punctuation: bool = False,
) -> str:
    """通用字符串归一化。"""
    if not isinstance(text, str):
        text = str(text)
    if collapse_whitespace:
        text = normalize_whitespace(text)
    if lowercase:
        text = text.lower()
    if remove_punctuation:
        text = re.sub(r"[^\w\s]", "", text)
    return text


# ============================================================================
# 去重字符串提取
# ============================================================================

def _flatten_content(content: Any) -> str:
    """
    把任意类型的 content 字段统一拍平成纯文本字符串。

    目标数据里 content 有 3 种形态：
      - str                     直接返回
      - list   OpenAI 风格多模态块 [{"type":"text","text":"..."}, ...]
              逐块取出 text 字段，用空格拼接
      - dict   形如 {"role":"user","content":"..."}，取其 content 字段递归处理

    其余无法识别的类型返回空字符串。
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: List[str] = []
        for block in content:
            if isinstance(block, dict):
                # 只取文本块，跳过 image 等非文本块
                if block.get("type") == "text" or "text" in block:
                    pieces.append(_flatten_content(block.get("text", "")))
            else:
                pieces.append(_flatten_content(block))
        return " ".join(p for p in pieces if p)
    if isinstance(content, dict):
        # 常见结构 {"role": ..., "content": ...}，也可能直接就是 {"text": ...}
        if "content" in content:
            return _flatten_content(content["content"])
        if "text" in content:
            return _flatten_content(content["text"])
        return ""
    # 数字 / 布尔 / 其他：安全转字符串
    return str(content)


def extract_dedup_text(record: dict, feature: str = "user") -> str:
    """
    从一条 JSONL 记录中提取用于去重的文本。

    三种 feature 口径：
      - "user"（默认）: 只拼接 user_questions[*].content
      - "system":        只拼接 system_messages[*].content
      - "full":          两者都拼接（旧行为，留作对照）

    user_questions 按 turn_index 排序后拼接；各部分用空格分隔。

    如果最终文本为空，返回记录自己的 request_id 以保证唯一性。
    """
    parts: List[str] = []

    if feature in ("system", "full"):
        for sm in record.get("system_messages") or []:
            content = _flatten_content(sm.get("content", "")).strip()
            if content:
                parts.append(content)

    if feature in ("user", "full"):
        uqs = record.get("user_questions") or []
        sorted_uqs = sorted(uqs, key=lambda x: x.get("turn_index", 0))
        for uq in sorted_uqs:
            content = _flatten_content(uq.get("content", "")).strip()
            if content:
                parts.append(content)

    if not parts:
        # 极端情况：没有文本内容，用 request_id 保证唯一
        return record.get("request_id", "")

    return " ".join(parts)


# ============================================================================
# N-gram 生成
# ============================================================================

def generate_ngrams(text: str, n: int = 6) -> List[str]:
    """生成字符级 n-gram 序列。"""
    if len(text) < n:
        return [text] if text else []
    return [text[i:i + n] for i in range(len(text) - n + 1)]


# ============================================================================
# MinHash 签名计算
# ============================================================================

def _int64_hash(s: str, seed: int = 0) -> int:
    """
    用 sha256 模拟 64-bit 哈希。
    返回 0 ~ 2^63-1 范围内的整数。
    """
    h = hashlib.sha256(f"{seed}:{s}".encode("utf-8")).digest()
    return struct.unpack("<Q", h[:8])[0] & 0x7FFFFFFFFFFFFFFF


class MinHashCalculator:
    """
    MinHash 签名计算器。

    每个样本的签名是一个长度为 num_perm 的 int32 列表。
    使用 LCG (线性同余发生器) 做哈希变换，完全向量化不存在，
    这里用纯 Python 循环实现（12K 条数据完全可以接受）。
    """

    MAX_HASH = (1 << 31) - 1  # 2^31 - 1

    def __init__(
        self,
        num_perm: int = 512,
        ngram_size: int = 6,
        seed: int = 42,
        remove_punctuation: bool = False,
    ):
        self.num_perm = num_perm
        self.ngram_size = ngram_size
        self.seed = seed
        self.remove_punctuation = remove_punctuation

        # 生成 LCG 参数 (a, b)
        rng = random.Random(seed)
        self.lcg_a = [rng.randint(1, self.MAX_HASH - 1) | 1 for _ in range(num_perm)]
        self.lcg_b = [rng.randint(0, self.MAX_HASH - 1) for _ in range(num_perm)]

        # 若 numpy 可用，预构建向量化用的数组
        try:
            import numpy as np
            self._a = np.asarray(self.lcg_a, dtype=np.int64)[:, None]  # (num_perm, 1)
            self._b = np.asarray(self.lcg_b, dtype=np.int64)[:, None]
            self._use_numpy = True
        except ImportError:
            self._a = None
            self._b = None
            self._use_numpy = False

    def _compute_minhash(self, text: str) -> List[int]:
        """计算文本的 MinHash 签名。"""
        ngrams = generate_ngrams(text, self.ngram_size)
        if not ngrams:
            return [0] * self.num_perm

        base_hashes = [_int64_hash(ng, self.seed) % self.MAX_HASH for ng in ngrams]

        if self._use_numpy:
            import numpy as np
            bh = np.asarray(base_hashes, dtype=np.int64)[None, :]  # (1, m)
            # (num_perm, m) = (a * bh + b) % MAX_HASH，然后按 m 方向取最小
            vals = (self._a * bh + self._b) % self.MAX_HASH
            signature = vals.min(axis=1).astype(np.int64).tolist()
            return signature

        # 纯 Python 回退路径
        signature = []
        for i in range(self.num_perm):
            a = self.lcg_a[i]
            b = self.lcg_b[i]
            min_val = self.MAX_HASH
            for bh in base_hashes:
                val = (a * bh + b) % self.MAX_HASH
                if val < min_val:
                    min_val = val
            signature.append(min_val)

        return signature

    def process_records(
        self, records: List[dict], feature: str = "user"
    ) -> Tuple[List[str], List[List[int]]]:
        """
        处理一批记录，返回 (ids, signatures)。

        Args:
            records: 记录列表
            feature: 去重键口径 ("user" / "system" / "full")

        Returns:
            ids: request_id 列表
            signatures: 每条记录的 MinHash 签名列表
        """
        ids: List[str] = []
        signatures: List[List[int]] = []

        for record in records:
            rid = record.get("request_id", "")
            if not rid:
                continue

            raw_text = extract_dedup_text(record, feature=feature)
            normalized = normalize_string(
                raw_text,
                collapse_whitespace=True,
                lowercase=True,
                remove_punctuation=self.remove_punctuation,
            )

            sig = self._compute_minhash(normalized)
            ids.append(rid)
            signatures.append(sig)

        return ids, signatures


# ============================================================================
# 相似度计算 & 重复边检测
# ============================================================================

def minhash_similarity(sig1: List[int], sig2: List[int]) -> float:
    """计算两个 MinHash 签名的 Jaccard 近似相似度。"""
    matches = sum(1 for a, b in zip(sig1, sig2) if a == b)
    return matches / len(sig1)


def find_duplicate_pairs(
    ids: List[str],
    signatures: List[List[int]],
    threshold: float = 0.85,
    progress_callback=None,
) -> List[Tuple[int, int, float]]:
    """
    两两比较所有签名，找出相似度 >= threshold 的样本对。

    返回 [(idx_i, idx_j, similarity), ...]，其中 idx_i < idx_j。

    优先使用 numpy 做向量化批量比较（12K 样本 / 约 7680 万对，数秒~几十秒
    即可完成）；若环境无 numpy，则回退到纯 Python 逐对比较。
    """
    n = len(signatures)
    pairs: List[Tuple[int, int, float]] = []
    total_pairs = n * (n - 1) // 2

    try:
        import numpy as np
    except ImportError:
        np = None

    if np is not None:
        # ---- numpy 向量化路径 ----
        mat = np.asarray(signatures, dtype=np.int64)  # (n, num_perm)
        for i in range(n):
            block = mat[i + 1:]                         # (n-i-1, num_perm)
            if block.shape[0] == 0:
                break
            sims = (block == mat[i]).mean(axis=1)       # (n-i-1,)
            hit = np.nonzero(sims >= threshold)[0]
            for k in hit:
                j = i + 1 + int(k)
                pairs.append((i, j, float(sims[int(k)])))

            if progress_callback and (i % 200 == 0 or i == n - 1):
                checked = (i + 1) * n - (i + 1) * (i + 2) // 2
                progress_callback(checked, total_pairs, len(pairs))
    else:
        # ---- 纯 Python 回退路径 ----
        checked = 0
        last_report = 0
        for i in range(n):
            for j in range(i + 1, n):
                checked += 1
                sim = minhash_similarity(signatures[i], signatures[j])
                if sim >= threshold:
                    pairs.append((i, j, sim))

                if progress_callback and checked - last_report >= 100000:
                    progress_callback(checked, total_pairs, len(pairs))
                    last_report = checked

    if progress_callback:
        progress_callback(total_pairs, total_pairs, len(pairs))

    return pairs


# ============================================================================
# Union-Find 聚类
# ============================================================================

class UnionFind:
    """并查集，用于把重复边聚成簇。"""

    def __init__(self, n: int):
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, x: int, y: int) -> bool:
        rx, ry = self.find(x), self.find(y)
        if rx == ry:
            return False
        if self.rank[rx] < self.rank[ry]:
            self.parent[rx] = ry
        elif self.rank[rx] > self.rank[ry]:
            self.parent[ry] = rx
        else:
            self.parent[ry] = rx
            self.rank[rx] += 1
        return True


def cluster_duplicates(
    n: int, pairs: List[Tuple[int, int, float]]
) -> Dict[int, List[int]]:
    """
    将重复边聚成簇。

    返回 {representative_idx: [member_idx, ...]}。
    """
    uf = UnionFind(n)
    for i, j, _sim in pairs:
        uf.union(i, j)

    clusters: Dict[int, List[int]] = defaultdict(list)
    for idx in range(n):
        root = uf.find(idx)
        clusters[root].append(idx)

    # 只保留有重复的簇（size > 1）
    return {k: v for k, v in clusters.items() if len(v) > 1}


# ============================================================================
# 主流程
# ============================================================================

def run_dedup(
    input_path: str,
    output_dir: str,
    threshold: float = 0.85,
    ngram_size: int = 6,
    num_perm: int = 512,
    seed: int = 42,
    remove_punctuation: bool = False,
    keep_strategy: str = "longest",
    feature: str = "user",
) -> None:
    """
    执行完整的 MinHash 去重流程。

    Args:
        input_path: 输入 JSONL 文件路径
        output_dir: 输出目录
        threshold: MinHash 相似度阈值（默认 0.85）
        ngram_size: 字符 n-gram 大小（默认 6）
        num_perm: MinHash 签名维度（默认 512）
        seed: 随机种子
        remove_punctuation: 是否在归一化时移除标点
        keep_strategy: 簇内保留策略
            - "longest": 保留文本最长的（默认）
            - "first": 保留在文件中出现最早的那条
        feature: 去重键口径
            - "user"（默认）: 只看用户问题
            - "system":        只看系统提示
            - "full":          两者都看（旧行为）
    """
    # ---- 阶段 1：读取数据 ----
    print("=" * 60)
    print("阶段 1/5：读取 JSONL 数据")
    print("=" * 60)

    input_file = Path(input_path)
    if not input_file.is_file():
        raise FileNotFoundError(f"输入文件不存在: {input_path}")

    records: List[dict] = []
    with open(input_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                print(f"  警告：跳过无法解析的行", file=sys.stderr)

    print(f"  读取记录数: {len(records)}")
    print(f"  文件大小: {input_file.stat().st_size / 1024 / 1024:.2f} MB")

    # ---- 阶段 2：计算 MinHash 签名 ----
    print()
    print("=" * 60)
    print("阶段 2/5：计算 MinHash 签名")
    print(f"  参数: num_perm={num_perm}, ngram_size={ngram_size}, "
          f"seed={seed}, remove_punctuation={remove_punctuation}, feature={feature}")
    print("=" * 60)

    t0 = time.time()
    calculator = MinHashCalculator(
        num_perm=num_perm,
        ngram_size=ngram_size,
        seed=seed,
        remove_punctuation=remove_punctuation,
    )

    ids, signatures = calculator.process_records(records, feature=feature)
    t1 = time.time()

    # 统计签名有效性
    zero_sigs = sum(1 for s in signatures if all(v == 0 for v in s))
    print(f"  总样本数: {len(ids)}")
    print(f"  零签名样本数（空文本）: {zero_sigs}")
    print(f"  有效签名样本数: {len(ids) - zero_sigs}")
    print(f"  耗时: {t1 - t0:.1f}s")

    # ---- 阶段 3：两两比较 ----
    print()
    print("=" * 60)
    print("阶段 3/5：两两比较 MinHash 签名")
    print(f"  相似度阈值: {threshold}")
    total_compare = len(ids) * (len(ids) - 1) // 2
    print(f"  总比较对数: {total_compare:,}")
    print("=" * 60)

    def progress(checked, total, found):
        pct = checked / total * 100 if total else 0
        print(f"\r  进度: {checked:,}/{total:,} ({pct:.1f}%)  已找到重复边: {found}",
              end="", flush=True)

    t0 = time.time()
    pairs = find_duplicate_pairs(ids, signatures, threshold, progress_callback=progress)
    t1 = time.time()
    print()  # 换行
    print(f"  找到重复边: {len(pairs)}")
    print(f"  耗时: {t1 - t0:.1f}s")

    # ---- 阶段 4：聚类 ----
    print()
    print("=" * 60)
    print("阶段 4/5：Union-Find 聚类")
    print("=" * 60)

    clusters = cluster_duplicates(len(ids), pairs)
    print(f"  重复簇数: {len(clusters)}")
    total_in_clusters = sum(len(v) for v in clusters.values())
    print(f"  涉及样本数: {total_in_clusters}")
    print(f"  可去重样本数: {total_in_clusters - len(clusters)}")

    # 簇大小分布
    cluster_sizes = [len(v) for v in clusters.values()]
    size_counter = Counter(cluster_sizes)
    print(f"  簇大小分布:")
    for size in sorted(size_counter):
        print(f"    大小={size}: {size_counter[size]} 个簇")

    # ---- 阶段 5：输出去重结果 ----
    print()
    print("=" * 60)
    print("阶段 5/5：输出结果")
    print("=" * 60)

    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    # 决定每个簇保留哪条
    removed_indices: Set[int] = set()
    keep_reasons: List[dict] = []
    exact_cluster_count = 0
    exact_removed_count = 0
    near_duplicate_removed_count = 0

    for root, members in clusters.items():
        # 按策略选择保留的
        if keep_strategy == "longest":
            # 保留文本最长的那条
            best_idx = max(members, key=lambda i: len(
                extract_dedup_text(records[i], feature=feature)
            ))
        elif keep_strategy == "first":
            best_idx = min(members)  # 文件中最早出现
        else:
            best_idx = members[0]

        removed = [m for m in members if m != best_idx]
        removed_indices.update(removed)

        # 分层标注：判断每条被排除的是精确重复还是近重复
        best_text = extract_dedup_text(records[best_idx], feature=feature)
        removed_texts = [
            extract_dedup_text(records[i], feature=feature) for i in removed
        ]
        removed_dedup_types = [
            "exact" if t == best_text else "near_duplicate"
            for t in removed_texts
        ]

        # 统计
        if any(t == "exact" for t in removed_dedup_types):
            exact_cluster_count += 1
        exact_removed_count += sum(1 for t in removed_dedup_types if t == "exact")
        near_duplicate_removed_count += sum(1 for t in removed_dedup_types if t == "near_duplicate")

        keep_reasons.append({
            "cluster_root": ids[best_idx],
            "cluster_size": len(members),
            "kept": ids[best_idx],
            "kept_text_preview": best_text[:200],
            "removed": [ids[i] for i in removed],
            "removed_text_previews": [t[:200] for t in removed_texts],
            "removed_dedup_types": removed_dedup_types,
            "pairwise_similarities": [
                {
                    "id1": ids[i],
                    "id2": ids[j],
                    "similarity": round(sim, 6),
                }
                for i, j, sim in pairs
                if i in members and j in members
            ],
        })

    # 写出去重后的数据
    kept_records = [records[i] for i in range(len(records)) if i not in removed_indices]
    kept_path = output_path / f"{input_file.stem}.feature_{feature}.minhash_dedup.jsonl"
    with open(kept_path, "w", encoding="utf-8") as f:
        for rec in kept_records:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    # 写出被排除的数据（加 _dedup_type 字段）
    removed_records = [records[i] for i in sorted(removed_indices)]
    # 给每条被排除的记录标注 exact / near_duplicate
    removed_dedup_map: Dict[str, str] = {}
    for reason in keep_reasons:
        best_idx_in_records = next(
            i for i, r in enumerate(records) if r.get("request_id") == reason["kept"]
        )
        best_text = extract_dedup_text(records[best_idx_in_records], feature=feature)
        for rid, dtype in zip(reason["removed"], reason["removed_dedup_types"]):
            removed_dedup_map[rid] = dtype
    for rec in removed_records:
        rec["_dedup_type"] = removed_dedup_map.get(rec.get("request_id", ""), "unknown")

    removed_path = output_path / f"{input_file.stem}.feature_{feature}.minhash_removed.jsonl"
    with open(removed_path, "w", encoding="utf-8") as f:
        for rec in removed_records:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")

    # 写出聚类详情
    cluster_detail_path = output_path / f"{input_file.stem}.feature_{feature}.minhash_clusters.json"
    with open(cluster_detail_path, "w", encoding="utf-8") as f:
        json.dump({
            "config": {
                "threshold": threshold,
                "ngram_size": ngram_size,
                "num_perm": num_perm,
                "seed": seed,
                "remove_punctuation": remove_punctuation,
                "keep_strategy": keep_strategy,
                "feature": feature,
            },
            "clusters": keep_reasons,
        }, f, ensure_ascii=False, indent=2)

    # 写出统计摘要
    summary = {
        "input_file": str(input_file.resolve()),
        "output_dir": str(output_path.resolve()),
        "config": {
            "threshold": threshold,
            "ngram_size": ngram_size,
            "num_perm": num_perm,
            "seed": seed,
            "remove_punctuation": remove_punctuation,
            "keep_strategy": keep_strategy,
            "feature": feature,
        },
        "total_input": len(records),
        "total_output": len(kept_records),
        "total_removed": len(removed_records),
        "removal_rate": round(len(removed_records) / len(records) * 100, 2) if records else 0,
        "duplicate_pairs_found": len(pairs),
        "duplicate_clusters": len(clusters),
        "max_cluster_size": max(cluster_sizes) if cluster_sizes else 0,
        "mean_cluster_size": round(sum(cluster_sizes) / len(cluster_sizes), 2) if cluster_sizes else 0,
        "cluster_size_distribution": {str(k): v for k, v in sorted(size_counter.items())},
        "zero_signature_samples": zero_sigs,
        "exact_duplicate_groups": exact_cluster_count,
        "exact_duplicate_count": exact_removed_count,
        "near_duplicate_count": near_duplicate_removed_count,
        "output_files": {
            "kept": str(kept_path.name),
            "removed": str(removed_path.name),
            "clusters": str(cluster_detail_path.name),
            "summary": f"{input_file.stem}.feature_{feature}.minhash_dedup.summary.json",
        },
    }

    summary_path = output_path / f"{input_file.stem}.feature_{feature}.minhash_dedup.summary.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    # 打印摘要
    print(f"  去重后保留: {len(kept_records)} 条 → {kept_path}")
    print(f"  被排除: {len(removed_records)} 条 → {removed_path}")
    print(f"  聚类详情: {cluster_detail_path}")
    print(f"  统计摘要: {summary_path}")
    print(f"  排除率: {summary['removal_rate']}%")

    # 打印分层统计
    print()
    print("  --- 分层统计 ---")
    print(f"  精确重复簇数: {summary['exact_duplicate_groups']}")
    print(f"  精确重复被排除: {summary['exact_duplicate_count']} 条")
    print(f"  近重复被排除: {summary['near_duplicate_count']} 条")

    # 打印一些被排除的样例
    if keep_reasons:
        print()
        print("  --- 被排除样本示例（前 5 个簇） ---")
        for i, reason in enumerate(keep_reasons[:5]):
            print(f"  簇 {i+1} (大小={reason['cluster_size']}):")
            print(f"    保留: {reason['kept_text_preview'][:100]}...")
            for j, preview in enumerate(reason["removed_text_previews"][:3]):
                print(f"    排除 {j+1}: {preview[:100]}...")
            if len(reason["removed_text_previews"]) > 3:
                print(f"    ... 及其他 {len(reason['removed_text_previews']) - 3} 条")
            print()


# ============================================================================
# 命令行接口
# ============================================================================

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="MinHash 近似去重 — 针对单轮纯文本用户输入",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 只看用户问题去重（默认，推荐）
  python3 minhash_dedup.py \\
    --input data/.../exact_unique.jsonl \\
    --output-dir data/.../dedup_output/ \\
    --feature user \\
    --threshold 0.85

  # system+user 都看（旧行为）
  python3 minhash_dedup.py \\
    --input data/.../exact_unique.jsonl \\
    --output-dir data/.../dedup_output/ \\
    --feature full \\
    --threshold 0.85

  # 使用更宽松的阈值 + 移除标点
  python3 minhash_dedup.py \\
    --input data/.../exact_unique.jsonl \\
    --output-dir data/.../dedup_output/ \\
    --threshold 0.80 \\
    --remove-punctuation

  # 使用更严格的阈值 + 更长的 n-gram
  python3 minhash_dedup.py \\
    --input data/.../exact_unique.jsonl \\
    --output-dir data/.../dedup_output/ \\
    --threshold 0.90 \\
    --ngram-size 8 \\
    --num-perm 256
        """,
    )

    parser.add_argument(
        "--input", "-i",
        required=True,
        type=str,
        help="输入 JSONL 文件路径",
    )
    parser.add_argument(
        "--output-dir", "-o",
        required=True,
        type=str,
        help="输出目录",
    )
    parser.add_argument(
        "--threshold", "-t",
        type=float,
        default=0.85,
        help="MinHash 相似度阈值（默认: 0.85）。值越高越严格，排除越少。",
    )
    parser.add_argument(
        "--ngram-size",
        type=int,
        default=6,
        help="字符 n-gram 大小（默认: 6）。越大越严格，对短文本敏感度越低。",
    )
    parser.add_argument(
        "--num-perm",
        type=int,
        default=512,
        help="MinHash 签名维度 / 哈希函数数量（默认: 512）。越大越精确，但更慢。",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="随机种子（默认: 42）",
    )
    parser.add_argument(
        "--remove-punctuation",
        action="store_true",
        default=False,
        help="归一化时移除标点符号。默认不移除。",
    )
    parser.add_argument(
        "--keep-strategy",
        choices=["longest", "first"],
        default="longest",
        help="簇内保留策略: longest=保留文本最长的那条, first=保留文件中最早出现的那条（默认: longest）",
    )
    parser.add_argument(
        "--feature",
        choices=["user", "system", "full"],
        default="user",
        help="去重键口径: user=只看用户问题（默认）, system=只看系统提示, full=两者都看（旧行为）",
    )

    args = parser.parse_args(argv)

    try:
        run_dedup(
            input_path=args.input,
            output_dir=args.output_dir,
            threshold=args.threshold,
            ngram_size=args.ngram_size,
            num_perm=args.num_perm,
            seed=args.seed,
            remove_punctuation=args.remove_punctuation,
            keep_strategy=args.keep_strategy,
            feature=args.feature,
        )
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())