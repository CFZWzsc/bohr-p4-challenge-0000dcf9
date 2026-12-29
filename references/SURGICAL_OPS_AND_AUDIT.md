# 确定性位图算子、SVG 外科修补与终验审计规范

本文档列出 `scripts/lineage_guard_cli.py` 支持的算子 JSON 结构、SVG 范围保护规则及 Stage-2 交付审计标准。

## 1. 通道 B 确定性位图算子（`apply-raster-ops`）

`--ops` 可传入 JSON 文件路径或内联 JSON 数组，坐标均同时支持像素 `[x0,y0,x1,y1]` 与归一化 `[0..1]` 比例：

| 算子 `op` | 核心字段 | 说明与保真约束 |
|---|---|---|
| `transplant` | `src_bbox`, `dst_bbox`, `fit_mode`, `bg_match`, `trim_src_margin`, `clear_dst_first`, `feather_px` | 跨分辨率历史图例/组件精确移植；默认 `fit_mode="contain"` 保持长宽比，`clear_dst_first=true` 先按周边采样色清空旧图例残影再居中植入 |
| `recolor` | `bbox`/`norm_bbox`, `target_color`, `source_hue_range`, `strength` | HSV/亮度保持换色，自动保护深色墨线/轮廓与纯白背景底纸 |
| `material` | `bbox`/`norm_bbox`, `material` (`metallic`/`glossy`/`matte`/`ceramic`/`glass`) | 仅作用于前景非白非墨迹像素，叠加定向光影与高光质感 |
| `shape` | `bbox`/`norm_bbox`, `shape` (`rounded_rect`/`ellipse`/`circle`/`hexagon`/`diamond`/`rect`), `fill`, `stroke` | 2 倍超采样抗锯齿绘制并 Lanczos 下采样回填 |
| `erase` | `bbox`/`norm_bbox`, `fill`(可选) | 以周边采样中位背景色洁净擦除局部对象 |
| `label` | `bbox`/`norm_bbox`, `text`, `color`, `font_size`, `clear_bg` | 自动检索系统 CJK/Latin 字体，强制校验 WCAG 对比度 ≥ 4.5:1（拦截白底 `#E69F00/#56B4E9/#F0E442` 并自动加深） |
| `arrow` | `start`, `end`, `color`, `width`, `head_size` | 2 倍超采样抗锯齿科研指示箭头 |

## 2. SVG 矢量 DOM 外科修补（`patch-svg`）

仅放行四类可审计原子操作：
- `replace_text`：按 `target_id` 或 `match_text` 原位替换文本内容，保留字号与样式；
- `set_attr`：仅允许修改白名单视觉/几何属性，禁止篡改根 `<svg>` 的 `width`/`height`/`viewBox`；
- `replace_style`：精准更新内联 `style` 中的指定 CSS 键值，不破坏其余样式；
- `replace_node`：替换指定 `<g>` 容器的内部子片段，同时锁定外层节点 ID 与画布尺寸。

凡遇到结构删除（如 `delete_node`）、画布缩放或命中 `--protected-ids` / `--prior-audit` 的请求，脚本均如实拒绝并写入 `refused_ops`，绝不静默删改父图。预览栅格化依次采用 `cairosvg -> fitz -> rsvg-convert -> Pillow 2x` 兜底链，统一输出 300 DPI 纯白 RGB 图像，并核查可编辑 `<text>` 节点数量未退化为路径轮廓。

## 3. Stage-2 终验与契约对齐（`finalize-delivery --autofix`）

1. **落盘图像核验**：检查 `figure.png` 存在且非空、尺寸与权威底图严格一致、色彩空间为纯白 RGB、DPI ≥ 300（`--autofix` 可自动修正 RGBA 透明通道与低 DPI 头信息），复核 `outside == 0`、`protected == 0`、`SSIM == 1.0`、`MAE == 0.0` 与无边缘裁切。
2. **零缺字对照图（`before_after.png`）**：检测容器字体实际 CJK 字形覆盖情况；有中文字体时输出中文图题与指标页脚，仅含西文字体时自动切换精炼英文标签，杜绝 `□□□` 豆腐块。图中以高对比 `[E]`（深红）与 `[P]`（深蓝）框注编辑区与保护区。
3. **修改记录与契约封装**：若 `/app/output/changes.md` 尚未由智能体撰写（或不足 120 字节），自动生成结构化中文修改记录与 `/app/work/version_manifest.json`（含全产物 SHA-256）；将 `output_contract` 全部键映射至 `/app/output/result.json` 顶层，写入 `inherited: true`、`version_inherited: true` 与 `status: "success"`，严格控体于 20.5 KB 以内。
