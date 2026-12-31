# 提交说明：科研插图三阶段局部修订与未改区硬锁保险库（Figure Revision Vault）

## 好任务

科研插图在论文返修、答辩迭代与组会审校期间，常需围绕既有成图执行多轮精细局部修订——例如替换单一反应节点标签、微调某一子图对象的材质与配色、或从历史参考图中跨分辨率提取标准图例植入当前权威版本。真实工作流反复出现三类痛点：

1. **生成式修图带来全局像素漂移**：原生图像编辑模型在重绘目标对象时，容易顺带改变周边背景色偏、坐标刻度、文字清晰度或前轮已确认的标注框，违背科研图稿严谨性。
2. **多版本混杂误选草稿与回滚丢失**：当目录同时存放 `v1`、`v2`、未确认草稿 `draft_v3` 与跨分辨率参考图 `reference.png` 时，容易错选废弃草稿或误回退覆盖前轮已确认修改。
3. **跨文件校验哈希错位与异常媒体崩溃**：当修改记录、版本谱系图与最终结果文件存在循环引用或输入遇截断图片、残缺 SVG 时，常导致 SHA-256 不一致或非零异常退出。

本 Skill 聚焦科研插图在**位图（PNG/JPG/TIFF/WEBP）**与**矢量（SVG）**双模态下的精准局部修改与多轮谱系锁护。典型输入包含多版本底图、参考图、`versions.json`、`capability_scope.json`、`task.md` 及 `case.json`；期望产出为严格 `300 DPI` 纯白底无透明通道非空白 RGB 图稿、无损修订矢量与原样父版归档、带局部放大对比条与无缺字外置徽章的 `before_after.png`、五层无环谱系产物（`continuity_audit.json`、`version_manifest.json`、`lineage_dag.json`、五表中文 `changes.md`）以及契约对齐的紧凑 `result.json`。对于整图成组文字重排、跨语种重排，以及需要凭空编造实验曲线或显微纹理的越界请求，本 Skill 明确界定边界并如实拒答。

## 好作品

本包采用**三阶段原生优先 + 未修改区硬掩膜像素锁（Three-Stage Native Priority + Unedited Mask Pixel Lock）**架构，由根目录 `SKILL.md` 统领，核心模块位于 `scripts/revision_vault/`，通过统一命令行入口 `scripts/vault_cli.py`（顶层 `try/except` 兜底退出码 `0`）驱动三步流转：

- **第一阶段 `probe`（谱系重建、未改区硬掩膜与首轮完备基线交付）**：由 `topology.py` 自动识别四类输入拓扑及同级 `input` 回退路径，先校验位图 PIL 解码完整性与 SVG XML 结构合法性（截断坏图与残缺 SVG 直接安全降级为 `insufficient_input`）；随后解析多格式 `versions.json`、`capability_scope.json` 与 `task.md` 回溯指令，将未确认或被驳回草稿隔离至唯一 DAG 节点编号（如 `v3-draft-quarantined`），并对祖先版与权威父版执行差分自动发现前轮已确认区。由 `raster_vault.py` 的 `UneditedMaskBuilder` 输出精确同尺寸单通道掩膜 `/app/work/c000_unedited_mask.png`（`255` 锁定未改区与保护区、`0` 仅开放目标编辑框）与 `/app/work/c000_mask_spec.json`，动态探查 `resources.yaml` 及 `GEMINI_API_KEY`、`GOOGLE_API_KEY`、`OPENAI_API_KEY`、`BOHR_IMGGEN_*`、`IMAGE_GEN_*` 等多模态环境变量（全程脱敏不泄漏密钥）并写入紧凑简报 `/app/work/c000_probe_brief.md`（上限 `4.5 KB`），同时在首轮立即完成确定性基线局部修改与未改区硬掩膜像素锁（或无损 SVG 原位 DOM 手术），直接落盘 `300 DPI` 纯白非空白 `figure.png`、`before_after.png`、五层无环谱系与完备 `/app/output/result.json`（`status="success"`）。
- **第二阶段可选升级（原生生图工具优先 + 精炼指令微调）**：智能体读取 `/app/work/c000_probe_brief.md` 后按运行环境动态分流——位图任务若当前会话暴露任意原生图像编辑工具，**优先调用原生模型**仅编辑指定目标区域并保存至 `/app/work/c000_native_canvas.png`；若无原生修图工具，可直接沿用首轮已验证基线，或写出精炼 `/app/work/c000_edit_directive.json`（上限 `8.5 KB`）补充中文修订说明与微调算子并可选运行 `compose-fallback`。针对 SVG 输入，首轮已完成无损原位 DOM 手术（`svg_surgeon.py` 白名单限制 `replace_text`/`set_attr`/`replace_style`/`replace_node`，拒绝删除、缩放、平移及锁定节点篡改，保留精确 `parent_<ver>.svg` 归档），第二阶段仅按需微调指令或补充说明。
- **第三阶段 `finalize --autofix`（未改区硬掩膜像素锁与无损兜底终结）**：`MaskLockEngine` 读取并校验 `/app/work/c000_native_canvas.png`（自动依据状态哈希区分原生生图与离线兜底来源），执行留白裁剪与误差门控 NCC 平移配准，再依据 `/app/work/c000_unedited_mask.png` 与所有保护框/多轮继承框（`c000_round*_lock.json`），将全部未改区与保护区逐像素按权威父底图原字节硬锁复原——即便第二阶段使用了带全局色偏或保护区误涂的生成式修图结果，最终交付图仍在数学上保证 `untouched_ssim == 1.0`、`untouched_psnr_db == "inf"`、`untouched_mae == 0.0`、`outside_changed_pixels == 0`、`protected_changed_pixels == 0`、`prior_inherited_changed_pixels == 0`，并实盘核验 `300 DPI` 纯白 RGB 非空白属性。若 `/app/work/c000_native_canvas.png` 或 `/app/work/c000_edit_directive.json` 缺失、为空或为损坏 JSON，`finalize --autofix` 自动无损保留首轮已验证的 `status="success"` 全部交付物并以 `rc=0` 安全结束。随后 `diff_board.py` 合成含双倍坐标系对齐（SVG）、IoU 去重外置徽章 `[E]`/`[P]` 与主修改区局部放大条的零缺字 `before_after.png`，`dag_emitter.py` 按严格单向顺序落盘 Layer 1–5 五层无环产物并输出标准停机信号。

