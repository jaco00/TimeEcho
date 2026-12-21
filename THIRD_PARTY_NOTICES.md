# 第三方组件与数据声明

TimeEcho 项目源码与文档以 [MIT License](LICENSE) 发布。以下第三方数据、库和素材按各自许可使用，特此声明并致谢。本文件仅作合规说明，不构成法律意见。

## 地图数据

### Esri 街道图底图

- **用途**：离线地图底图 `site/map.pmtiles`（z1–6 栅格 JPEG，约 40 MB，5460 块）。
- **来源**：Esri World Street Map，由 `fetch_tiles.py` 在联网环境下载后转换为单文件 PMTiles 存档，随 `site/` 部署；运行时零联网、零 Key。
- **署名**：Tiles © Esri
- **条款**：使用前请自行阅读并遵守 [Esri 法律条款](https://www.esri.com/en-us/legal/terms/full-master-agreement) 及相关底图服务条款。

> 原始瓦片目录 `site/maps/` 由 `.gitignore` 排除，不随仓库分发；仓库内只保留转换后的 `site/map.pmtiles`。

## 地名数据

### GeoNames

- **用途**：`geo_data/` 中的城市、行政区与国家信息，用于离线 GPS 反查（`geo_names.py`）。
- **许可**：[Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/)。
- **署名**：GeoNames
- **链接**：https://www.geonames.org/

## 前端依赖库

随 `site/vendor/` 一起分发，本地加载，不走 CDN。

| 组件 | 文件 | 许可 | 署名 / 链接 |
| --- | --- | --- | --- |
| MapLibre GL JS | `maplibre-gl.js` / `.css` | BSD-3-Clause | Copyright (c) 2023 MapLibre contributors · https://github.com/maplibre/maplibre-gl-js |
| pmtiles.js | `pmtiles.js` | BSD-3-Clause | Copyright 2021 Protomaps LLC · https://github.com/protomaps/PMTiles |

## 演示素材

`docs/images/project-intro.png` 中的照片墙素材来自 [Unsplash](https://unsplash.com/)，按 [Unsplash License](https://unsplash.com/license) 使用；其余为 TimeEcho 界面演示截图，不含任何真实个人影像。

## 运行时依赖

Python 依赖 [Pillow](https://python-pillow.org/)（HPND 许可）与 [Rich](https://github.com/Textualize/rich)（MIT 许可），由生成器启动时检测并自动安装。SigLIP2 分类模型由用户在界面中自行下载到 `models/`，模型文件不在仓库或 release 包内，其许可以模型发布方为准。

下面的外部命令行工具随 Windows release 包（`build_release.py` 生成的 zip）一起分发到 `bin/`，终端用户解压即用、无需下载；它们不受本项目 MIT 许可覆盖，按各自许可使用。仓库本身不包含这些二进制。

### FFmpeg / FFprobe

- **用途**：视频抽帧、转码与 VMAF 质量检查。
- **构建**：Windows x64 静态构建，GPL-3.0，包含 `libx265`、`libvmaf` 以及 NVENC / QSV / AMF 硬件支持（已实测）。
- **来源与对应源码**：
  - Gyan.dev codexffmpeg 9.0.2 essentials（zip SHA-256 `60F467265B1E312373DBCD92200C2618A74850F98D3D078E94296BB3FA2047BA`，源码 commit `46465995c991fe65c5de853fa79bddec09cd6c37`）。
  - BtbN FFmpeg-Builds 9.0.3（国内镜像 `https://registry.npmmirror.com/-/binary/ffmpeg-builds/v9.0.3/ffmpeg-9.0.3-win32-x64-gpl.tar.xz`，SHA-256 `f914ad1ae868c2364895a3a82aeedc00d46b1a6af438088dccc847166dff4a15`，源码 https://github.com/BtbN/FFmpeg-Builds/releases/tag/autobuild-2026-12-20-12-55）。
  - 具体版本以 release 包内 `ffmpeg.exe -version` 为准。
- **许可说明**：FFmpeg 可执行文件按 GPL-3.0 发布。若再分发这些 exe，需按 GPL-3.0 随附对应源码或源码获取方式。

### libavif avifenc / avifdec

- **用途**：图片工具的主编码器 `avifenc.exe` 及其解码 companion `avifdec.exe`。
- **构建**：libavif 1.3.0 Windows 预编译包，BSD-2-Clause，内含 dav1d 1.5.1 / aom 3.12.1。
- **下载地址**：https://github.com/AOMediaCodec/libavif/releases/download/v1.3.0/windows-artifacts.zip
- **SHA-256**：`a862255ec55d711ccc6c4982a7409cc1a69e3e1a1473275b57346462d715fc97`
- **源码**：https://github.com/AOMediaCodec/libavif/releases/tag/v1.3.0

### ImageMagick

- **用途**：HEIC / HEIF / JXL / JP2 / RAW / TIFF / WebP 等格式的转换工具 `magick.exe`。
- **构建**：ImageMagick 7.1.2-12 portable Q16-HDRI x64（`bdd4fa5:20251228`）。
- **下载地址**：https://github.com/ImageMagick/ImageMagick/releases/download/7.1.2-12/ImageMagick-7.1.2-12-portable-Q16-HDRI-x64.7z
- **SHA-256**：`0607e50b998efe17ae47dbd54dae5cc29a28f96ca7f16a5c2f7f10248a7b4812`
- **许可与源码**：https://imagemagick.org/script/license.php · https://github.com/ImageMagick/ImageMagick/releases/tag/7.1.2-12
