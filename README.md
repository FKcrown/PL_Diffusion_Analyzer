# PL Diffusion Analyzer v2.0

面向时间分辨光致发光显微成像（TRPL Microscopy）与载流子/激子扩散分析的现代化 Windows 桌面科研软件（PySide6 + QFluentWidgets）。

## 核心特性

- **原生 SDT 内存直通 + 兼容旧版 ASC**：默认直接读取 Becker & Hickl `.sdt` 二进制数据至紧凑 `uint16` 内存数组（单文件缓存 `LRU = 1`，`256×256×4096` 约 `512 MiB`），免去生成 512 MB 中间 `.asc`；兼容历史 `.asc` 导入，并保留可选另存兼容版 `.asc` 开关。
- **三步流式工作台**：`1. PL 预览与导出` → `2. 导出结果` → `3. MSD 分析`，默认跟随 Windows 系统主题（支持浅色/深色/自动切换）。
- **大画幅双图预览与逐帧追峰斜向剖面**：胶片级时间轴滑块实时浏览载流子二维扩散；右栏内嵌式「斜线剖面设置」支持线段/直线模式、角度预设与**追踪每个时间点的峰值亮度位置**。
- **Origin 风格 MSD 扩散分析与出版级出图**：后台异步调用 OriginPro `NLFit`（`GaussAmp` / `Gauss`）；内置 5 套科研配色、4 套散点图案组（含防遮挡空心几何）与隔点抽稀；支持图上横向拖选多段线性拟合、原始坐标 OLS 汇总与 300/600 DPI 分别/批量导出。
- **聚光灯交互式引导**：首次启动自动呈现 6 步跨页聚光灯使用引导，支持 `Esc` 跳过与随时重播。

## 快速运行与打包

```powershell
# 运行测试
pytest -q

# 启动桌面端
python tools\app_entry.py

# 打包单文件便携版 .exe
powershell -ExecutionPolicy Bypass -File .\tools\build_portable.ps1 -Mode onefile
```
