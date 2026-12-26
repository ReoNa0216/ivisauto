# ivisauto · IVIS 活体成像自动分析与交互复核工作台

`ivisauto` 面向使用 **IVIS Spectrum**（Living Image）的实验室。它以纯 Python 直接读取采集目录中的白光图、荧光/生物发光图与 `ClickInfo.txt` 物理定标参数，自动提议样本与背景 ROI，输出同通道共享色标的组图与定量报表，并提供本机离线浏览器 **ROI 微调工作台** 与 **Living Image 4.8.4 双向复核**能力。

---

## 一、两步安装（开箱即用）

需要 **Python 3.10 及以上**（推荐使用已有科学计算环境或新建 Conda 环境）。

1. **下拉仓库并进入目录**：

   ```powershell
   git clone https://github.com/ReoNa0216/ivisauto.git
   cd ivisauto
   ```

2. **一键安装引擎与两套 AI Skill**（在准备使用的 Python / Conda 环境中运行）：

   **Windows PowerShell**

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_skill.ps1
   ```

   **macOS / Linux**

   ```sh
   sh scripts/install_skill.sh
   ```

   脚本以可编辑模式安装 `ivisauto` 及其 Python 依赖，并同步两套互补的 AI Skill。

   - [`live-image-analysis`](skill/SKILL.md) 负责基础引擎与工作台操作，从目录检查、ROI 微调到定量重算。
   - [`ivis-batch-sop`](skills/ivis-batch-sop/SKILL.md) 在此基础上组织多时间点活体与终末离体批次，覆盖 Prism 11、Illustrator（AI）可编辑组图与中文 HTML + PDF 溯源报告。Prism、Illustrator 及其自动化工具需另备。

   两套技能会安装到所有已存在的 `~/.agents/skills`、`~/.claude/skills`、`~/.codex/skills`、`~/my-skills-library` 和 `~/.gemini/config/skills` 目录。若均不存在，默认创建 `~/.agents/skills`。

   **常用可选参数**：
   - 指定 Python / Conda 解释器（Windows）：`.\scripts\install_skill.ps1 -Python "<python_path>"`
   - 自定义技能安装目录：`-TargetDir "<目录>"`（PowerShell）或 `--target-dir "<目录>"`（macOS / Linux）
   - 仅同步技能、跳过 `pip` 安装：`-NoPip` 或 `--no-pip`

   安装后运行下面命令，看到 3 种预设即表示安装成功：

   ```powershell
   python -m ivisauto list-assays
   ```

---

## 二、三种分析预设与标准流程

| 场景 | 预设名称 | 典型摆位与自动提议逻辑 |
| --- | --- | --- |
| 活体多鼠荧光 | `in_vivo_fluorescence_dir` | 多鼠同框，按 `L-…-R` 自动配鼠号、排麻醉架，同帧提议等大椭圆 + 背景 ROI |
| 离体单鼠多脏器 | `ex_vivo_single_mouse_organs` | 单鼠多脏器分两行摆放，按预设顺序自动贴脏器标签 |
| 离体同脏器跨组 | `ex_vivo_organ_cohort_grid` | 同一种脏器按组排板，自动按组列与鼠号配对 |

安装完 Skill 后，可直接把包含 `*_SEQ` 文件夹的 IVIS 数据目录交给 AI Agent（如 Antigravity / Claude Code / Codex），让它按**检查 → 小样预览 → 批量分析 → 网页复核 → 重算终版**自动完成；也可手动运行三条命令（注意：结果目录一律建在原始采集目录之外，**绝不修改原始数据**）：

```powershell
# 1. 检查目录完整性、定标信息与重复拍，生成 sample_sheet.csv
python -m ivisauto inspect --ivis-dir "<IVIS 采集批次目录>" --preset in_vivo_fluorescence_dir --output-dir results/check

# 2. 抽样 4 条序列做小样预览，核对强弱信号与边界
python -m ivisauto preview --sample-sheet results/check/sample_sheet.csv --preset in_vivo_fluorescence_dir --max-samples 4 --output-dir results/preview

