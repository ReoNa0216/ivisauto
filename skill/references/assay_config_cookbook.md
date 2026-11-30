# 预设与样本表

| 预设 | 标签来源与空间顺序 | 常用调整 |
| --- | --- | --- |
| `in_vivo_fluorescence_dir` | `L-20,21,24-R` 对应照片从左到右的三个鼠号 | `segmentation.rack_fraction` 控制顶部排除范围。鼠号空缺时可用 `mouse_slots` 指定样本数 |
| `ex_vivo_single_mouse_organs` | `Group=G2`、`Comment1=21` 对应 G2 组 21 号鼠。每行从左到右读取 `organ_rows` | 默认上排 Liver、Lung，下排 Heart、Spleen、Kidney。按实际摆位修改 |
| `ex_vivo_organ_cohort_grid` | `Group=Liver`、`Comment1=PBS-11,20,22+WT-12,21` 对应左列 PBS、右列 WT，列内鼠号从上到下 | `cohort_columns` 可在样本表中纠正组列和鼠号 |

每种提议附带暗区背景框。候选边界数量少于标注、组织相连或者组别不清楚时，查看 `QA_Notes` 并在编辑器里确认。`G1.2` 原样保留。`G2, G3` 整体保留为待确认的组标注，在 ROI 上逐只填写分组。

## 复用与修改 YAML

复制 `configs/presets/` 下最接近的文件到结果目录，以 `--config <file.yaml>` 运行。已知同通道比较口径时可写入固定上下限。

```yaml
assay: my_organ_panel
mode: ex_vivo_single_mouse_organs
calibration_scale_factor: 1.0
segmentation:
  min_area_fraction: 0.0006
  organ_rows:
    - [Liver, Lung]
    - [Heart, Spleen, Kidney]
plotting:
  colormap: Inferno
  vmin: 2.0e6
  vmax: 8.0e7
```

省略上下限时，从该通道全部输入图的有效像素样本求共享分位数。活体分位数在麻醉架排除区域以外估计。`lower_percentile` 和 `upper_percentile` 控制范围。`gamma` 调整白光显示，`opacity` 调整叠加透明度。可选色表为 `YellowHot`、`ReverseRainbow` 和 `Inferno`。

## 样本表

`inspect` 生成 `sample_sheet.csv`。手工创建时提供唯一的 `seq_id` 和 `click_dir`。相对路径从样本表所在目录解析。建议保存 `batch_dir` 和 `sequence_dir` 以记录来源及约束结果输出位置。

- `group`、`comment1`、`comment2`、`timepoint` 可覆盖扫描结果。`mouse_ids` 是字符串 JSON 数组，如 `["11","12","13"]`。`cohort_columns` 是 `[组名, [鼠号]]` 的 JSON 数组。编辑 `comment1` 后，清空这些 JSON 单元格可按新注释解析。
- `organ` 可显式覆盖同器官板的名称。修改组别或时间点后，先用一张图检查标签。
- `is_repeat=true` 时保留 ROI 明细并排除组汇总。确认采用复拍时，可在表中把原拍标记为 `true`，选用的复拍标记为 `false`，并在 `repeat_note` 记录原因。

复核后的几何和同通道色标保存在 `reviewed_rois.json`。终版重算时搭配相同的样本表和 YAML。
