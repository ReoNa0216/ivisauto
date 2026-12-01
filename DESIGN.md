# LiveImageAnalysis (`ivisauto`) — 架构与实现规格

## 1. 目标与边界

ivisauto 为 IVIS 小动物活体及离体光学成像提供检查、预览、批量出图出表、交互式 ROI 复核及重算，并内置离线工作的本地 ROI 微调器。

### 运行环境与依赖约束
- Python 3.12 或更新版本，依赖通过项目安装脚本或 pip install -e . 安装。
- 运行依赖见 pyproject.toml，编辑器使用 Python 标准库与浏览器 Canvas。
- 原始采集目录保持只读，测试临时文件与缓存使用临时目录。

---

## 2. IVIS 实测数据与物理定标规范

### 2.1 数据目录与明文元数据格式（基于 IVIS 200 Spectrum / Living Image 4.5.2 实测 88 序列）
- 批次目录下按时间点/模态分文件夹（如 `2h_in_vivo`、`6h_in_vivo`、`12h_in_vivo`、`24h_in_vivo`、`48h_in_vivo`、`48h_in_vitro_organs`），下含多个 `PKI*_SEQ/` 目录；
- 每个 `*_SEQ/` 包含 `SequenceInfo.txt`、`*_SEQ.PNG` 以及子目录 `PKI*_001/`；
- 每个 click 目录包含 `ClickInfo.txt`、`AnalyzedClickInfo.txt`、`photograph.TIF`（uint16 960×960）、`luminescent.TIF`（uint16 480×480 或 240×240）、`readbiasonly.TIF`（同 `luminescent.TIF` 尺寸）、`fluorescentreference.tif`（uint16 480×480 或 960×960）。
- `ClickInfo.txt` / `AnalyzedClickInfo.txt` 按 `*** <Section>:` 分节，键值行为 `<Key>:\t<Value>`，注释以 `#` 开头：
  - `*** luminescent image:` -> `Field of View`、`Binning Factor`、`f Number`、`Luminescent Exposure (Seconds)`、`Read Bias Level`、`Excitation filter`、`Emission filter`、`Image Subtype`（`fluorescent` / `luminescent`）、`Probe`、`Subject size`、`Acquisition Date`、`Acquisition Time`
  - `*** fluorescent reference image:` -> `Field of View`、`Binning Factor`、`f Number`、`Luminescent Exposure (Seconds)`
  - `*** Camera System Info:` ->
    - `Shelf Position A/B/C/D FOV:`（4, 6.6, 13.2, 22）
    - `Coef C-ccd at FOV <fov>, f<fnum>:`
    - `ND factor for <ex>:`（如 `ND factor for 745: 0.009471`）
    - `Spectral Imaging Filter <em_wl>:` 逗号分隔 5 值 `Central Wave, Bandwidth, Transmission, Spectr. Resp, ND2 Power Ratio`
    - `Spectral Imaging Excitation <ex_wl>:` 逗号分隔 4 值 `Central Wavelength, Bandwidth, High/muW, Low/muW`
    - `Shelf Position <A/B/C/D> FF5 f/<fnum> Coefs:` 逗号分隔 7 值 `k0,k1,k2,k3,k4,x0,y0`，`ff(r) = k0 + k1*r + k2*r^2 + k3*r^3 + k4*r^4`，其中 `r = hypot(x_cm - x0, y_cm - y0)`，`x_cm = (x + 0.5 - n/2) * (fov / n)`
    - `CCD Saturation Level:`（默认 `61000`）
  - `*** Graph Controls:` -> `Raw Color Table Min / Max`、`Color Table Min / Max`、`Color Table`、`Intensity Calibration`、`Background`、`Cosmic`、`Flat Field`
  - `*** User Label Name Set:`（优先读 `AnalyzedClickInfo.txt`，缺失回退 `ClickInfo.txt`）-> `User`、`Group`、`Experiment`、`Comment1`、`Comment2`、`Time Point`
    需自动解析的真实标注样式：
    - 活体多鼠：`Group` 如 `G1` / `G2, G3` / `G1.2`；`Comment1` 如 `L-11,12,13-R`、`L-20,21,24-R, R2`（标记 repeat shot）、`L-11,12,10,13-R`、`L-20,21,24-, R2+F4` 或留空
    - 离体单鼠多脏器：`Group` 如 `G1/G2/G3`，`Comment1` 为单鼠号如 `10`、`21`、`32`
    - 离体跨组同器官对照板：`Group` 为器官名 `Liver` / `Lung` / `Heart` / `Spleen` / `Kidney`，`Comment1` 如 `PBS-11,20,22+WT-12,21+SKO-10,32+DKO-13,23,25` 或 `PBS-11,20,22`

