---
name: scifig-continuity-guard
description: 面向科研插图局部外科修改与多轮版本连续性锁护的高效工作流，覆盖历史底图回退仲裁、原生图像编辑联动像素配准硬锁、跨分辨率图例移植、SVG DOM 原位修补及 300 DPI 纯白交付审计。
---

# 科研插图局部外科修改与多轮版本锁护指南

## 零浪费执行纪律（目标 5–7 轮完成）

1. **禁止摸排与手写校验**：严禁对 `/skills/weekly-skill` 运行 `ls`/`find`/`grep`/`sed` 或打开 `scripts/*.py` 源码；严禁编写临时 `python3 -c` 脚本扫描像素、核对尺寸或重复审计，所有核验逻辑均内置在单条 CLI 命令中。
2. **严守步进衔接**：`apply-raster-ops`、`lock-continuity` 或 `patch-svg` 一旦返回 `"ok": true`，**下一轮必须直接运行 `finalize-delivery --autofix`**，禁止额外插入诊断回合。
3. **硬停机红线**：`finalize-delivery` 返回 `"ok": true` 且 `"stop_recommended": true` 后，**立刻终止全部工具调用**，直接回复简明中文交付摘要。

## 第一步：版本谱系仲裁与运行能力侦测

首轮执行谱系解析（若工具栏可见原生生图/改图工具，附加 `--native-available`）：

```bash
python3 -B /skills/weekly-skill/scripts/lineage_guard_cli.py inspect-lineage \
  --input-dir /input --work-dir /app/work
```

只读取 `/app/work/lineage_snapshot.json`、`/app/work/continuity_brief.md` 与 `/input/task.md`：
- 严格遵循显式历史回退指令（如回退至已确认版本 `v2`），绝不误选未确认草稿或驳回版。
- 区分“底图回退”与“从参考图提取局部图例植入当前底图”，确认保护区域、`protected_ids` 及 `output_contract`。

## 第二步：分模态执行局部编辑与连续性硬锁

### 场景 A：SVG 矢量图（一行直接修补）
当权威底图为 `.svg` 时，直接以 `--case` 驱动白名单 DOM 修补（自动识别底图版本、读取 `edits` 与 `protected_ids`、归档无损 `parent_<ver>.svg`、校核未动节点零篡改并导出 300 DPI 纯白预览图）：

```bash
python3 -B /skills/weekly-skill/scripts/lineage_guard_cli.py patch-svg \
  --case /input/case.json --work-dir /app/work --out-dir /app/output
```

### 场景 B：位图通道 A（原生生图/改图优先 + 强制配准锁）
若运行环境或工具集具备图像编辑模型，且任务涉及真实材质质感、三维形态或语义级局部重绘，依 `/app/work/continuity_brief.md` 四段式蓝图生成 `/app/work/raw_candidate.png`，随后**立即**执行黑边裁除、NCC 亚像素配准与两阶段有机掩膜锁定（多轮追加 `--prior-audit`，无显式框时加 `--auto-diff`）：

```bash
python3 -B /skills/weekly-skill/scripts/lineage_guard_cli.py lock-continuity \
  --base <权威底图> --candidate /app/work/raw_candidate.png \
  --target /app/work/target_regions.json --protected /app/work/protected_regions.json \
  --out /app/output/figure.png --audit-out /app/work/lock_audit.json
```

### 场景 C：位图通道 B（跨分辨率图例移植与离线外科算子）
针对历史参考图精确图例移植（`transplant`：推荐 `fit_mode="contain"`、`trim_src_margin=true`、`bg_match="sample_border"`、`clear_dst_first=true`），或保墨迹换色（`recolor`）、五类材质（`material`）、2 倍抗锯齿几何（`shape`）、擦除（`erase`）、WCAG ≥ 4.5:1 标注（`label`）及箭头（`arrow`），写入 `/app/work/ops.json` 后运行：

```bash
python3 -B /skills/weekly-skill/scripts/lineage_guard_cli.py apply-raster-ops \
  --base <权威底图> --reference <参考图路径> --ops /app/work/ops.json \
  --protected /app/work/protected_regions.json \
  --out /app/output/figure.png --audit-out /app/work/lock_audit.json
```

详细算子字段与 SVG 白名单规则按需查阅 `references/LINEAGE_AND_PIXEL_LOCK.md` 与 `references/SURGICAL_OPS_AND_AUDIT.md`。

## 第三步：终验封装与立即收尾

编辑命令返回 `"ok": true` 后，紧接着下一轮直接封装交付物（自动核验 RGB/300 DPI/零漂移，在 `/app/output/` 写出无缺字 `before_after.png`、中文 `changes.md`、`version_manifest.json`、`continuity_audit.json` 与契约对齐的 `result.json`）：

```bash
python3 -B /skills/weekly-skill/scripts/lineage_guard_cli.py finalize-delivery \
  --input-dir /input --output-dir /app/output --work-dir /app/work --autofix
```

- 收到 `"ok": true` 且 `"stop_recommended": true` 后**立刻停止一切工具调用**，输出简明中文总结结束任务。
- 若遇目录缺失、空契约或底图损坏，改跑 `safe-run` 以 `rc=0` 诚实返回 `status: "insufficient_input"`，绝不伪造数据。
