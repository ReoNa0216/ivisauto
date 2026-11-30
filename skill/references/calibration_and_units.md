# IVIS 定标与 ROI 单位

## 从原始计数到定标图

用 `float64` 从 `luminescent.TIF` 逐像素扣除 `readbiasonly.TIF`。缺少偏置图时扣元数据里的 `Read Bias Level`。用 3×3 第 2 大、第 3 大和局部中位数检查孤立脉冲。保留多像素支持的信号峰，并记录替换点数。

参考图和信号图尺寸不同时，整数倍用块均值，其余尺寸用 SciPy 线性缩放。信号和参考各自按 FOV 匹配最近的 Shelf，使用对应 f 数的 FF5 系数。坐标在信号栅格上取像素中心，响应函数下限为 `0.1`。

```text
x_cm = (x + 0.5 - width / 2) * (fov / width)
y_cm = (y + 0.5 - height / 2) * (fov / width)
r = hypot(x_cm - x0, y_cm - y0)
ff = max(0.1, k0 + k1*r + k2*r^2 + k3*r^3 + k4*r^4)

hc_uJ = 6.62607015e-34 * 2.99792458e8 / (ex_central_nm * 1e-9) * 1e6
K = (c_lum / c_ref) * (t_ref / t_lum) * (b_ref / b_lum)^2 * nd_ex / hc_uJ / (em_T * em_R)
RE = calibration_scale_factor * K * (D_clean / ff_lum) / (ref_rebin / ff_ref)
L  = calibration_scale_factor * (D_clean * c_lum) / (t_lum * b_lum^2 * ff_lum)
```

荧光及其参考图齐备时输出 Radiant Efficiency，单位为 `[p/s/cm^2/sr] / [uW/cm^2]`。生物发光或荧光参考图缺失时输出 Radiance，单位为 `p/s/cm^2/sr`。荧光参考值非正的像素计入无效质控。实际使用的 `calibration_scale_factor` 写入审计，默认 `1.0`。Living Image 4.8.4 定量回归需要同一组采集与对应金标准导出。

## ROI 光栅化和物理求和

`geometry_px` 用图像边缘坐标，左上为 `(0, 0)`，像素中心为 `(column + 0.5, row + 0.5)`。矩形使用左闭右开区间，椭圆和多边形包含边界上的像素中心。`geometry_cm` 以图像中心为原点，向右、向下为正。正角度在画面中按顺时针旋转。

```text
pixel_area_cm2 = (FOV / n_px)^2
area_cm2 = pixel_count * pixel_area_cm2
avg_re = mean(signal[mask])
total_re = 4 * pi * area_cm2 * avg_re
bg_subtracted_avg_re = avg_re - bg_avg_re
bg_subtracted_total_re = 4 * pi * area_cm2 * bg_subtracted_avg_re
sbr = avg_re / max(bg_avg_re, 1e-12)
```

荧光的总量单位为 `[p/s] / [uW/cm^2]`，生物发光为 `p/s`。`quantity`、`unit` 和 `total_unit` 指示每行的量纲，数值列沿用 `avg_re`、`total_re`。同图有多个背景框时，取其像素并集的均值。无有效背景或 ROI 含无效定标像素时，相应结果留空。负净信号保留。

饱和阈值为 CCD 饱和上限的 95%，默认上限 `61000`。饱和由原始计数判断。`raw_color_table_max_ratio` 是定标图峰值（`calibrated_peak`）除以元数据 `Raw Color Table Max`，用于核对定标一致性与识别极值偏移。

仪器量纲和显示约定参见 [Living Image 4.5.4 IVIS Spectrum 软件手册](https://www.biotech.cornell.edu/sites/default/files/2020-06/IVIS%20Spectrum%20software%20manual.pdf)。