复用至新案例时，只需按 `SKILL.md` 顺序执行 `probe` -> 可选原生修图/指令微调 -> `finalize --autofix`，即可在 2–3 步内快速收敛。

## 好效果

我们在本地离线环境中对本 Skill 完成了完整端到端与边界实测（仅记录实际执行的本地验证，不虚构外部评测分数）：

1. **自动化自检套件（`vault_cli.py --selftest`）**：覆盖全链路断言并 100% 通过，重点验证了：
   - **首轮独立完备交付与无损 `finalize --autofix` 验证**：位图与矢量样例仅运行 `probe`（0 轮 LLM）即可直接落盘 `status="success"` 的完备 `result.json`、`300 DPI` 纯白 RGB 非空白 `figure.png` 与五层零错位 DAG，同时生成 `c000_unedited_mask.png`（验证未改区与保护区为 `255`、目标区为 `0`）、`c000_mask_spec.json` 与 `<= 4.5 KB` 的 `c000_probe_brief.md`；在补充文件缺失、空文件及损坏 JSON + 损坏 PNG 压测下运行 `finalize --autofix` 均原样保真首轮产出并以 `rc=0` 安全结束；同时验证动态嗅探 `GEMINI_API_KEY` 环境变量且脱敏不泄漏原始密钥。
   - **带噪声生成式画布硬锁压测**：模拟原生生图模型在修改目标区的同时向全图注入全局色偏并严重涂抹受保护的 Panel B，执行 `finalize` 后验证识别为 `native_imggen+unedited_mask_lock`，实测非目标区与保护区像素漂移全部归零（`SSIM=1.0`、`PSNR="inf"`、`MAE=0.0`、`outside=0`、`protected=0`、`prior=0`），目标区改动有效且交付 PNG 通过 `300 DPI` 纯白 RGB 非空白核验。
   - **离线兜底与 SVG 无损多轮闭环**：验证历史版本回溯锁定 `v2`、隔离 `v3_draft`/`draft_v3` 为 `v3-draft-quarantined`、`delivered_revision.parent_id == "v2"`；验证 SVG 未动字节保持率、零删除/零意外篡改、受保护节点与删除指令拒答、双倍渲染坐标缩放与非空白放大条，以及五层无环产物（含 `lineage_dag.json` 与 `version_manifest.json`）跨文件 SHA-256 与精确字节数零错位。
   - **三态与损坏媒体容错**：验证缺目录、空 `{}`、损坏 JSON、截断 PNG、残缺 SVG XML、截断 `c000_edit_directive.json` 与缺参 `finalize` 均以 `rc=0` 安全退出，零宿主机路径泄漏且绝不覆盖已有合法 `status="success"` 产物。
2. **双模态基准案例端到端实跑与人工目视复检**：在矢量多轮修订案例与跨分辨率历史图例回溯案例上分别跑通完整三阶段命令行流程，并直接目视核查了生成的 `figure.png` 与 `before_after.png`，确认图例替换清晰无重影、受保护子图原样保留、外置 `[E]`/`[P]` 徽章无遮挡、底部局部放大条与中文底栏排版干净。
3. **已知限制与适用边界**：在无系统 CJK 字体且缺少第三方 SVG 渲染库的极简环境中，SVG 预览依赖 Pillow 矢量解释器且对照图自动降级为无缺字英文标签；对于未给出坐标且要求逼真三维光影材质重绘的位图任务，若运行环境无原生图像编辑模型，离线外科算子仅能提供结构化局部着色与图形替换，更佳写实融合仍需借助原生模型并配合本 Skill 的未改区硬掩膜像素锁。