### 2.2 物理定标与定量公式
1. **读出偏置扣除**：`D = lum.astype(float64) - readbiasonly.astype(float64)`（无 `readbiasonly.TIF` 时扣标量 `Read Bias Level`）。
2. **8-邻域孤立宇宙射线过滤**：使用 `scipy.ndimage.rank_filter`（3×3 第 2 大 `rank=7`、第 3 大 `rank=6`）和 `median_filter(size=3)`，仅替换明显孤立脉冲点，保留真实小脏器多像素信号峰，并记录 `cosmic_replaced_pixels`。
3. **参考图尺寸对齐**：当 `ref.shape != lum.shape` 时按整数因子块均值下采样（非整数因子使用 `scipy.ndimage.zoom` 兜底）。
4. **双端平场校正**：根据 FOV 匹配最近的 Shelf（A/B/C/D），分别计算 `ff_lum(y,x)` 与 `ff_ref(y,x)`（下限夹紧 `>= 0.1`）。
5. **荧光 Radiant Efficiency**（单位 `[p/s/cm^2/sr] / [uW/cm^2]`）：
   - `hc_uJ = 6.62607015e-34 * 2.99792458e8 / (ex_central_nm * 1e-9) * 1e6`
   - `K = (c_lum / c_ref) * (t_ref / t_lum) * (b_ref / b_lum)**2 * nd_ex / hc_uJ / (em_T * em_R)`
   - `RE = calibration_scale_factor * K * (D_clean / ff_lum) / (ref_rebin / ff_ref)`
   - `calibration_scale_factor` 默认 `1.0`（可在 YAML 覆盖，供后续 Living Image 4.8.4 金标准回归校准）。
6. **生物发光 Radiance 回退模式**（单位 `p/s/cm^2/sr`）：当 `Image Subtype != fluorescent` 或缺失 `fluorescentreference.tif` 时，`L = calibration_scale_factor * (D_clean * c_lum) / (t_lum * b_lum**2 * ff_lum)`。
7. **ROI 物理定量（对照 IVIS Spectrum 官方手册 p.117）**：
   - 像素面积 `delta_A = (fov / n_px)**2`（$\mathrm{cm}^2$）；`area_cm2 = pixel_count * delta_A`
   - `avg_re = mean(RE[mask])`
   - `total_re = 4 * pi * area_cm2 * avg_re`（单位 `[p/s] / [uW/cm^2]`）
   - 若同图存在 `is_background=True` 的背景 ROI，计算 `bg_avg_re`、`bg_subtracted_avg_re = avg_re - bg_avg_re`、`bg_subtracted_total_re = 4 * pi * area_cm2 * (avg_re - bg_avg_re)`、`sbr = avg_re / max(bg_avg_re, 1e-12)`
   - 饱和像素统计：`saturated_pixels = int(np.sum(lum_raw[mask] >= 0.95 * ccd_saturation_level))`

---

## 3. 交付模块清单

1. **`pyproject.toml` 与 `README.md`**：src 布局包名 `ivisauto`，入口 `ivisauto = ivisauto.cli:main`。
2. **`configs/presets/`（3 套 YAML 预设）**：
   - `in_vivo_fluorescence_dir.yaml`
   - `ex_vivo_single_mouse_organs.yaml`
   - `ex_vivo_organ_cohort_grid.yaml`
