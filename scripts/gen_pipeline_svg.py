#!/usr/bin/env python3
"""Generate a dependency-free SVG flowchart of the data-processing pipeline."""

from pathlib import Path

W, H = 1560, 2270
FONT = "'PingFang SC','Hiragino Sans GB','Microsoft YaHei','Helvetica Neue',Arial,sans-serif"

PROC = ("#e3f2fd", "#1565c0")
DATA = ("#f1f8e9", "#558b2f")
RAW = ("#eceff1", "#78909c")
FINAL = ("#c8e6c9", "#2e7d32")
DROP = ("#ffebee", "#c62828")
WARN = ("#fff3e0", "#ef6c00")
DIAM = ("#fff9c4", "#f9a825")

parts = []


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text_block(cx, top, lines, gap=19):
    out = []
    for i, ln in enumerate(lines):
        if isinstance(ln, tuple):
            txt, size, weight, color = ln
        else:
            txt, size, weight, color = ln, 13, "normal", "#263238"
        out.append(
            f'<text x="{cx}" y="{top + i * gap}" text-anchor="middle" '
            f'font-family="{FONT}" font-size="{size}" font-weight="{weight}" '
            f'fill="{color}">{esc(txt)}</text>'
        )
    return "\n".join(out)


def box(x, y, w, h, lines, palette=PROC, dash=None):
    fill, stroke = palette
    d = f' stroke-dasharray="{dash}"' if dash else ""
    parts.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="2"{d}/>'
    )
    n = len(lines)
    top = y + h / 2 - (n - 1) * 19 / 2 + 5
    parts.append(text_block(x + w / 2, top, lines))
    return (x + w / 2, y, x + w, y + h / 2, x + w / 2, y + h, x, y + h / 2)


def cyl(x, y, w, h, lines, palette=DATA):
    fill, stroke = palette
    ry = 11
    parts.append(
        f'<path d="M {x},{y+ry} A {w/2},{ry} 0 0 1 {x+w},{y+ry} '
        f'L {x+w},{y+h-ry} A {w/2},{ry} 0 0 1 {x},{y+h-ry} Z" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
    )
    parts.append(
        f'<ellipse cx="{x+w/2}" cy="{y+ry}" rx="{w/2}" ry="{ry}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
    )
    n = len(lines)
    top = y + ry + (h - ry) / 2 - (n - 1) * 19 / 2 + 5
    parts.append(text_block(x + w / 2, top, lines))
    return (x + w / 2, y, x + w, y + h / 2, x + w / 2, y + h, x, y + h / 2)


def diamond(cx, cy, w, h, lines):
    fill, stroke = DIAM
    parts.append(
        f'<polygon points="{cx},{cy-h/2} {cx+w/2},{cy} {cx},{cy+h/2} {cx-w/2},{cy}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="2"/>'
    )
    n = len(lines)
    parts.append(text_block(cx, cy - (n - 1) * 18 / 2 + 5, lines, gap=18))
    return (cx, cy - h / 2, cx + w / 2, cy, cx, cy + h / 2, cx - w / 2, cy)


def arrow(p1, p2, label=None, dashed=False, color="#455a64", lx=0, ly=0, lcolor=None):
    x1, y1 = p1
    x2, y2 = p2
    d = ' stroke-dasharray="6,5"' if dashed else ""
    parts.append(
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" '
        f'stroke-width="2"{d} marker-end="url(#ah)"/>'
    )
    if label:
        mx, my = (x1 + x2) / 2 + lx, (y1 + y2) / 2 + ly
        for i, ln in enumerate(label):
            parts.append(
                f'<text x="{mx}" y="{my + i*15}" text-anchor="middle" '
                f'font-family="{FONT}" font-size="12" font-weight="600" '
                f'fill="{lcolor or color}">{esc(ln)}</text>'
            )


def elbow(p1, p2, color="#c62828", dashed=True):
    """Horizontal-then-vertical connector."""
    x1, y1 = p1
    x2, y2 = p2
    d = ' stroke-dasharray="6,5"' if dashed else ""
    parts.append(
        f'<path d="M {x1},{y1} L {(x1+x2)/2},{y1} L {(x1+x2)/2},{y2} L {x2},{y2}" '
        f'fill="none" stroke="{color}" stroke-width="2"{d} marker-end="url(#ahr)"/>'
    )


