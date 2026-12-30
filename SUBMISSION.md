# 提交说明：科研插图局部修改与多轮版本保险库（Figure Revision Vault）

## 好任务

科研插图在论文投稿、返修与组会评审阶段往往需要经历连续多轮局部修订——例如将某条反应路径的催化剂标签替换为新合金体系、更换某一子图对象的材质或配色、或是从历史版本中抽取标准图例并跨分辨率植入当前定稿。实际工作流中反复暴露出三类高频痛点：

1. **局部改动牵连全局漂移**：通用修图或重绘容易导致未点名子图、坐标刻度、文字标签或实验曲线出现微小位移与像素污染，破坏科学插图的严谨性。
2. **多轮迭代选错父底图与回滚丢失**：目录中并存 `v1`、`v2`、未确认草稿 `v3_draft` 与参考图 `reference.png` 时，容易误选草稿作为底图，或误退回早期版本导致前轮已确认修改被悄悄覆盖。
3. **交付元数据哈希错位与推理超长截断**：传统多回合链路若将汇总元数据拖到最后由大模型手写，极易在长推理预算下触发截断，且修改记录、版本清单与主结果文件互相引用时会产生 SHA-256 不一致。

本 Skill 聚焦科研插图在**位图（PNG/JPG/TIFF/WEBP）**与**可编辑矢量（SVG）**双模态下的精准局部修改与连续版本锁护。典型输入包括多版本底图与参考素材、版本账本（`versions.json`）、能力边界清单（`capability_scope.json`）、修改说明（`task.md`）及输出契约（`case.json` / `input.json`）；期望产出为 300 DPI 纯白底 RGB 修订图稿、带局部放大对比条与零缺字标注的对照图、严格遵循五层无环溯源关系的审计与版本清单、规范中文修改记录及契约对齐的紧凑 `result.json`。对于整图成组文字重排、跨语种整体排版，以及需要凭空编造原图不存在的实验数据或显微细节的请求，本 Skill 明确界定为越界并如实拒答或提示边界。

## 好作品

本包采用**首轮确定性完整闭环 + 非破坏性微调叠加（Turn-1 Deterministic Vault）**架构，根目录由入口指令 `SKILL.md` 统领，核心模块均位于 `scripts/revision_vault/` 下，由唯一命令行入口 `scripts/vault_cli.py` 调度：

- **`SKILL.md` 与 `environment/resources.yaml`**：将执行流程收敛为清晰的四步协作节拍——首轮单命令 `run-all` 即刻端到端生成全部交付物与 `result.json`，同时输出不超过 4.5 KB 的精炼简报 `/app/work/brief.md`；次轮按需审阅简报；第三轮仅在需要精细微调或接入原生修图候选图时写入极小叠加文件 `/app/work/agent_overlay.json`（上限 2.5 KB）；末轮 `finalize --autofix` 非破坏性合并有效叠加并重算五层哈希，若叠加文件缺失、为空或因截断损坏，则完好保留首轮交付物并以退出码 `0` 收尾。
- **`topology.py`（四拓扑自动发现与谱系仲裁器）**：统一识别 `/input/case.json`、`/input/input.json`、`environment/cases/C01/input.json`（含无 `case.json` 的裸 `original.png + task.md` 目录）以及显式 CLI 参数四类入口；解析多格式 `versions.json` 与 `task.md` 回溯指令，将未确认或被驳回的新版本隔离至唯一 DAG 节点编号（如 `v3-draft-quarantined`），确保交付版本的 `parent_id` 严格指向权威父版；并对祖先版与父版自动执行像素差分以发现前轮隐式已确认区域；同时脱敏探测运行环境生图能力，严格屏蔽非凭证路径类环境变量。
- **`svg_surgeon.py`（字节区间原位 SVG 手术与四级渲染链）**：基于精确字符区间对目标元素执行 `replace_text`、`set_attr`、`replace_style`、`replace_node` 四类白名单操作，拒绝删除、画布缩放、平移变换与锁定节点（及其后代）篡改；无损归档 `parent_<ver>.svg`，校验未动字节保持率与未涉及节点规范哈希前后完全一致，并通过 `cairosvg → fitz → rsvg-convert → Pillow 2x` 矢量解释链（含纯标准库兜底）渲染 300 DPI 纯白预览图。
- **`raster_vault.py` 与 `diff_board.py`（七类离线外科算子、配准硬锁与零缺字对照图）**：支持跨分辨率参考图例移植（抗拉伸、自动清底与边界裁切）、保深色墨迹换色、七种表面材质着色、双倍抗锯齿几何替换、擦除、WCAG 对比度自检标注及箭头绘制；配准锁自动裁除原生生图留白条、以归一化互相关估计并消除平移漂移，结合显式修改框或双阶段有机轮廓聚类，在数学上锁定框外、保护区与 `--prior-audit` 多轮继承区零像素变化（`SSIM=1.0`、`PSNR="inf"`、`MAE=0.0`），并计算目标区 `CIE76 ΔE` 均值与分位数；对照图合成器通过字形墨迹覆检确认可用中文字体（缺失时自动回退无缺字英文标签），附 `[E]`/`[P]` 框与主修改区局部放大条。
- **`dag_emitter.py`（五层无环溯源与多态契约封装）**：按严格单向层级依次落盘 Layer 1 图稿与矢量 -> Layer 2 `continuity_audit.json` -> Layer 3 `version_manifest.json` -> Layer 4 五表中文 `changes.md`（锁定前 3 层精确字节数与完整 SHA-256，逐项核验 `forbidden_operations` 且无空数组字面量）-> Layer 5 压缩版 `result.json`（自动适配 `path_object`、`flat_descriptor`、`envelope` 契约及状态枚举，确保纯文件名无宿主机路径泄漏）。
- **`assets/`、`references/` 与 `examples/`**：提供微调叠加与版本清单 JSON Schema、两份按需查阅的协议参考文档，以及涵盖催化反应 SVG 与拉曼光谱位图回溯移植的两套独立演示样例。

