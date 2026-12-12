# 第三方说明

`evolvmem/web_static/architecture.html` 和 `workflow-diagram.html` 包含 Archify 2.13 生成的查看器代码，保留原有署名和链接。其 MIT 许可完整文本见 [LICENSES/Archify-MIT.txt](LICENSES/Archify-MIT.txt)，版权属于 tt-a1i（2026）及原始 architecture-diagram-generator 的 Cocoon AI（2025）。

Python 依赖由 `pyproject.toml` 声明并通过包管理器安装，各依赖遵循各自许可证。可选 GGUF 模型从 Nomic 官方模型仓库另行下载，模型文件不包含在源码包内，使用时应遵循模型仓库的许可说明。

本文件说明第三方组件的许可，不替代 EvolvMem 自身的项目许可证。

## V2 celestial workspace

- Inter variable Latin and Noto Sans SC variable, distributed locally via Fontsource under the SIL Open Font License 1.1. See LICENSES/Inter-OFL.txt and LICENSES/NotoSansSC-OFL.txt. The EvolvMem UI SC subsets are built from Noto Sans SC using scripts/build_celestial_type.py.
- Lucide vector icons, including upstream Feather artwork. See LICENSES/Lucide-ISC.txt for license and attribution.
- The celestial thumbnail atlas was created for this interface with OpenAI image generation. The sky itself is drawn locally on canvas.
