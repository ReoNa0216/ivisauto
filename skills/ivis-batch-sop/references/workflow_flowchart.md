# IVIS 批次工作流手册

## 模块与目录

从 [批次 SOP](../SKILL.md) 的阶段 0 开始。对每种实有模式复制对应预设为模块内的 `config.yaml`。单鼠与跨组平板可同时存在，按实际摆位填写 `organ_rows` 或样本表中的 `cohort_columns`。核准行序后再生成正式标签。

```mermaid
flowchart TD
    A["清点原始采集与分组记录"] --> B["逐模块识别可用帧"]
    B -->|活体| V["01_in_vivo"]
    B -->|单鼠脏器| M["02_ex_vivo_single_mouse"]
    B -->|同脏器平板| P["03_ex_vivo_cohort_grid"]
    V --> C["核对注释、鼠号与光学条件"]
    M --> C
    P --> D["平板注释与单鼠肝脏定量交叉核验"]
    D --> C
    C --> G{"闸门 1 含编号白光图的清单获确认"}
    G -->|否| B
    G -->|是| F["全量审计表保留所有序列与原因"]
    F --> S["仅主条件入选帧写入活跃表"]
    S --> R["各模块独立复核、重算与汇总"]
```

| 目录 | 预设 | 物理尺寸核验范围 |
| --- | --- | --- |
| `01_in_vivo` | `in_vivo_fluorescence_dir` | 所有时间点的躯干 |
| `02_ex_vivo_single_mouse` | `ex_vivo_single_mouse_organs` | 单鼠模块内的同一器官 |
| `03_ex_vivo_cohort_grid` | `ex_vivo_organ_cohort_grid` | 平板模块内的同一器官 |

运行目录与默认归档目录使用相同结构。下列目录中仅列出一份分析模块内部文件，其余分析模块同样组织。

```text
<output_root>/<YYYYMMDD>/
├── 01_in_vivo/
│   ├── sample_sheet_full_audit.csv
│   ├── sample_sheet.csv
│   ├── config.yaml
│   ├── auto/
│   │   ├── rois.json
│   │   └── reviewed_rois.json
│   └── reviewed_run/
│       ├── figures/qa/qa_*.png
│       ├── tables/roi_measurements.csv
│       ├── tables/summary.xlsx
│       └── reporting_audit.json
├── 02_ex_vivo_single_mouse/
├── 03_ex_vivo_cohort_grid/
├── 04_prism/
│   ├── IVIS_<YYYYMMDD>_TsinghuaPurple.prism
│   ├── IVIS_<YYYYMMDD>_Prism_Summary.xlsx
│   ├── IVIS_<YYYYMMDD>_Prism_tables.zip
│   ├── Prism/                           # 逐表 TSV
│   ├── Prism_previews/                  # PNG、SVG 和 overview.png
│   └── prism_verification.json
├── 05_visual_ai/
│   ├── tiles/                           # 纯图块与 300 DPI 色标条
│   ├── tiles_manifest.json
│   ├── ai_scripts/                      # 排版用 JSX
│   ├── previews/                        # 候选色标与 200% PNG
│   ├── IVIS_<YYYYMMDD>_InVivo_AllMice.ai
│   ├── IVIS_<YYYYMMDD>_ExVivo_Cohort_AllSamples.ai
│   └── IVIS_<YYYYMMDD>_Representative_Summary.ai
└── 06_report_and_sop/
    ├── IVIS_Batch_Standard_Workflow_SOP.md
    ├── build_<YYYYMMDD>_report.py
    ├── IVIS_<YYYYMMDD>_Analysis_Report.html
    └── IVIS_<YYYYMMDD>_Analysis_Report.pdf
```

