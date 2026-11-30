---
name: live-image-analysis
description: >-
  Analyze IVIS Spectrum optical acquisitions with ivisauto. Inspect acquisition
  metadata and calibration, preview in vivo multi-mouse and ex vivo organ ROIs,
  review boundaries and background in the local Canvas editor, and recompute
  shared-scale figures and quantitative tables from saved ROIs.
---

# IVIS 活体成像分析

在原始数据目录外建立结果目录，原始采集保持只读。先在当前 Python 或 Conda 环境检查 CLI。推荐从仓库根目录运行 `pip install -e .`，安装后可从任意目录调用。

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

```powershell
python -m ivisauto run-auto --sample-sheet <check>/sample_sheet.csv --preset <preset> --output-dir <run>
```

按 `reporting_audit.json` 中的 QA 记录检查 `figures/qa/` 和同通道拼图。核对 `QA_Notes` 中的重复拍、饱和、空 ROI、无效参考和摆位不匹配。区分整图饱和和 ROI 内饱和。翻到原图核对像素是否落在取值边界内。

活体预设在同一帧给各鼠提议等大的椭圆，并排除顶部麻醉架。若需逐只估计大小，在自定义配置中设置 `segmentation.uniform_roi_size: false`。设置 `segmentation.include_background_roi: false` 可关闭自动背景 ROI，无背景时扣背景列留空。

## 3. 网页复核

双击预览或批处理输出目录中的 **打开ROI微调器.bat**。也可把结果目录拖到仓库根目录的 **启动ROI微调器.bat** 上，或直接双击根目录脚本打开最近的批次。通过终端启动时可传 `--no-browser` 关闭自动弹窗，edit-rois 仍启动本地服务，可手动打开终端显示的地址。

```powershell
python -m ivisauto edit-rois --sample-sheet <check>/sample_sheet.csv --preset <preset> --output-dir <run>
```

逐序列查看白光与叠加边界，修正鼠号、组别、脏器和背景标记。查看即时面积、总量、均值、标准差、最小值、最大值、扣背景结果和 `SBR`。调整同通道共享色标后点击 **保存复核**。单独复核预览子集时，配套使用预览目录中的样本表和 `rois.json`。

使用 **导出 Living Image 副本** 把当前椭圆、矩形和色标写入 `<run>/living_image_copy/`。批量运行也可传 `run-auto --export-living-image`。在 Living Image 打开序列副本并保存边界，再把下方命令中的 `--rois` 改为复核副本目录，即可重新出图出表。多边形使用 JSON 工作流复算。再次导出会刷新副本目录，已在 Living Image 中复核的副本可移出该目录留存。

## 4. 重算和验收

点击 **重算终版** 生成 `reviewed_run/`。也可以指定同一份复核文件在终端重算。

```powershell
python -m ivisauto run-from-rois --sample-sheet <check>/sample_sheet.csv --preset <preset> --rois <run>/reviewed_rois.json --output-dir <reviewed_run>
```

终版交付前核对三件事。重复拍在汇总中只代表一次采集，保留选用原拍或改用复拍的决定。饱和落在样本内时说明位置、像素比例及采用口径。同通道拼图全页使用统一 `vmin`、`vmax` 和色表，检查单位后再决定哪些面板可直接比较。详细检查见 [可视 QA](references/visual_qa_checklist.md) 和 [定标与单位](references/calibration_and_units.md)。

Windows 验证使用 `python -B`，pytest 传入 `--basetemp "$env:TEMP\liat" -o cache_dir="$env:TEMP\liac"`。