# 3. 批量出图出表（同通道共享色标组图 + summary.xlsx + roi_measurements.csv + rois.json）
python -m ivisauto run-auto --sample-sheet results/check/sample_sheet.csv --preset in_vivo_fluorescence_dir --output-dir results/auto
```

各预设参数与质控核查细则见 [活体成像分析技能文档](skill/SKILL.md)。

---

## 三、Windows `.bat` 一键启动器与网页导入/导出工作台

Windows 用户**无需敲任何命令行**，安装依赖后即可直接双击 `.bat` 在浏览器中导入原始 IVIS 数据、微调 ROI 并一键导出 Excel：

### 3 种打开方式

1. **双击根目录 `启动ROI微调器.bat`（开箱即用 / 打开最新批次）**
   - 直接双击仓库根目录下的 **`启动ROI微调器.bat`**。
   - 若仓库 `results/` 已有分析批次，自动打开最近一次生成的含 `sample_sheet.csv` 的目录；**若刚克隆仓库尚无 `results/`，会自动以空工作台启动**，在浏览器里点 **导入数据目录** 即可通过系统文件夹弹窗（或手动粘贴路径）选择原始 IVIS 目录，经自动合规体检后一键初始化并进入微调（默认输出到 `results/<目录名_时间戳>`，**绝不写入原始数据目录**）。
2. **拖拽任意文件夹到 `启动ROI微调器.bat`（历史批次或原始采集目录均可）**
   - 拖入含 `sample_sheet.csv` 的结果目录：直接打开继续微调；
   - 拖入原始 IVIS 采集目录（含 `*_SEQ`）：自动弹出导入弹窗并立即预填体检，确认后直接开始微调。
3. **直接双击结果目录内的 `打开ROI微调器.bat`（随目录即点即开）**
   - 每次执行 `preview`、`run-auto` 或在工作台导入原始目录初始化批次时，输出文件夹内都会自动生成 **`打开ROI微调器.bat`**，随时双击即可重新打开该批次。

### 找不到 Python / 多 Conda 环境排查

- 启动器会自动按顺序探测：环境变量 `IVISAUTO_PYTHON` → 生成该批次时记录的 Python → 系统 `PATH` → 当前激活的 Conda/venv → `conda` 所在盘符及常见目录（`miniconda3` / `anaconda3` / `miniforge3` / `mambaforge` 及其 `envs/*`），并自动前置所选 Conda 环境的 `Library\bin` 与 `Scripts` 防止 Windows DLL 冲突。
- 如果你的 Python 装在非常规路径，只需在系统环境变量中将 `IVISAUTO_PYTHON` 设为对应环境的 `python.exe` 绝对路径，再双击 `.bat` 即可。
- 如果通过根目录 `启动ROI微调器.bat` 运行，即使尚未执行 `pip install -e .`，只要所选 Python 已装好依赖包，脚本也会自动挂接仓库 `src/` 运行。
- **macOS / Linux 启动方式**（支持空启动或在命令中直接指定批次）：
  ```sh
  # 空工作台启动，在浏览器内选目录导入
  python -m ivisauto edit-rois

  # 或直接打开已有结果批次
  python -m ivisauto edit-rois --sample-sheet results/auto/sample_sheet.csv --output-dir results/auto
  ```

### 工作台核心能力与快捷键

- **目录导入与合规体检**：顶栏点击 **导入** 可随时切换原始采集目录/历史结果目录（自动识别目录类型与预设、检查缺失文件/定标异常/QC 预警/防覆写边界，并支持勾选跳过损坏序列），或向当前批次导入 `reviewed_rois.json` / Living Image 4.8.4 复核副本目录。
- **一键导出 Excel（`.xlsx`）与全表预览**：
  - 顶栏 **导出** 菜单提供 3 项清晰产出：**导出 Excel (.xlsx)**（按当前界面所有序列的最新 ROI 秒级定量并下载 5 工作表报表，同步留档到 `<输出目录>/tables/roi_measurements_export.xlsx`）、**生成组图与终版报表**（输出到 `reviewed_run/`）及 **导出 Living Image 复核副本**；若有未保存修改，执行上述任一导出时均会自动先保存 `reviewed_rois.json` 保证磁盘文件与导出数值一致；
  - 右侧 **实时定量** 标题旁点击 **全表预览** 可在导出前浏览并筛选全批次 ROI 数值（`全部 / 仅样本 / 缺标签或异常`），点击任意行直接跳到对应序列并选中该 ROI；底部状态栏路径右侧点击 **打开输出文件夹** 直达结果目录。
- **撤销重做与统一尺寸**：支持 50 步 `Ctrl+Z` / `Ctrl+Y` 撤销重做；序列切换栏仅对真正修改过 ROI 的序列标记 **已修改**（含 QC 异常标记与 **仅看异常** 过滤），不会因保存整批而给未查看图像贴伪标签；**ROI 管理** 标题栏支持 **恢复自动框选**，右侧 **统一尺寸** 区块支持以当前选中 ROI 面积为基准一键 **本图同类等大** 与 **全批同类等大**（跨 FOV 按物理 `cm²` 自动换算）。
- **视图、画布与快捷键**：滚轮缩放、`空格` 或中键平移、`0` 适应画布、`原始像素` 1:1 查看、`L` 切换标签；选中 ROI 时方向键 `1 px` 微移（`Shift+方向键` 步进 `5 px`），拖动缩放 HUD 同步显示像素、物理尺寸（`cm`）与面积（`cm²`）；`[` / `]`、`PageUp` / `PageDown` 或 `Alt+←/→` 切换序列；`Ctrl+C` / `Ctrl+V` 等大复制、`Delete` 删除、`Ctrl+S` 保存；点击顶栏 `?` 可随时查看完整快捷键表。

---

## 四、与 Living Image 4.8.4 双向互通

1. 在工作台顶栏 **导出 → 导出 Living Image 复核副本**（或批量运行时传 `--export-living-image`），程序会在 `<结果目录>/living_image_copy/` 生成独立副本（绝不改动原始采集目录）。
2. 用官方 **Living Image 4.8.4** 打开该副本中的序列即可继续微调椭圆、矩形 ROI 与色标并保存。
3. 可直接在工作台 **导入 → 导入 ROI** 选择该副本目录继续网页复核，或通过命令行直接按官方微调后的边界重算全套组图与报表（多边形 ROI 通过 `reviewed_rois.json` 重算）：

```powershell
python -m ivisauto run-from-rois --sample-sheet results/auto/sample_sheet.csv --preset in_vivo_fluorescence_dir --rois results/auto/living_image_copy --output-dir results/reviewed
```

---

## 五、4944 实测官方对账

以一条真实 IVIS 荧光序列的 3 个 ROI 与 Living Image 4.8.4 官方导出逐项核对（按原生信号栅格计算，定标比例 `1.0`，相对于官方导出值的有符号差值范围）：

| 定量指标 | 与 Living Image 4.8.4 差值范围 |
| --- | ---: |
| 总辐射效率（Total RE） | −5.67% 至 +0.26% |
| 平均辐射效率（Avg RE） | −5.67% 至 +0.25% |
| 标准差（Std Dev） | −1.06% 至 +9.98% |
| 最小值（Min） | −23.11% 至 −16.34% |
| 最大值（Max） | +1.59% 至 +5.25% |

如需复核测试套件，可在仓库根目录运行 `python -m pytest -q`（若有数据持有者提供的 `4944_ROI.txt` 与对应参考序列目录，可将 `IVISAUTO_REFERENCE_DIR` 指向该目录一并执行金标准对账测试）。

---

## 六、项目结构与开源许可

- `src/ivisauto/`：IVIS 采集读取、物理定标、自动提议与 ROI 定量、报表绘图、Living Image 适配器与本地工作台。
- `configs/presets/`：三种开箱即用的 YAML 分析预设。
- `skill/`：`live-image-analysis` 基础引擎、工作台交互与核查手册。
- `skills/ivis-batch-sop/`：`ivis-batch-sop` 多时间点与离体批次 SOP，含 Prism 11、AI 组图和中文溯源报告验收规范。
- `scripts/`：Windows PowerShell 与 macOS/Linux 一键安装脚本。
- `tests/`：CLI、HTTP 工作台接口、定标、Living Image 双向读写与安装脚本回归测试。
- `启动ROI微调器.bat`：Windows 双击 / 拖拽启动工作台入口。

本项目基于 [MIT License](LICENSE) 开源。
