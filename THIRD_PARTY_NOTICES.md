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

## 运行时依赖（不随仓库分发）

- [Pillow](https://python-pillow.org/) — HPND 许可，由生成器自动安装。
- [Rich](https://github.com/Textualize/rich) — MIT 许可，由生成器自动安装。
- SigLIP2 分类模型 — 由用户在界面中自行下载到 `models/`，模型文件不在仓库内，其许可以模型发布方为准。
