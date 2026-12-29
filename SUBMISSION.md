# 作品提交说明

## 好任务

科研插图在论文审稿与反复返修中，最常遭遇两类棘手风险：一是局部换色、材质重绘、几何微调或历史图例移植时，模型顺带改变坐标轴、实验数据曲线或未授权区域，破坏论文图件的科学严谨性；二是经历多轮迭代或需要回退到某一历史已确认版本时，容易误选草稿文件或覆盖前序轮次已定稿的细节。

本 Skill（`scifig-continuity-guard`）面向科研插图**单轮与多轮局部修改及版本连续性保护**场景，适用于具备底图、修改说明、保护范围声明、版本谱系清单（`versions.json`）及可选参考素材图（如历史版本 `reference.png`）的位图（PNG/JPG/TIFF）与矢量图（SVG）案例，按 `output_contract` 交付真实成图（如 `figure.png`）、修改前后对照图（`before_after.png`）、中文修改记录（`changes.md`）与合规 `result.json`。对于超出本题边界的成组跨语种文字重排、整图重新设计，以及企图凭空捏造实验数据的请求，本技能予以明确界定并拒绝对受保护节点或画布尺寸实施越界操作。

## 好作品

整体架构由入口文档、配置清单、两份技术参考及五模块面向对象 Python 套件组成，全部为纯 UTF-8 文本文件且所有可选第三方库均做安全导入回退：

- **入口与配置**：`SKILL.md` 以四步闭环串起“谱系侦测 -> 坐标标定 -> 双通道编辑与硬锁 -> 终验封装与硬停止”，配合 `environment/resources.yaml` 及 `references/LINEAGE_AND_PIXEL_LOCK.md`、`references/SURGICAL_OPS_AND_AUDIT.md` 明确各阶段入参、红线与停机判据。
- **谱系仲裁与脱敏侦测（`scripts/continuity_suite/lineage_resolver.py`）**：兼容多格式 `versions.json`，严格落实任务书中的历史版本回退指令并自动跳过草稿/驳回版本；准确区分“整图底图回退”与“跨分辨率参考图局部图例移植”；巡检容器 `resources.yaml`、`environment/common/*` 及环境变量键名（严禁读取或输出任何密钥值）以动态判别原生生图能力，并生成 `/app/work/continuity_brief.md` 四段式生图蓝图。
- **双通道像素引擎（`scripts/continuity_suite/pixel_compositor.py`）**：通道 A 承接容器原生改图模型产出，自动剥离异常留白/黑边、以粗到精归一化互相关（NCC）校正 1–12 px 全局平移并执行两阶段有机轮廓掩膜硬锁，强制保护区与 `--prior-audit` 前轮掩膜拥有绝对优先权；通道 B 提供跨分辨率长宽比保持图例移植（`transplant`）、保墨迹换色（`recolor`）、五类材质光影（`material`）、2 倍超采样几何重绘（`shape`）、擦除（`erase`）、WCAG ≥ 4.5:1 对比度兜底标注（`label`）及箭头（`arrow`），并实时输出 CIE76 ΔE、SSIM 与 MAE 量化指标。
- **矢量外科引擎（`scripts/continuity_suite/vector_surgeon.py`）**：仅放行 `replace_text`/`set_attr`/`replace_style`/`replace_node` 四类白名单操作，对越界删除、画布缩放及受保护节点修改诚实拒批，校验父 SVG 字节不变与可编辑 `<text>` 保留，并以 `cairosvg -> fitz -> rsvg-convert -> Pillow 2x` 兜底链渲染 300 DPI 纯白预览。
- **落盘终验与统一入口（`scripts/continuity_suite/delivery_auditor.py`、`scripts/lineage_guard_cli.py`）**：自动识别容器字体是否覆盖 CJK 字形以杜绝 `before_after.png` 缺字乱码，按需补齐中文 `changes.md` 与 `version_manifest.json`，将 `output_contract` 全部键映射至 `result.json` 顶层并控体于 20.5 KB 以内，同时限制命令行标准输出不超过 2 KB。

## 好效果

我们在隔离工作区使用自建多分辨率合成样例与公开案例契约结构完成了全链路离线验证（不捏造线上评测分）：

1. **内置 17 项单元与集成自检（`lineage_guard_cli.py --selftest`）**：17/17 全部通过，覆盖多格式与扁平 `versions.json` 历史回退与草稿隔离（含清洁 `rollback_reason` 与 `quarantined_versions`）、`protected_ids` 合并与真实缩放保护框提取、脱敏运行环境探测、`900×600` 对 `600×400` 跨分辨率图例移植、带平移漂移与暗色黑边的通道 A 配准硬锁、两轮链式 `--prior-audit` 防回归保护、材质渲染与白底 `#F0E442` WCAG ≥ 4.5:1 自动加深、SVG 原始 UTF-8 跨度保留修补（`byte_preservation_ratio >= 0.985`）与 `patch-svg --case` 自动化驱动（含 `parent_v2.svg` 无损归档、未动节点 SHA-256 比特一致核验、完整 ΔE 分布及 `/app/output/version_manifest.json`、`/app/output/continuity_audit.json` 与全量产物表 `changes.md` 落盘）、超大契约 20.5 KB 合法 JSON 压缩、零宿主机路径与零悬空 work 路径检查、合法 `status` 枚举校验及缺失/空契约降级。
2. **6 组端到端命令行与三态健壮性烟测**：在 `1800×1200` 当前底图配 `1350×900` 历史参考图的图例替换场景中，交付 `figure.png`（1800×1200 RGB 300 DPI）、`before_after.png`（中文零缺字，单框 `[E]` 与 `[P1]/[P2]` 标注清晰）、`changes.md` 及 `result.json`（约 1.3 KB），实现非目标区漂移 `0 px`、保护区漂移 `0 px`、`untouched_ssim = 1.0`、`untouched_mae = 0.0`、目标区均值 CIE76 `ΔE ≈ 59.0`；两轮通道 A 实测准确恢复 `(-6.0, +5.0)` px 平移且第二轮前序继承漂移为 `0 px`；缺失目录、空 `{}` 契约及损坏图片输入均以 `rc = 0` 诚实返回 `status = "insufficient_input"`。
3. **已知局限与边界**：当离线容器未暴露原生图像编辑模型时，通道 B 对高度逼真的三维写实生物/显微纹理重绘能力有限，更适合图例移植、换色、基础材质光影与几何/标注修补；若外部生图模型引入剧烈非刚性透视形变（而非刚性平移），NCC 配准可能无法完全消除局部几何偏移，此时应缩小提示词变动范围或回退至精确区域移植。
