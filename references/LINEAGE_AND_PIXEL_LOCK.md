# 版本谱系判定与像素级连续性锁定细则

本文档补充说明 `scripts/lineage_guard_cli.py` 在版本溯源、运行能力探测、平移配准与多轮掩膜继承中的精确决策规则。

## 1. 权威底图仲裁顺序

`inspect-lineage` 按如下严格优先级确定唯一权威底图：
1. **显式历史回退指令**：当 `/input/task.md` 明确写明“回退到 `v2` / 基于 `v2` 作为底图 / revert to `v2`”时，直接锁定该版本；同时自动区分“从 `reference.png` 提取局部图例替换当前图”这一参考素材语义，避免误把参考图整体当作底图。
2. **`versions.json` 指定版本**：兼容列表、字典映射、嵌套 `versions`/`history`/`lineage`、`selected_version`/`current_version`/`is_current` 等多类结构；跳过标记为 `draft`、`rejected`、`unconfirmed`、`abandoned` 的草稿。
3. **最新已确认版本**：按轮次序号取最高已确认版本，并提取各确认节点的 `confirmed_edits` 与 `protected_regions` 形成继承清单。
4. **常规命名回退**：按 `current.png > base.png > figure.png > *.svg` 选取，主动避开 `reference.png` 与 `draft` 文件。

## 2. 脱敏运行环境探测

`RuntimeResourceScanner` 依次巡检 `/app/environment/resources.yaml`、`/environment/resources.yaml`、`/input/environment/resources.yaml`、`/workspace/environment/resources.yaml` 以及 `environment/common/*`，并仅检索环境变量**键名**（绝不读取或打印任何密钥值，对 YAML 中的 `api_key/token/secret` 字段强制脱敏为 `<REDACTED>`）。探测结果不硬编码关闭原生生图通道，若智能体工具集自身包含图像编辑工具，传入 `--native-available` 即可优先进入通道 A。

## 3. 通道 A 配准与两阶段有机掩膜锁定

调用 `lock-continuity` 时依次执行四个数学约束阶段：
1. **边缘留白/黑边剥离**：检测候选图四周低方差纯色条，结合底图长宽比自动裁除后再以 Lanczos 恢复与底图严格一致的 `(W, H)`。
2. **归一化互相关（NCC）亚像素配准**：屏蔽目标编辑区后在 `[-12, +12]` px 范围内由粗到精搜索最大互相关位移，并通过抛物线插值估计亚像素偏移 `(dx, dy)`；仅当位移确实提升互相关时才执行仿射校正，避免对已对齐图像造成二次重采样模糊。
3. **绝对优先级保护扣除**：构造 `protected_mask = explicit_protected | union(prior_audit_masks)`，并强制 `effective_allowed = allowed_mask & (~protected_mask)`。任何目标框与保护区或前轮修改区重叠的部分一律由保护方胜出。
4. **两阶段有机羽化合成**：在 `effective_allowed` 内部滤除微小底噪（保留原始纯白纸底），对实质变更区域施加柔和羽化并在外部硬截断置零；最终将 `~effective_allowed` 像素按字节直接回填底图数组，从数学上保证：
   - `outside_changed_pixels == 0`
   - `protected_changed_pixels == 0`
   - `prior_inherited_changed_pixels == 0`
   - `untouched_mae == 0.0` 且 `untouched_ssim == 1.0`
   - 同时计算目标区真实 CIE76 $\Delta E$（均值与 P95）确认修改切实生效。

## 4. 连续多轮链式保护（`--prior-audit`）

每轮 `lock-continuity` 或 `apply-raster-ops` 均会在 `/app/work/` 下写出 `lock_audit.json` 及对应的精确二值掩膜图 `*.edited_mask.png`。下一轮调用时重复传入 `--prior-audit /app/work/r1_audit.json`，即可把第 1 轮的全部实际改动像素自动并入第 2 轮的不可变保护集，彻底杜绝多轮修改相互覆盖。
