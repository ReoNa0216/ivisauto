# ivisauto · IVIS 活体成像分析

ivisauto 面向使用 IVIS Spectrum 的实验室。它从 Living Image 采集目录读取白光、信号与定标信息，提议样本和背景 ROI，并输出共享色标的组图与定量表。ROI 微调器在本机浏览器运行，可离线调整边界、色标和样本属性，保存后重算终版。

## 两步安装

使用 Python 3.12 或更新版本。在准备使用的 Python 或 Conda 环境中执行下面两步。

1. 克隆仓库并进入项目目录。

   ```text
   git clone https://github.com/ReoNa0216/ivisauto.git
   cd ivisauto
   ```

2. 运行安装脚本。脚本以可编辑模式安装 ivisauto，并把 `live-image-analysis` 技能复制到检测到的 Agent 技能目录。

   Windows PowerShell

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_skill.ps1
   ```

   macOS / Linux

   ```sh
   sh scripts/install_skill.sh
   ```

自定义技能父目录用 `-TargetDir`（PowerShell）或 `--target-dir`（macOS/Linux）。已有 ivisauto 环境时，用 `-NoPip` 或 `--no-pip` 只同步技能。默认探测 `~/.agents/skills`、`~/.claude/skills`、`~/.codex/skills`、`~/my-skills-library`，均未创建时安装到 `~/.agents/skills`。安装后可运行 `python -m ivisauto list-assays` 查看预设。

## 三种分析场景

| 场景 | 预设 | 摆位 |
| --- | --- | --- |
| 活体多鼠荧光 | `in_vivo_fluorescence_dir` | 多鼠同框，按 `L-…-R` 贴鼠号，同帧提议等大椭圆 |
| 离体单鼠多脏器 | `ex_vivo_single_mouse_organs` | 同一只鼠的脏器分两行，按预设顺序贴标 |
| 离体同脏器跨组 | `ex_vivo_organ_cohort_grid` | 同一种脏器跨组摆板，按组列和列内鼠号配对 |

安装技能后，可以把采集目录和预设交给 Agent，按检查、小样预览、批量分析、复核、重算的顺序操作。也可以从终端执行。把下例中的采集路径换为包含 `*_SEQ` 的目录，结果写到采集目录之外。

```text
python -m ivisauto inspect --ivis-dir "<IVIS 批次目录>" --preset in_vivo_fluorescence_dir --output-dir results/check
python -m ivisauto preview --sample-sheet results/check/sample_sheet.csv --preset in_vivo_fluorescence_dir --max-samples 4 --output-dir results/preview
python -m ivisauto run-auto --sample-sheet results/check/sample_sheet.csv --preset in_vivo_fluorescence_dir --output-dir results/auto
```

检查阶段生成 `inspect.json` 和 `sample_sheet.csv`。预览生成 `preview.json` 与 `figures/qa/`，便于核对强弱信号、重复拍和边界。批量结果包含共享色标组图、`tables/summary.xlsx`、`tables/roi_measurements.csv`、`rois.json` 和 `reporting_audit.json`。预设参数和质控口径见[活体成像分析技能](skill/SKILL.md)。

## 双击复核与 Living Image 4.8.4 互通

Windows 上，双击预览或批处理输出中的 **打开ROI微调器.bat**，默认浏览器会打开工作台。也可把含 `sample_sheet.csv` 的结果目录拖到 **启动ROI微调器.bat** 上，或双击根目录脚本打开 `results/` 下最新结果。若解释器安装在自定义位置，可将 `IVISAUTO_PYTHON` 指向装有 ivisauto 的 `python.exe`。macOS/Linux 可运行 `python -m ivisauto edit-rois --sample-sheet results/auto/sample_sheet.csv --output-dir results/auto`。

微调器支持白光、信号与叠加视图，滚轮缩放，按空格或中键平移，复制等大 ROI 和即时定量。色标的上下限和伪彩色表在同定标量、同激发／发射通道内共享。点击 **保存复核** 写入 `reviewed_rois.json`，再点 **重算终版** 生成 `reviewed_run/`。

点击 **导出 Living Image 副本**，可在 `living_image_copy/` 中用 Living Image 4.8.4 打开序列，复核椭圆、矩形及色标。重新导出会刷新这个目录。保存 Living Image 中的修改后，可将副本目录传回 ivisauto 重算。多边形通过 `reviewed_rois.json` 复算。

```text
python -m ivisauto run-from-rois --sample-sheet results/auto/sample_sheet.csv --preset in_vivo_fluorescence_dir --rois results/auto/living_image_copy --output-dir results/reviewed
```

### 4944 实测对账

用一条 IVIS 荧光实测序列的 3 个 ROI 与 Living Image 4.8.4 官方导出逐项对账，按原生信号栅格计算，定标比例为 1.0。以下为相对于官方结果的有符号差值范围。

| 指标 | 差值范围 |
| --- | ---: |
| 总辐射效率 | −5.67% 至 +0.26% |
| 平均辐射效率 | −5.67% 至 +0.25% |
| 标准差 | −1.06% 至 +9.98% |
| 最小值 | −23.11% 至 −16.34% |
| 最大值 | +1.59% 至 +5.25% |

对应原始参考数据由持有者提供。可用 `IVISAUTO_REFERENCE_DIR` 指向包含序列目录和 `4944_ROI.txt` 的参考目录，运行 `python -m pytest -q` 复核。

## 项目结构与许可

- `src/ivisauto/` 提供采集读取、物理定标、ROI 定量、报告和本地编辑器。
- `configs/presets/` 保存三种分析预设。
- `skill/` 提供 Agent 工作流和复核手册。
- `scripts/` 提供技能安装脚本，`tests/` 覆盖 CLI、HTTP API 和数据处理。

按 [MIT License](LICENSE) 开源。
