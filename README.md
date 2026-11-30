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

2. **一键安装引擎与 AI Skill**（在准备使用的 Python / Conda 环境中运行）：

   **Windows PowerShell**

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_skill.ps1
   ```

   **macOS / Linux**

   ```sh
   sh scripts/install_skill.sh
   ```

   脚本会自动完成两件事：以可编辑模式安装 `ivisauto` 及其依赖（`numpy`、`scipy`、`Pillow`、`matplotlib`、`openpyxl`、`PyYAML`），并将 `skill/` 复制为 `live-image-analysis` 技能（自动探测 `~/.agents/skills`、`~/.claude/skills`、`~/.codex/skills`、`~/my-skills-library`，若均不存在则安装到 `~/.agents/skills`）。

   **常用可选参数**：
   - 指定特定 Python / Conda 解释器（Windows）：`.\scripts\install_skill.ps1 -Python "C:\...\envs\你的环境\python.exe"`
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

## 三、Windows `.bat` 一键启动器使用说明

分析完成后，Windows 用户**无需再敲任何命令行**，直接用 `.bat` 即可在浏览器中打开 ROI 微调工作台：

### 3 种打开方式

1. **双击根目录 `启动ROI微调器.bat`（打开最新一批结果）**
   - 直接双击仓库根目录下的 **`启动ROI微调器.bat`**。
   - 脚本会自动搜索仓库 `results/` 目录下**最近一次生成**的含 `sample_sheet.csv` 的分析目录，并在默认浏览器弹出工作台。
   - *首次下拉仓库提示*：新克隆的仓库默认没有 `results/`，需先运行一次 `preview` 或 `run-auto` 生成分析结果，再双击即可打开。
2. **拖拽指定批次文件夹到 `启动ROI微调器.bat`（打开任意历史批次）**
   - 如果 `results/`（或电脑其他位置）有多个批次结果，直接用鼠标把**包含 `sample_sheet.csv` 的那个结果文件夹**拖到 **`启动ROI微调器.bat`** 图标上松手，就会直接打开该批次。
3. **直接双击结果目录内的 `打开ROI微调器.bat`（随目录即点即开）**
   - 每次执行 `preview` 或 `run-auto` 时，程序都会在对应的输出文件夹里自动生成一个 **`打开ROI微调器.bat`**（例如 `results/auto/打开ROI微调器.bat`）。
   - 直接双击它即可打开当前文件夹对应的批次；即使把整个结果文件夹复制到别的路径，只要本机环境装有 `ivisauto`，照样可以直接双击打开。

### 找不到 Python / 多 Conda 环境排查

- 启动器会自动按顺序探测：环境变量 `IVISAUTO_PYTHON` → 生成该批次时记录的 Python → 系统 `PATH` → 当前激活的 Conda/venv → `conda` 所在盘符及常见目录（`miniconda3` / `anaconda3` / `miniforge3` / `mambaforge` 及其 `envs/*`）。
- 如果你的 Python 装在非常规路径，只需在系统环境变量（或命令行）中将 `IVISAUTO_PYTHON` 设为对应环境的 `python.exe` 绝对路径，再双击 `.bat` 即可。
- 如果通过根目录 `启动ROI微调器.bat` 运行，即使尚未执行 `pip install -e .`，只要所选 Python 已装好依赖包，脚本也会自动挂接仓库 `src/` 运行。
- **macOS / Linux 启动方式**：
  ```sh
  python -m ivisauto edit-rois --sample-sheet results/auto/sample_sheet.csv --output-dir results/auto
  ```

### 工作台常用操作与快捷键

- **视图与画布**：滚轮缩放、`空格` 或鼠标中键拖动画布平移、`0` 适应画布、`原始像素` 1:1 查看、`L` 切换标签显示；点击顶栏 `?` 可随时查看快捷键清单。
- **ROI 精修**：右侧新建椭圆 / 矩形 / 多边形；画布上拖动移动、拖边角缩放、拖顶部圆点旋转；`Ctrl+C` / `Ctrl+V` 或点击 **复制等大** 可生成完全同尺寸 ROI；`Delete` 删除选中 ROI。
- **共享色标与即时定量**：底部双端滑块和科学计数输入框实时联动同通道所有序列的 `vmin / vmax` 与伪彩色表；右侧实时显示总/平均辐射效率、面积（`cm²`）、像素数、扣背景信号及信背比（`SBR`）。
- **保存与重算**：按 `Ctrl+S` 或点 **保存复核** 写入 `reviewed_rois.json`，再点 **重算终版** 自动生成带最终组图与 Excel 报表的 `reviewed_run/`。

---

## 四、与 Living Image 4.8.4 双向互通

1. 在工作台顶栏点击 **导出 Living Image**（或批量运行时传 `--export-living-image`），程序会在 `<结果目录>/living_image_copy/` 生成独立副本（绝不改动原始采集目录）。
2. 用官方 **Living Image 4.8.4** 打开该副本中的序列即可继续微调椭圆、矩形 ROI 与色标并保存。
3. 把改好的副本目录传回 `ivisauto` 即可按官方微调后的边界自动重算全套组图与报表（多边形 ROI 通过 `reviewed_rois.json` 重算）：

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
- `skill/`：面向 AI Agent 的 `live-image-analysis` 技能与核查手册。
- `scripts/`：Windows PowerShell 与 macOS/Linux 一键安装脚本。
- `tests/`：CLI、HTTP 工作台接口、定标、Living Image 双向读写与安装脚本回归测试。
- `启动ROI微调器.bat`：Windows 双击 / 拖拽启动工作台入口。

本项目基于 [MIT License](LICENSE) 开源。