复用至新案例时，仅需将新案例置于标准输入目录并执行 `python3 -B /skills/weekly-skill/scripts/vault_cli.py run-all --input /input --work /app/work --out /app/output` 即可在首轮获得完整闭环产物。

## 好效果

我们在本地离线环境中对本 Skill 完成了多维度实测验证（全部基于真实代码运行，不编造未执行基准）：

1. **内置自动化自检（`vault_cli.py --selftest`）**：覆盖 32 项断言并全部通过，包括 SVG 首轮独立闭环（字节保真率达标、零删除/零意外篡改、`parent_v2.svg` 逐字节一致、2x 渲染坐标映射与非空白放大条核验、无虚构色差指标）、受保护节点与删除指令拒答、位图历史版本回溯（锁定 `v2` 并隔离 `v3_draft` 为 `v3-draft-quarantined`、`delivered_revision.parent_id == "v2"`）、跨分辨率图例移植硬锁（`SSIM=1.0`、`PSNR="inf"`、`MAE=0.0`、`outside=0`、`protected=0`）、五层无环 DAG 跨文件 SHA-256 比特一致、多轮 `--prior-audit` 连续锁护、四类目录拓扑与同级 `input` 自动识别、坏图/畸形 XML 安全降级，以及三态异常输入（缺目录、空 `{}`、损坏 JSON、截断 PNG、残缺 SVG）安全返回 `rc=0` 与零宿主机路径泄漏。
2. **微调叠加容错实测**：验证了第三轮 `/app/work/agent_overlay.json` 缺失、空白及半截损坏 JSON 三种场景下，`finalize --autofix` 均能保持首轮生成的 `result.json` 逐字节无损；写入合法中文微调叠加后能正确重新封装并同步刷新全部五层哈希。
3. **双模态独立样例首轮实跑**：在自建的 `examples/catalysis_reactor_svg/`（SVG 连续版本样例）与 `examples/spectroscopy_raster_demo/`（含 `v1`/`v2`/`v3_draft`/`reference.png` 的位图回溯与跨分辨率移植样例）上直接运行 `run-all`，无需人工干预即一次性产出全部契约文件，`/app/work/brief.md` 体积控制在 4.5 KB 以内，`result.json` 体积稳定低于 7.3 KB。
4. **已知局限与边界**：在完全缺少系统 CJK 字体且无第三方渲染库（`cairosvg`/`fitz`/`rsvg-convert`）的极简环境中，SVG 预览依赖 Pillow 矢量解释器且对照图自动降级为无缺字英文标注；对于高度复杂、未提供精确坐标且需要逼真三维光影重绘的位图任务，纯离线算子只能提供结构化局部修改，更佳视觉融合仍需依赖运行环境原生图像编辑模型配合本 Skill 的 `agent_overlay.json` 与硬像素锁机制。
