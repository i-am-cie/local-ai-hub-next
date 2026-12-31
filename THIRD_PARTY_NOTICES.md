# Third-Party Notices

本项目自 v0.27.1 起以 **GNU AGPL v3.0（AGPL-3.0-only）** 许可证发布，全文见 [`LICENSE`](LICENSE)；更早版本保持其原 MIT 授权，不追溯失效。本文件汇总本项目直接依赖的第三方 Python 库、可选桌面端组件与前端静态资产的版权与许可证归属；**版权与许可证全文以各上游项目仓库为准**，本文件不替代上游 LICENSE 文本。

## 自研原生扩展（无第三方依赖）

| 组件 | 用途 | 来源 / 许可证 |
| --- | --- | --- |
| `_native_core`（`native/lah_native.cpp`，C++17，Python C API + `std::thread`） | 清单 / 批量文件完整性校验的原生加速；含自研标量 FIPS 180-4 SHA-256 | 项目自研，随本项目按 AGPL-3.0-only 分发（历史版本为 MIT）；**未引入任何第三方 C/C++ 库**，编译产物 `_native_core*.pyd` 随安装包分发 |

纯 Python 回退模块 `local_ai_hub/native_core.py` 与上述扩展实现同一契约，不依赖第三方组件。

## Python 运行时依赖

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| [fastapi](https://github.com/fastapi/fastapi) | Web 框架与 REST API | MIT |
| [uvicorn](https://github.com/encode/uvicorn) | ASGI 服务运行器 | BSD-3-Clause |
| [httpx](https://github.com/encode/httpx) | HTTP 客户端（Supabase / GitHub 目录与更新源） | BSD-3-Clause |
| [psutil](https://github.com/giampaolo/psutil) | CPU / 内存 / 磁盘系统信息探测 | BSD-3-Clause |
| [pyyaml](https://github.com/yaml/pyyaml) | YAML 解析 | MIT |

## 桌面端（可选依赖，`requirements-desktop.txt`）

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| [PySide6-Essentials](https://doc.qt.io/qtforpython/) | Qt for Python 原生桌面界面 | LGPL-3.0 |
| [pyinstaller](https://github.com/pyinstaller/pyinstaller) | 打包 Windows 单文件 EXE | GPL-2.0-or-later（带 bootloader 例外：打包出的可执行文件可按自身条款分发） |
| [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) | ffmpeg 可执行文件回退来源（可选最佳尝试探测）；包装层与包内 FFmpeg 二进制许可拆分见下文 [imageio-ffmpeg 包装层与包内 FFmpeg 二进制](#imageio-ffmpeg-包装层与包内-ffmpeg-二进制许可拆分) | 包装层 BSD-2-Clause；包内 FFmpeg 二进制 GPL 系 |

### imageio-ffmpeg 包装层与包内 FFmpeg 二进制（许可拆分）

打包到桌面安装包的 `imageio-ffmpeg` 由**两层独立版权**组成，须分别归属；下表与条款以各上游发布物为准，本项目不改写、不替代上游 LICENSE 原文。

| 层级 | 组件 / 版本 | 版权归属 | 许可证与条款 | 来源 / 源码获取 | 随包校验信息 |
| --- | --- | --- | --- | --- | --- |
| Python 包装层 | `imageio-ffmpeg` 0.8.2（wheel：`imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl`） | Copyright (c) 2019–2025, imageio | **BSD 2-Clause License**：源码再分发须保留版权声明、条件清单与免责声明；二进制再分发须在文档/随附材料中复现同样声明；无担保（AS IS）。全文见 wheel 内 `imageio_ffmpeg-0.8.2.dist-info/licenses/LICENSE`，随安装包置于 `imageio_ffmpeg-0.8.2.dist-info/licenses/` | 上游源码：https://github.com/imageio/imageio-ffmpeg | wheel 大小 38,893,844 字节；SHA-256 `C5D528E1DAA9C17C71D7A600C31E1A0983CA739A20DD014159B2B7431B0B1EA7` |
| 包内 FFmpeg 二进制 | `ffmpeg-win-x86_64-v9.0.2.exe`（`ffmpeg version 9.0.2-essentials_build-www.gyan.dev`，gcc 16.2.0 / MSYS2 构建） | Copyright (c) 2000–2026 the FFmpeg developers | **GPL 系构建**：构建配置含 `--enable-gpl --enable-version3`（同时静态链接 x264/x265/xvid/opus/vorbis 等 GPL/系统编解码库）；具体许可证版本（GPLv2+/GPLv3+）与允许/限制条款以 FFmpeg 官方 LICENSE 与 gyan.dev 构建说明为准。本项目未修改该二进制 | FFmpeg 源码：https://git.ffmpeg.org/ffmpeg.git ；gyan.dev Windows 构建：https://www.gyan.dev/ffmpeg/builds/ | 二进制 105,423,872 字节；SHA-256 `3256173F3F8BFFD7DF12227C68ADF68025EDB1832273A9530688A7BB1ED8EDEC` |

补充说明：

- 该 wheel **只附带 ffmpeg，未附带 ffprobe**；若运行环境依赖 ffprobe 元数据校验，需另行提供系统 ffprobe 或后续补充回退二进制。
- 包装层 BSD-2 与 FFmpeg GPL 系条款并存于同一安装包；GPL 二进制作为独立可执行文件被子进程调用，未静态链入本项目自研代码。
- 上表版本与哈希对应验收构建所用官方 wheel；后续升级版本时须同步更新本节版本号、二进制名与 SHA-256。

## 开发工具（`[project.optional-dependencies].dev`）

| 组件 | 用途 | 许可证 |
| --- | --- | --- |
| [pytest](https://github.com/pytest-dev/pytest) | 测试框架 | MIT |
| [pytest-cov](https://github.com/pytest-dev/pytest-cov) | 覆盖率插件 | MIT |
| [ruff](https://github.com/astral-sh/ruff) | lint 与格式化 | MIT |
| [mypy](https://github.com/python/mypy) | 静态类型检查 | MIT |
| [Nuitka](https://github.com/Nuitka/Nuitka) | 构建期把 `security/integrity.py` 编译为本地 `.pyd`；**仅构建期开发工具，不随安装包分发** | Apache-2.0 |

## 前端静态资产

控制台 `/docs`、`/redoc` 使用的 Swagger UI 与 ReDoc 为自托管静态资源（不访问外部 CDN），其版本、来源、SHA-256 与许可证清单见：

- [`src/local_ai_hub/static/vendor/VENDORED.md`](src/local_ai_hub/static/vendor/VENDORED.md)
- 随包附带的 `swagger-ui-bundle.js.LICENSE.txt`、`redoc.standalone.js.LICENSE.txt`
- 校验清单：[`scripts/vendor_manifest.json`](scripts/vendor_manifest.json)

其中 `swagger-ui-dist` 为 Apache-2.0，`redoc` 为 MIT。

## 其他说明

- 上表之外的传递依赖（例如 starlette、pydantic、pydantic-core、anyio、h11、httpcore、idna、httptools、uvloop、websockets、certifi、packaging、pluggy 等）由上述直接依赖间接引入，其许可证与版权以各自上游项目为准；锁定后的完整解析结果见 [`uv.lock`](uv.lock)。
- 模型权重不随本项目分发；每个模型的许可证（Apache-2.0、MIT、Gemma Terms、CreativeML OpenRAIL++-M、MiniMax H3 Community License 等）以各自模型卡为准，使用前请自行核对。


## PySide6 / LGPL 兼容说明

- 桌面端使用 **PySide6（Qt for Python）**，其以 LGPLv3 授权。本项目以独立 Python 进程动态导入 PySide6 / Qt 共享库，未修改 Qt 源码，也未静态链接；用户可自行替换兼容版本的 Qt/PySide6 库。
- PySide6 wheels 中的 Qt 库与相关许可证文本随安装包/依赖目录分发，版权归 The Qt Company 及其贡献者所有。
- 本项目自身按 AGPL-3.0-only 分发，与上述第三方许可证并存；第三方组件的许可证全文以其上游发布物为准。