每份 `.ai` 另存同名 `.pdf`。正式归档在 [验收完成后](#归档) 进行。工作台 **生成组图与终版报表** 将 `reviewed_run/` 写在当前工作台输出目录内。以上结构采用 SOP 的终端命令，直接写入模块根目录下的 `reviewed_run/`。报告只读取选定的终版目录。

## 清华紫与动态扩展色板

`PBS / WT / SKO / DKO` 是默认四组示例分组与配色。以实际组名、组数与对照身份为准。若有阴性对照，优先分配灰紫，其余依次选取可区分颜色，保持 Prism 曲线、散点、图例和 Illustrator 组头一致。

| 示例或扩展位 | 描边、散点与组头 | 填充 | 色系 |
| --- | --- | --- | --- |
| PBS | `#655E6B` | `#D8D2DC` | 灰紫 |
| WT | `#27856A` | `#9BD0BE` | 翠青绿 |
| SKO | `#5B2C83` | `#B79AD4` | 清华紫 |
| DKO | `#B84A62` | `#E4A8B5` | 玫红 |
| 5 | `#2D6A9F` | `#A7C7E3` | 钢海蓝 |
| 6 | `#C57B27` | `#ECC99C` | 琥珀金 |
| 7 | `#3D4E7A` | `#B0BCD6` | 靛青蓝 |
| 8 | `#7E57C2` | `#CEBCEB` | 丁香紫 |

超过八组时继续增加有区分度的描边与填充，必要时配合不同点形。闸门 1 确认完整映射。工程脚本可将以下 RGBA 数组作为 Prism `document.json` 的 `customColors` 基础色板，追加新组色值并回读 SVG 核对。

```json
["#5b2c83ff", "#321748ff", "#76529bff", "#b79ad4ff", "#f3f0f6ff", "#655e6bff",
 "#d8d2dcff", "#27856aff", "#9bd0beff", "#b84a62ff", "#e4a8b5ff", "#17131aff"]
```

## 跨帧尺寸与定量核验

1. 由 `seq_id` 对齐活跃表与 `reviewed_rois.json` 的 `sequences`。先核对预期鼠号、组别、脏器、背景标记与框数，缺框不能靠唯一尺寸检查发现。
2. 在**信号栅格**用 `cm_per_px = fov_cm / image_width`。以同一物理半轴除以各帧的 `cm_per_px` 得到该帧像素半轴，保留浮点精度。以 `geometry_px` 回算并对照 `geometry_cm`。椭圆解析面积为 `π × rx_cm × ry_cm`，方形背景框面积为边长平方。
3. 按模块和目标分别统计物理尺寸对的去重数 `unique_sizes`。椭圆比较 `(rx_cm, ry_cm)`，背景比较 `(width_cm, height_cm)` 且两边相等。仅容许浮点换算误差，预检和保存回读均须 `unique_sizes == 1`。例如活体、离体背景边长可分别从 `1.70 cm`、`1.04 cm` 试起，按实际干净区域选定。
4. 工作台的「同类」由形状和背景标记定义。适用时用 **本图同类等大** 或 **全批同类等大**，后者也会作用于筛选视图之外的帧。若同形框混有不同器官，按器官分别设定物理半轴。保存后重新检查中心、边界和重叠。
5. 终版表的 `area_cm2 = pixel_count × cm_per_px²` 受栅格采样影响。将实测最小值、最大值与解析面积并列，出现异常跨度时复查 FOV、Bin、边界截断与框形。严禁以放宽精度掩盖单帧漂移。
6. 对照 `reporting_audit.json` 的 `excluded_repeat_seq_ids` 与闸门 1 决定，防止入选复拍遗漏。核查 `bg_subtracted_total_re`、`total_re`、`avg_re`，按实测鼠数复算组均值和 SD。工作台 **全表预览** 和 **导出 Excel (.xlsx)** 可用于交叉检查。Prism 回读须覆盖工程、逐表 TSV、SVG 与 `--verify-only` 报告。

## 色标与 Illustrator 图层

色标预览各方案共用同一套审定 ROI 和原图。可先用背景与对照高分位试下限，用实验组高分位和最大值试上限。记录每个方案的 `vmin < vmax`、单位、分位数依据和截顶情况。

| 方案 | 保持可比的检查点 |
| --- | --- |
| 弱信号优先 | 降低下限，检查暗区与阴性对照是否大面积显色 |
| 平衡 | 兼顾背景抑制与组间层次，记录弱信号损失 |
| 峰值优先 | 提高上限，核对强信号区域是否仍存在截顶 |

独立图块渲染可用 `LivingImageHot` 色阶 `#280000 → #9E0000 → #FF0000 → #FF8000 → #FFFF00`，低于下限完全透明，露出原分辨率白光底图。记录自定义色阶与工作台 QA 图的区别。`config.yaml` 使用引擎支持的色表名，如 `YellowHot`。

Illustrator MCP 在排版前核验目标文档 `pageItems.length == 0`。采用 RGB 白底与可编辑文字（`Arial-BoldMT`、`ArialMT`），图层自底向上排列。

| 图层 | 内容 |
| --- | --- |
| `Background` | 白色底框与组头色条 |
| `Missing_Placeholders` | 缺测、死亡、缺器官和剔除格的虚线占位 |
| `Images_<Group>` | 独立命名、可移动的嵌入图块。代表鼠双联板分为 `PanelA_InVivo_Images` 与 `PanelB_ExVivo_Images` |
| `Colorbar` 或 `Colorbars` | 独立嵌入的垂直色标条 |
| `Labels_Headers` | 标题、组别、鼠号、时点、器官与脚注 |

核对嵌入图元数等于有效图块数加色标数，外链数为零。逐份检查 200% PNG 与 `tiles_manifest.json`，尤其核实剔除格在定量、Prism 与拼图三处一致。

## 报告验收

### HTML 排版与交互

- 用 `@font-face` 和 `unicode-range` 分配字体。中文、中文标点与弯引号用微软雅黑（`Microsoft YaHei`），英文、数字、单位与公式变量用 `Arial`。公式用纯 CSS 的 `.eq-display`，不使用 `<math>`。每条 `<p>`、`<li>` 不超过 180 字，可见正文不含中圆点（U+00B7）。
- 表格数值最多保留 4 位小数，去掉末尾无效零。辐射效率等大数量级用大写 `E` 科学计数法，如 `3.6831E8`、`2E6`。保留 `roi_measurements.csv` 原始精度，使用未舍入值复算。缺测留空并说明原因。
- 分笼分组、全量审计、等面积核验、分组汇总、逐 ROI 测量和逐图块来源等多条件表格，均在顶部放置 `<select>` 组合下拉筛选栏、匹配行数与重置按钮。测试组合筛选、无匹配、重置及计数更新。

### 第 6 节终版 ROI 依据图

1. 紧接人工确认问答表，按活体时间序列、终末离体单鼠五脏器、终末离体同脏器跨组平板放置三个默认折叠的 `<details>`。省略未采集模块。
2. 从 `reviewed_run/reporting_audit.json` 的 `figures` 读取 `kind=qa` 的 `seq_ids` 与路径。逐一匹配 `reviewed_run/figures/qa/qa_*.png`，与活跃表的入选序列一一对应，不用自动提议稿替代。原 PNG 留存，报告内以最大宽 1160 px、JPEG 质量 85、4:4:4 无色度抽样编码为 base64，禁用 `loading="lazy"`。
3. 各部分提供时间点、组别、鼠号、器官、Bin、FOV、R2 等适用条件的组合下拉筛选，另配「指定帧定位」单选下拉、「上一帧」「下一帧」与点击全屏预览。核对筛选后的定位与步进范围。

### 自动检查与 PDF 抽检

- 检查 JavaScript 语法和运行错误为零，无 `NaN`、`undefined`、中圆点、MathML、懒加载或失效图片。检查字体分配、公式样式、段落长度、下拉栏、图片内联完整性和各模块入选帧数。
- 打印时自动清除筛选、隐藏控件、展开全部行和折叠块。依据图按横向 A4、2×2 网格每页最多 4 帧排版，保留图底 Mean、SBR 与饱和像素读数。
- 等待字体、内联图片和打印布局就绪，用本机 Edge 或 Chrome 同步执行 `--headless=new --no-pdf-header-footer --print-to-pdf="<report.pdf>" "<report_url>"`。检查退出码及 PDF 文件，渲染首页、全量审计表、等面积核验表、每种实有模块的依据图页和尾页交付总览。目检无乱码、截断、跨页撕裂和遗漏。

## 归档

通过终验后，除非另有约定，将 `<output_root>/<YYYYMMDD>/` 下所有实有的正式结果目录完整复制到 `<raw_batch_dir>/IVIS_Analysis_Results/`，与时间点目录及 `END` 并列。运行期不把该目录作为分析输出。按相对路径核对文件清单和核心产物 SHA-256，确认原始采集子目录未改动。