# ---------------------------------------------------------------- main spine
CX = 500
SW = 400   # process width
DW = 330   # datastore width


def sx(w):
    return CX - w / 2


n_raw = cyl(sx(DW), 30, DW, 78, [
    ("原始 API 日志", 15, "bold", "#37474f"),
    "44,014 条 · 19 字段",
])

n1 = box(sx(SW), 152, SW, 84, [
    ("① extract_user_prompts.py", 14, "bold", "#0d47a1"),
    "解析 request_content 字符串",
    "只保留 5 个白名单字段",
])

n_d1 = cyl(sx(DW), 280, DW, 74, [
    ("user_inputs.jsonl", 14, "bold", "#33691e"),
    "44,014 · 2 字段",
])

n2 = box(sx(SW), 398, SW, 84, [
    ("② filter_multimodal.py", 14, "bold", "#0d47a1"),
    "递归遍历 content 结构",
    "检测 image / file / video / audio",
])

n_d2 = cyl(sx(DW), 526, DW, 74, [
    ("text_only.jsonl", 14, "bold", "#33691e"),
    ("43,490", 15, "bold", "#1b5e20"),
])

n3 = box(sx(SW), 644, SW, 98, [
    ("③ extract_user_turn_basics.py", 14, "bold", "#0d47a1"),
    "按 role 拆分 system / user",
    "+ 4 类 SHA256 + 链式前缀哈希",
])

n_d3 = cyl(sx(DW), 786, DW, 74, [
    ("user_turn_basics.jsonl", 14, "bold", "#33691e"),
    "43,490 · 8 字段",
])

n4 = box(sx(SW), 904, SW, 98, [
    ("④ label_multi_turn_prefixes.py", 14, "bold", "#0d47a1"),
    "前缀哈希建全局索引",
    "判定「对话中途快照」",
])

n_d4 = cyl(sx(DW), 1046, DW, 74, [
    ("with_prefix_labels.jsonl", 14, "bold", "#33691e"),
    "43,490 · + snapshot_role",
])

n5 = box(sx(SW), 1164, SW, 84, [
    ("⑤ filter_snapshot_roles.py", 14, "bold", "#0d47a1"),
    "剔除 prefix / ambiguous 快照",
])

n_d5 = cyl(sx(DW), 1292, DW, 74, [
    ("candidates.jsonl", 14, "bold", "#33691e"),
    ("35,925", 15, "bold", "#1b5e20"),
])

n_split = diamond(CX, 1442, 250, 96, [
    ("按 snapshot_role", 13, "bold", "#e65100"),
    ("分流", 13, "bold", "#e65100"),
])

arrow((n_raw[4], n_raw[5]), (n1[0], n1[1] - 6))
arrow((n1[4], n1[5]), (n_d1[0], n_d1[1] - 6))
arrow((n_d1[4], n_d1[5]), (n2[0], n2[1] - 6))
arrow((n2[4], n2[5]), (n_d2[0], n_d2[1] - 6))
arrow((n_d2[4], n_d2[5]), (n3[0], n3[1] - 6))
arrow((n3[4], n3[5]), (n_d3[0], n_d3[1] - 6))
arrow((n_d3[4], n_d3[5]), (n4[0], n4[1] - 6))
arrow((n4[4], n4[5]), (n_d4[0], n_d4[1] - 6))
arrow((n_d4[4], n_d4[5]), (n5[0], n5[1] - 6))
arrow((n5[4], n5[5]), (n_d5[0], n_d5[1] - 6))
arrow((n_d5[4], n_d5[5]), (n_split[0], n_split[1] - 6))

# ------------------------------------------------------------- discard side
DX, DWW = 1180, 300

d_mm = cyl(DX, 372, DWW, 62, [("multimodal.jsonl  429", 13, "bold", "#b71c1c")], DROP)
d_uk = cyl(DX, 456, DWW, 62, [("unknown_or_invalid.jsonl  95", 13, "bold", "#b71c1c")], DROP)
d_rm = cyl(DX, 1174, DWW, 74, [
    ("removed.jsonl  7,565", 13, "bold", "#b71c1c"),
    ("prefix 7,196 / ambiguous 369", 12, "normal", "#c62828"),
], DROP)