3. **`src/ivisauto/` 核心包**：
   - `io_ivis.py`：元数据解析、目录扫描、注释标签解析、`sample_sheet.csv` 生成与读取
   - `calibration.py`：完整定标引擎 + 质控字段（饱和、宇宙射线、与 `Raw Color Table Max` 比值）
   - `roi_schema.py`：版本化 `rois.json` 模型（`ellipse`、`rect`、`polygon`，含像素与 cm 换算字段及 `is_background`、`mouse_id`、`group`、`organ`、`timepoint`、`source`）
   - `living_image_adapter.py`：读取 Living Image 4.8.4 ROI，并可导出包含椭圆、矩形及共享色标的序列复核副本
   - `segmentation.py`：纯 `numpy + scipy.ndimage` 实现 3 种自动分割与 ROI 提议（`in_vivo_multi_mouse` 屏蔽顶部麻醉架 + 多鼠分槽对齐 `L-...-R`、`ex_vivo_single_mouse_organs` 局部对比度/荧光融合提取多脏器按两行排序贴标、`ex_vivo_organ_cohort_grid` 按列聚类配对跨组同器官板），每种均自动附带暗区参考背景 ROI
   - `quantify.py`：三种几何精准光栅化与物理定量汇总
   - `plotting.py`：Living Image 风格 `YellowHot` / `ReverseRainbow` / `Inferno` 伪彩色叠加在 Gamma 校正白光图上（低于 `vmin` 透明）；输出单张 QA 预览图（左白光+ROI，右叠加+ROI+指标）、共享统一色标（shared `vmin`/`vmax` + 公共科学计数法 Colorbar）多面板拼图、活体时间曲线图、离体脏器分布图
   - `reporting.py`：提供可复用的 `build_summary_workbook` 与 `write_reports`，输出 5 工作表 Excel（`Sequence_Metadata`、`ROI_Measurements`、`Group_Timepoint_Summary`、`Organ_Summary`、`QA_Notes`）、`tables/roi_measurements.csv`、`rois.json`、`reporting_audit.json`
   - `web_editor.py` 与 `_editor.html`：零依赖本地网页 ROI 微调工作台（标准库 `http.server` + 内嵌单页 HTML5 Canvas 中文暗房 UI，无外部 CDN，支持无参数空启动与会话切换）：
     - 54 px 顶栏（含序列已修改/QC 标记与仅看异常过滤、撤销/重做、导入、保存与 3 项精简导出菜单）、光学暗房画布、64 px 双端滑块色标、独立滚动 ROI 检查器与统一尺寸面板、以及实时定量旁入口触发的导出前全表预览抽屉
     - 交互与批量能力：空启动引导与原生目录选择/路径输入合规体检（支持跳过损坏序列并保留原已存 ROI、导入 `rois.json`/Living Image 副本为无副作用草稿支持撤销与刷新回退）、50 步撤销/重做、导出前有改动自动先落盘 `reviewed_rois.json`、椭圆/矩形/多边形绘制编辑、方向键微移（`Shift` 加速）、物理尺寸 `cm`/面积 `cm²` HUD、本图/全批同类等大（按物理面积同步）、恢复自动框选
     - HTTP API（全部严格校验回环 `127.0.0.1`/`localhost` 与 `X-IVIS-Session` 会话令牌）：`GET /api/state`、`GET /api/render/<seq_id>`、`POST /api/browse-directory`、`POST /api/inspect-directory`、`POST /api/load-directory`、`POST /api/import-rois`、`POST /api/quantify`、`POST /api/quantify-all`、`POST /api/export-xlsx`（实时生成并流式下载 `.xlsx`，同步落盘到 `tables/roi_measurements_export.xlsx`）、`POST /api/reset-sequence`、`POST /api/open-output-dir`、`POST /api/save`、`POST /api/recompute`（未保存前仍返回 `400`，前端点击生成终版时自动先保存再重算）、`POST /api/export-living-image`
   - `cli.py`、`__main__.py` 与 `.bat` 启动器：完整实现 `list-assays`、`inspect`、`preview`、`run-auto`、`run-from-rois`、`edit-rois`（支持空启动、`--workspace-root`、`--initial-path` 与 `--rois` 兼容 Living Image 目录）；`启动ROI微调器.bat` 支持无结果时自动空启动及拖入原始采集目录预填体检
4. **`skill/`（对标 `flow-cytometry/SKILL.md`）**：
   - `skill/SKILL.md`（frontmatter `name: live-image-analysis`，四步工作流 + 通俗中文交互式边界/色标/背景检查点 + 重复拍 R2 / 饱和度 / 统一色标门禁）
   - `skill/references/assay_config_cookbook.md`
   - `skill/references/calibration_and_units.md`
   - `skill/references/visual_qa_checklist.md`
5. **`tests/`（合成 IVIS 数据夹具全覆盖）**：
   - `test_io_and_calibration.py`
   - `test_segmentation_and_quantify.py`
   - `test_pipeline_and_editor.py`（端到端覆盖 CLI 全命令 + `web_editor` 全部 HTTP API + `summary.xlsx` 5 个工作表验证）
