---
name: live-image-analysis
description: >-
  Analyze IVIS Spectrum optical acquisitions with ivisauto. Inspect acquisition
  metadata and calibration, preview in vivo multi-mouse and ex vivo organ ROIs,
  review boundaries and background in the local Canvas editor, and recompute
  shared-scale figures and quantitative tables from saved ROIs.
---

# IVIS 活体成像分析

在原始数据及其 `DATA` 目录树外建立结果目录，原始采集保持只读。多时间点、离体批次的选帧、组图与溯源报告可配合 `ivis-batch-sop`。推荐从仓库根目录运行 `pip install -e .`，在当前 Python 或 Conda 环境检查 CLI。

```powershell
python -m ivisauto list-assays
```

若当前环境还未安装 ivisauto，可将 `$env:IVISAUTO_ROOT` 指向克隆的仓库，再用源代码运行。当前环境需已具备项目依赖。

```powershell
$env:PYTHONPATH = Join-Path $env:IVISAUTO_ROOT 'src'
python -m ivisauto list-assays
```

## 1. 检查批次与小样预览

```powershell
python -m ivisauto inspect --ivis-dir <batch> --preset <preset> --output-dir <check>
python -m ivisauto preview --sample-sheet <check>/sample_sheet.csv --preset <preset> --output-dir <preview> --max-samples 4
```

预览结果包括 `preview.json`、`figures/qa/` 逐序列对照图，以及 Windows 上可双击的 **打开ROI微调器.bat**。

先核对采集条件、缺件、定标单位、鼠号和 `R2` 等重复拍。用代表性的强信号、弱信号和不同时间点检查预览。可在样本表中选出这些序列再预览。布局、样本表字段和色标参数见 [预设手册](references/assay_config_cookbook.md)。

和研究者沟通时，带上序列号、白光细节、叠加图及涉及的信号变化。问题要落在能决定的边界上。

- 「这只鼠的荧光延伸到右侧，白光图上那块是鼠尾还是固定带？按您这批的口径，这段算进 ROI 吗？」
- 「这批对照在统一下限下刚好不显色。把下限调低后，暗区也开始显色。您希望终图保留哪个观察范围？两种范围用的是同一套定量值。」
- 「背景框压到组织边缘，扣背景后信号明显往下走。能否移到同张图的这一块暗区？」

## 2. 批量出图出表

**分开审计与分析用表。** 先把检查所得的全部序列另存为 `<check>/sample_sheet_full_audit.csv`，逐条注明入选、淘汰、重复拍及原因。活跃表 `<check>/sample_sheet.csv` 只保留确认入选的主条件序列。`run-auto`、`edit-rois` 和 `run-from-rois` 始终使用同一份活跃表，避免淘汰帧进入人工复核。若选用 `R2` 替代原拍，确认入选行的 `is_repeat=false`，否则组汇总会排除它。

```powershell
python -m ivisauto run-auto --sample-sheet <check>/sample_sheet.csv --preset <preset> --output-dir <run>
```

按 `reporting_audit.json` 中的 QA 记录检查 `figures/qa/` 和同通道拼图。核对 `QA_Notes` 中的重复拍、饱和、空 ROI、无效参考和摆位不匹配。区分整图饱和和 ROI 内饱和。翻到原图核对像素是否落在取值边界内。

**紧凑包络等大 ROI。** 对照白光与信号，完整包住目标，尽量少带黑底或纸边，避免背景稀释。荧光定量以 `Bg-Sub Total RE` 为主、`Avg RE` 为辅。

- 活体预设自动提议同帧等大椭圆。跨帧、跨时间点再统一躯干椭圆的物理半轴，平移中心避开顶部麻醉架与尾根热点。需逐只估计初始大小时可设 `segmentation.uniform_roi_size: false`。
- 离体按单鼠、跨组平板分别处理，每个模块内同一器官跨帧等大，不跨脏器强行等大。
- 每个模块的背景框保持统一紧凑方形，独立于目标 ROI 调整，避开组织、血迹和反光。设 `segmentation.include_background_roi: false` 可关闭自动背景框，无有效背景时扣背景列留空。

## 3. 网页复核

双击输出目录中的 **打开ROI微调器.bat** 继续上次复核。根目录的 **启动ROI微调器.bat** 可接收拖入的原始目录或结果目录，双击时打开最近批次，没有历史批次时启动空工作台。终端运行 `python -m ivisauto edit-rois` 也可空启动，加 `--no-browser` 后手动打开终端显示的地址。

顶栏 **导入 → 导入数据目录** 可选择或粘贴路径。检查合规体检中的预设、缺件、定标、QC 和输出位置。有可用帧且允许跳过时，勾选 **跳过异常序列** 排除损坏序列，并在审计表中记录。已筛选的批次用下方命令直接载入，避免重新扫描原始目录。

```powershell
python -m ivisauto edit-rois --sample-sheet <check>/sample_sheet.csv --preset <preset> --output-dir <run>
```

1. 对照白光和叠加图修正鼠号、组别、脏器与背景标记。序列栏只给实际改过 ROI 的序列标 **已修改**，整批保存不会标记其余序列。**恢复自动框选** 重置当前图，支持 50 步 `Ctrl+Z` 撤销与 `Ctrl+Y` 重做。
2. 选好基准 ROI，在右侧 **统一尺寸** 点 **本图同类等大** 或 **全批同类等大**。中心不变，跨 FOV 按物理面积（`cm²`）自动换算。**同类只看形状和背景标记**，混合脏器图要逐器官核对和调整，勿对不同器官的同形框一键同步。
3. 从右侧 **实时定量 → 全表预览** 筛选「仅样本」或「缺标签或异常」，点击 ROI 行跳回原图，核对面积、均值、总量、扣背景结果与 `SBR`。调整同通道色标后点 **保存**（`Ctrl+S`）。单独复核预览子集时使用预览目录配套的样本表和 `rois.json`。

顶栏 **导出** 有三项。有未保存修改时，工作台会先保存 `reviewed_rois.json`，确保导出与落盘一致。

| 菜单 | 结果 |
| --- | --- |
| **导出 Excel (.xlsx)** | 一键下载含序列元数据、ROI 数值、分组时间点、脏器汇总、QA 记录的 5 工作表文件，同时留存 `<run>/tables/roi_measurements_export.xlsx` |
| **生成组图与终版报表** | 按审定 ROI 重算，输出到 `<run>/reviewed_run/` |
| **导出 Living Image 复核副本** | 将椭圆、矩形和色标写入 `<run>/living_image_copy/`，批处理也可用 `run-auto --export-living-image` |

在 Living Image 保存副本后，可用 **导入 → 导入 ROI 到当前批次** 继续复核，或把下方的 `--rois` 改为副本目录。再次导出前移出已复核的副本留存。多边形使用 JSON 复算。

## 4. 重算和验收

也可指定同一份复核文件在终端重算。

```powershell
python -m ivisauto run-from-rois --sample-sheet <check>/sample_sheet.csv --preset <preset> --rois <run>/reviewed_rois.json --output-dir <reviewed_run>
```

终版交付前核对三件事。重复拍在汇总中只代表一次采集，保留选用原拍或改用复拍的决定。饱和落在样本内时说明位置、像素比例及采用口径。同通道拼图全页使用统一 `vmin`、`vmax` 和色表，检查单位后再决定哪些面板可直接比较。详细检查见 [可视 QA](references/visual_qa_checklist.md) 和 [定标与单位](references/calibration_and_units.md)。

Windows 验证使用 `python -B`，pytest 传入 `--basetemp "$env:TEMP\liat" -o cache_dir="$env:TEMP\liac"`。