elbow((n2[2], n2[3] - 14), (DX - 6, d_mm[3]))
elbow((n2[2], n2[3] + 14), (DX - 6, d_uk[3]))
elbow((n5[2], n5[3]), (DX - 6, d_rm[3]))

# ------------------------------------------------------------------ branches
BW, BDW = 380, 330
S_CX, M_CX = 290, 900


def bx(cx, w):
    return cx - w / 2


# labels on split edges
arrow((n_split[6] - 4, n_split[3]), (S_CX, 1560), None)
arrow((n_split[2] + 4, n_split[3]), (M_CX, 1560), None)
parts.append(
    f'<text x="200" y="1520" text-anchor="middle" font-family="{FONT}" '
    f'font-size="12.5" font-weight="700" fill="#1565c0">unverified_single_turn · 26,472</text>'
)
parts.append(
    f'<text x="1010" y="1520" text-anchor="middle" font-family="{FONT}" '
    f'font-size="12.5" font-weight="700" fill="#1565c0">explicit_multi_turn · 9,451</text>'
)

# branch section frames
parts.insert(0,
    f'<rect x="60" y="1548" width="480" height="640" rx="14" fill="#fafafa" '
    f'stroke="#bdbdbd" stroke-width="1.5" stroke-dasharray="8,6"/>'
    f'<text x="300" y="1578" text-anchor="middle" font-family="{FONT}" '
    f'font-size="15" font-weight="700" fill="#616161">单轮支线</text>'
)
parts.insert(1,
    f'<rect x="670" y="1548" width="480" height="640" rx="14" fill="#fafafa" '
    f'stroke="#bdbdbd" stroke-width="1.5" stroke-dasharray="8,6"/>'
    f'<text x="910" y="1578" text-anchor="middle" font-family="{FONT}" '
    f'font-size="15" font-weight="700" fill="#616161">多轮支线</text>'
)

# --- single branch
s6 = box(bx(S_CX, BW), 1596, BW, 80, [
    ("⑥ filter_single_turn_quality.py", 13.5, "bold", "#0d47a1"),
    "key = system_first_user_hash",
])
s6d = cyl(bx(S_CX, BDW), 1706, BDW, 62, [("exact_unique  12,391", 14, "bold", "#33691e")])
s7 = box(bx(S_CX, BW), 1798, BW, 80, [
    ("⑦ minhash_dedup.py", 13.5, "bold", "#0d47a1"),
    "6-gram · 512 perm · 阈值 0.85",
])
s7d = cyl(bx(S_CX, BDW), 1908, BDW, 62, [("minhash_dedup  7,983", 14, "bold", "#33691e")])
s8 = box(bx(S_CX, BW), 2000, BW, 80, [
    ("⑧ quality_filter.py", 13.5, "bold", "#0d47a1"),
    "单轮阈值 20 / 50,000",
])
s8d = cyl(bx(S_CX, BDW), 2110, BDW, 62, [("quality_kept  7,599", 14, "bold", "#1b5e20")], FINAL)

arrow((s6[4], s6[5]), (s6d[0], s6d[1] - 6))
arrow((s6d[4], s6d[5]), (s7[0], s7[1] - 6))
arrow((s7[4], s7[5]), (s7d[0], s7d[1] - 6))
arrow((s7d[4], s7d[5]), (s8[0], s8[1] - 6))
arrow((s8[4], s8[5]), (s8d[0], s8d[1] - 6))

for y, txt in ((1690, "−14,081  (-53.2%)"), (1892, "−4,408  (-35.6%)"), (2094, "−384  (-4.8%)")):
    parts.append(
        f'<text x="{S_CX + 205}" y="{y}" text-anchor="middle" font-family="{FONT}" '
        f'font-size="12" font-weight="700" fill="#c62828">{txt}</text>'
    )

# --- multi branch
m6 = box(bx(M_CX, BW), 1596, BW, 80, [
    ("⑥ 多轮精确去重  ⚠ 无脚本", 13.5, "bold", "#e65100"),
    "key = user_sequence_hash",
], WARN)
m6d = cyl(bx(M_CX, BDW), 1706, BDW, 62, [("exact_unique  2,827", 14, "bold", "#33691e")])
m7 = box(bx(M_CX, BW), 1798, BW, 80, [
    ("⑦ minhash_dedup.py", 13.5, "bold", "#0d47a1"),
    "同参数 · 189 簇 · 最大 65",
])
m7d = cyl(bx(M_CX, BDW), 1908, BDW, 62, [("minhash_dedup  1,997", 14, "bold", "#33691e")])
m8 = box(bx(M_CX, BW), 2000, BW, 80, [
    ("⑧ quality_filter.py", 13.5, "bold", "#0d47a1"),
    "多轮阈值 5 / 100 / 30,000",
])
m8d = cyl(bx(M_CX, BDW), 2110, BDW, 62, [("quality_kept  1,838", 14, "bold", "#1b5e20")], FINAL)

arrow((m6[4], m6[5]), (m6d[0], m6d[1] - 6))
arrow((m6d[4], m6d[5]), (m7[0], m7[1] - 6))
arrow((m7[4], m7[5]), (m7d[0], m7d[1] - 6))
arrow((m7d[4], m7d[5]), (m8[0], m8[1] - 6))
arrow((m8[4], m8[5]), (m8d[0], m8d[1] - 6))

for y, txt in ((1690, "−6,624  (-70.1%)"), (1892, "−830  (-29.4%)"), (2094, "−159  (-8.0%)")):
    parts.append(
        f'<text x="{M_CX + 205}" y="{y}" text-anchor="middle" font-family="{FONT}" '
        f'font-size="12" font-weight="700" fill="#c62828">{txt}</text>'
    )

# ----------------------------------------------------------------- final box
fin = box(1230, 2098, 290, 86, [
    ("最终 9,437 条", 17, "bold", "#1b5e20"),
    ("7,599 单轮 + 1,838 多轮", 12.5, "normal", "#2e7d32"),
    ("整体保留率 21.4%", 12.5, "normal", "#2e7d32"),
], FINAL)

parts.append(
    f'<path d="M {s8d[2]},{s8d[3]} L 600,{s8d[3]} L 600,2230 L 1230,2230 L 1230,{fin[5]}" '
    f'fill="none" stroke="#2e7d32" stroke-width="2.5" marker-end="url(#ahg)"/>'
)
arrow((m8d[2], m8d[3]), (fin[6] - 6, fin[3]), color="#2e7d32")

# ---------------------------------------------------------------- title/legend
header = (
    f'<text x="60" y="52" font-family="{FONT}" font-size="24" font-weight="700" '
    f'fill="#212121">用户 API 请求数据 · 清洗去重流程</text>'
    f'<text x="60" y="80" font-family="{FONT}" font-size="13.5" fill="#616161">'
    f'minicpm5-2b-0822-all-since-20260823-0907.exclude-aa-AAdabang · 44,014 → 9,437</text>'
)

legend_items = [
    ("处理脚本", PROC),
    ("数据文件", DATA),
    ("丢弃分支", DROP),
    ("最终产物", FINAL),
    ("待补脚本", WARN),
]
lg = [f'<text x="1180" y="132" font-family="{FONT}" font-size="13" font-weight="700" fill="#424242">图例</text>']
for i, (name, (f, s)) in enumerate(legend_items):
    y = 150 + i * 26
    lg.append(
        f'<rect x="1180" y="{y}" width="26" height="17" rx="4" fill="{f}" stroke="{s}" stroke-width="2"/>'
        f'<text x="1216" y="{y+13}" font-family="{FONT}" font-size="12.5" fill="#424242">{name}</text>'
    )

svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
<defs>
  <marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
    <path d="M 0 0 L 10 5 L 0 10 z" fill="#455a64"/>
  </marker>
  <marker id="ahr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
    <path d="M 0 0 L 10 5 L 0 10 z" fill="#c62828"/>
  </marker>
  <marker id="ahg" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
    <path d="M 0 0 L 10 5 L 0 10 z" fill="#2e7d32"/>
  </marker>
</defs>
<rect width="{W}" height="{H}" fill="#ffffff"/>
{header}
{chr(10).join(lg)}
{chr(10).join(parts)}
</svg>
"""

out = Path("/user/liuxinhang/projects/e2b-opencode-agent-evals/docs/data_pipeline.svg")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(svg, encoding="utf-8")
print(f"wrote {out}  ({len(svg)/1024:.1f} KB)")
