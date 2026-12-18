# 开发指南

## 1. 环境准备

- Python 3.11–3.13（开发机使用 3.12）
- Windows 10/11 或 macOS/Linux；扫描 ComfyUI/llama.cpp/NVIDIA 的路径在 Windows 上体验最完整，其他平台自动降级
- 可选：Git、Node.js（仅用于未来前端工程化，当前静态前端不需要）、Docker

```powershell
# Windows PowerShell
git clone https://github.com/i-am-cie/local-ai-hub-next.git
cd local-ai-hub-next
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

```bash
# macOS / Linux
python3 -m venv .venv && source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

依赖以 `pyproject.toml` 为单一来源；`uv.lock` 固定官方 PyPI（`https://pypi.org/simple`）的可复现解析（可用 `uv sync --extra dev` 代替上面的 pip 安装，CI 仍使用 pip + requirements-dev.lock）。更新锁文件用 `uv lock --default-index https://pypi.org/simple` 后执行 `uv export --frozen --extra dev --no-hashes --output-file requirements-dev.lock`；`python scripts/check_locks.py` 校验官方索引与两份锁文件版本一致。

## 2. 运行与调试

```bash
# 启动服务和深色控制台
local-ai-hub serve --port 8765 --log-level debug

# 不安装包也可以从源码运行
$env:PYTHONPATH="src"; python -m local_ai_hub serve   # PowerShell
PYTHONPATH=src python -m local_ai_hub serve           # bash
```

调试建议：

- 用 `python -m local_ai_hub --data-dir .local-ai-hub-dev serve` 或 `python -m local_ai_hub serve --data-dir .local-ai-hub-dev` 把运行时数据固定到仓库内（已在 `.gitignore` 屏蔽）。
- `GET /docs`、`GET /redoc` 可直接调 API（Swagger UI / ReDoc 资源自托管在 `static/vendor/`，不访问外部 CDN；`static/vendor/*` 与 `py.typed` 已包含在 wheel/sdist 包数据中，`VENDORED.md`、两个 `.LICENSE.txt` 与 `scripts/vendor_manifest.json` 记录版本/来源/SHA256，`python scripts/check_vendor.py` 在 CI 与 Release 中校验；v7 起不再随包附带空节点 ComfyUI 工作流文件）；`GET /api/v1/hardware?refresh=true` 会跳过 45 秒缓存（`HubService` 的硬件/环境探测带 single-flight 锁与返回深拷贝，扫描与档位缓存也有线程锁；档位结果按显式依赖 `catalog.version / hardware.captured_at / hardware_revision / scan.scanned_at / config_revision / env_revision / installed_signature` 缓存）。硬件与工具链探针并行执行。
- 前端是纯静态文件，改完刷新浏览器即可；若浏览器缓存了 `app.js`，用 `Ctrl+F5`。
- 模拟无 GPU 机器：在测试里构造 `hardware` dict，或在单元测试中传自定义 `hardware` 给 planner，不要改全局。

## 3. 测试与代码质量

```bash
ruff check .
ruff format --check .
mypy
pytest -q
# 与 CI 一致（覆盖率门禁 ≥85%，CI 还设置 LAH_DISABLE_NETWORK=1）
pytest -q --cov-branch
# 与 CI 一致（分支覆盖率门禁 ≥85%，CI 还设置 LAH_DISABLE_NETWORK=1）
pytest -q --cov=local_ai_hub --cov-branch --cov-report=term-missing --cov-fail-under=85
```

测试必须离线、快速（目标 < 30 秒）且不触碰真实用户目录：

- 用 `AppPaths.resolve(data_dir=tmp_path)` 创建临时运行时目录；
- 用 `HubService(paths=paths)` 注入；`tests/test_api.py` 的 fixture 会用
  `monkeypatch` 把 `local_ai_hub.service.detect_hardware` / `detect_environment`
  替换为固定夹具，不会触发真实的 `nvidia-smi` / PowerShell / git / node / docker 探测；
- `tests/conftest.py` 的 `_isolate_env` 会清理 `SUPABASE_*`、`LAH_MODEL_ROOTS`、
  `LAH_TOOLS_ROOT`、`COMFYUI_DIR`、`LLAMA_CPP_DIR`、`LAH_DISABLE_NETWORK`、
  `LAH_ALLOW_CUSTOM_SUPABASE` 等环境变量，避免宿主机配置渗入测试；
- `pyproject.toml` 已设置 `addopts = "-ra --import-mode=importlib"`，即使 `tests/` 没有 `__init__.py`、父目录存在同名测试文件，也能从任意工作目录稳定收集；
- 测试注入 `create_app(service=...)` 后请使用 `TestClient(app, base_url="http://127.0.0.1:8765")`（默认的 `http://testserver` 会被 Host 白名单按预期拒绝为 400）；
- 用 `httpx.MockTransport` 模拟 Supabase 响应，不请求真实网络；需要构造客户端的测试先清掉 `LAH_DISABLE_NETWORK`，并另写用例验证该开关开启时客户端直接拒绝；
- 扫描测试在 `tmp_path` 构造合成目录，必要时 monkeypatch `scanner.MIN_WEIGHT_BYTES`，不要依赖某个固定盘符目录是否存在；
- 本机路径只放 `~/.local-ai-hub/local_overrides.json`（见 `examples/local_overrides.example.json`），不要把作者机器路径写进源码、目录数据或测试默认值。

CI（`.github/workflows/ci.yml`）：支持 `workflow_dispatch`，在 Ubuntu 上 Python 3.11/3.12/3.13 执行 `scripts/check_version.py`（无 tag 模式校验 pyproject 与 config，PR 也跑）、`python scripts/check_vendor.py`（3.12 校验 vendor 哈希与许可证清单）、`python scripts/check_locks.py`（3.12 校验 uv.lock 官方 PyPI 与 requirements-dev.lock 一致）、`ruff check .`、`ruff format --check .`、`mypy`（检查 `src/local_ai_hub` 与 `scripts`）、`node --check src/local_ai_hub/static/app.js`（Python 3.12 矩阵）、PR 目录版本检查与带分支覆盖率门禁（`--cov-branch --cov-fail-under=85`）的 `pytest`，并设置 `LAH_DISABLE_NETWORK=1`；另有一个最低依赖版本 job（Python 3.12，固定 `fastapi 0.116.0 / starlette 0.46.2 / httpx 0.28.1 / pydantic 2.11.7 / uvicorn 0.30.0 / psutil 6.0.0`，验证声明下界）；另有 `windows-latest` 与 `macos-latest` 冒烟 job（macOS hosted runner 排队时间长，macOS job 只在 PR 与 `workflow_dispatch` 运行，不重复阻塞 main push；CI 配置了按 ref 的 `concurrency` 与每 job `timeout-minutes: 30`）；Python 3.12 会把 `examples/custom_hardware_plan.py` 的输出作为 CI artifact 上传（仓库不再跟踪生成的 JSON）。依赖只维护 `pyproject.toml` 一处，`requirements.txt`/`requirements-dev.txt` 仅用 `-e .` / `-e .[dev]` 引用它；`uv.lock` 固定解析结果，`requirements-dev.lock` 由 `uv export --frozen --extra dev --no-hashes` 生成并供 CI 用 `pip install -r requirements-dev.lock` 安装精确版本（需要 `uv sync --extra dev` 时使用）。`release.yml` 发版前同样先跑版本一致性检查、`check_vendor.py`、`ruff check .`、`ruff format --check .`、`mypy`、带 ≥85% 分支覆盖率门禁的 `pytest` 与 `twine check`，随后在全新 venv 安装构建出的 wheel 做冒烟检查（`model_catalog.json`、`tiers.json`、`static/index.html`、`static/vendor/swagger-ui-bundle.js`、`static/vendor/VENDORED.md`、`py.typed` 是否存在），全部通过后才创建 GitHub Release 并附加构建产物。所有 GitHub Actions 均固定到 commit SHA，并配置 Dependabot 每周更新。

## 4. 代码约定

- Python：类型标注 + `from __future__ import annotations`；模块级常量大写；不引入隐式全局状态（缓存集中在 `HubService`）。
- 错误处理：探针类函数吞掉单点异常并返回降级值；业务错误抛 `CatalogError` / `TierConfigError` / `SupabaseError`；API 层转 `HTTPException`。
- 扫描器**只读**：禁止 `unlink/rmtree/move/rename`。
- 前端：不引入构建链；动态 HTML 必须 `esc()`；状态集中 `state`；网络请求统一 `api()`。
- 提交信息：`feat: ...` / `fix: ...` / `docs: ...` / `test: ...` / `chore: ...`，一次提交只做一件事。

## 5. 新增一个模型（目录维护）

1. 编辑 `src/local_ai_hub/data/model_catalog.json`：
   - `version` +1，更新 `updated_at`，在 `changelog` 记一行；
   - 在 `models` 追加完整条目（参考现有模型，22 个必填字段缺一不可）；
   - 选定 `category`、`runtime`、`tier_tags`；社区估算体积标注为估算，官方数据标注来源；
   - 本机已有模型加 `local_match.patterns`（要求每个 pattern 都能命中一个文件/路径；尽量使用独特文件名；Ollama 条目额外按 `model:tag` 与 manifest 相对路径匹配，可同时声明 `downloadable: true`）；其他用户可在 `local_overrides.json` 的 `local_match` 中用自定义文件名覆盖；
   - 写 `deploy`（ollama / llama.cpp / comfyui / python）；ComfyUI 条目只需 `workflow` 为 snake_case id，可选结构化 `download: {repo, file, dest}`（不要用 `note` 自由文本当下载目录），不再新增占位 JSON 文件；llama.cpp 可用 `filename` 指定精确 GGUF 文件名；python 可下载条目用 `download: {repo, file, include?}` 指定完整文件清单；`validate_catalog` 仍校验可选字段类型；
   - `source_url` 必须可核验的一手官方或托管页面（HTTPS；内置目录已不使用 `local://`，远程快照还要求域名属于受信任列表），找不到可靠来源就不要编造第三方博客链接；
2. 如需让它在某档位优先，将它加入 `tiers.json` 的 `preferred[category]`（可多个，按顺序）；否则它仍会按 fit + `quality_score` 参与竞争。干净机器可下载条目不足时优先补充可下载模型，而不是把本机专属条目排进首选。
3. 本地验证：

   ```bash
   local-ai-hub scan
   local-ai-hub tiers --tier extreme
   pytest -q
   ```

4. 发布到 Supabase（若已配置）：`python scripts/publish_catalog.py --dry-run` 后去掉 `--dry-run`。

## 6. 新增/调整一个档位

- `tiers.json` 的档位顺序被 `load_tiers()` 固定为 `easy/balanced/hard/extreme`；新增档位需同时更新 `TIER_ORDER`、后端 `pressure_percent` 压力值计算（`pressure_label="档位固有压力"` / `pressure_basis="tier_budget"`）、前端渲染与文档（前端不再维护 `meterMap` 假数据）。
- 调整预算时注意几个变量互相制约：`ram_offload_gb`（最多借多少内存；规划基准是稳定的总内存 `ram_planning_gb`，实际取 `min(budget, ram_planning - reserve)`，`reserve = max(reserve_ram_gb, 系统预留下限：Windows 4 / macOS 3.5 / Linux 3 GB)`，当前可用内存只用于低内存警告）、`vram_cap = max(0, vram - 0.75)`（预留桌面/驱动占用）、`disk_stream_gb`（是否允许 SSD 流式：按「下载后状态」判断，`download_size = installed ? 0 : size * 1.05`，`disk_known` 由探测结果决定，未知磁盘容量时跳过 `disk_ok` 限制（不再当成 0 GB），`disk_ok = !disk_known || disk_free - download_size >= 8`；流式容量 `disk_stream = min(budget, size)` 且仅在 `disk_ok` 时启用；未安装模型 `disk_ok=False` 在任何档位都判 `insufficient`，已安装模型在 `disk_free >= 8GB` 时 fit 不随空闲空间下降而恶化）、`max_model_size_gb`（档位定位/意图护栏，**不随显存放大**：24GB 卡上 easy=9 / balanced=12 仍会挡住 12GB 大模型，而 hard=28 / extreme=80 正常接纳；超限原因写「超出档位定位上限」，fit 带 `tier_size_cap_gb`）。`reference_vram_gb / reference_ram_gb` 只用于低配警告，不封顶实际显存；纯 CPU 机器自动忽略卸载与磁盘流式，并按规划内存驻留与 9GB 体积上限评估。`summary.planning_basis` 必须保留，CLI/UI 都会展示；`summary.disk_budget` 汇总整档下载体积（未安装条目计入 1.05 冗余）+ 最大页面文件需求并与目标盘剩余空间比较，`estimated_download_gb` 同样按 1.05 计算，`total_model_size_gb` 对已安装首选使用实际 `local_size_gb`；`disk_budget.disk_known` 暴露磁盘容量是否已知。候选排序在非 `extreme` 档先比较 residency（`ideal/good/tight` 优先于 `extreme` SSD 流式），同层再按 `preferred` 排名 / fit / 编辑打分；`extreme` 档保留策划的流式首选。
- 改完后跑 `pytest -q`，并用 `local-ai-hub tiers` 检查四档位覆盖与警告是否符合预期。

## 7. 项目准入门槛（PR Checklist）

- [ ] `ruff check .`、`ruff format --check .` 与 `mypy` 通过（与 CI 完全一致，不要只跑子目录）
- [ ] `pytest -q` 全绿；改动核心逻辑时本地跑 `--cov=local_ai_hub --cov-fail-under=85`
- [ ] 新增/修改接口有对应 API 与安全边界测试（跨源写拒绝、Host 校验、路径白名单）
- [ ] 新增模型通过 `validate_catalog`，并填写真实 `source_url` 与许可证；`release` 使用 `YYYY-MM`；ComfyUI `workflow` 为 snake_case id；可选字段（`tags` / `description` / `badge` / `requires_pagefile_gb` / `changelog` / `deploy`）类型也需通过校验
- [ ] 前端 `node --check src/local_ai_hub/static/app.js` 通过
- [ ] 不提交任何权重、缓存、`.env`、私钥或真实用户路径
- [ ] 用户可见文案为中文、深色模式对比度达标
- [ ] 如改变档位策略/目录版本，更新文档与 `changelog`

## 8. 发布流程

1. 更新 `pyproject.toml` 与 `src/local_ai_hub/config.py` 的版本号（当前 `0.3.7`，并同步 `uv.lock` 中本地包版本）。
2. 本地 `scripts/build_dist.ps1` 或 `python -m build` 验证 sdist/wheel（确认 `data/*.json`、`static/vendor/*`（含 `VENDORED.md` 与 `.LICENSE.txt`）和 `py.typed` 入包；不再有 `data/workflows/`）。
3. 打标签并推送：`git tag v0.3.7 && git push origin v0.3.7`；`python scripts/check_version.py v0.3.7` 会校验 tag、`pyproject.toml` 与 `config.APP_VERSION` 三处一致（不带参数时只比较后两处，PR CI 每次都会运行）。
4. `.github/workflows/release.yml` 先执行版本校验、`check_vendor.py`、`ruff check .`、`ruff format --check .`、`mypy`、带覆盖率门禁的 `pytest`、`python -m build`、`twine check dist/*`、wheel 安装冒烟，全部通过后才创建 GitHub Release 并附加构建产物。
5. 新增/修改测试注意覆盖损坏配置（如 `{"supabase": ["oops"]}`、非 UTF-8 字节的 `local_overrides.json` / `remote_catalog.json` / `settings.json`）、带空格/引号/括号/逗号/中文紧贴路径脱敏、中文斜杠 prose 不被脱敏误伤、用户主目录脱敏为 `<用户目录>`、Ollama 目录显式加入 `model_roots` 与共享 blob 多 tag、ComfyUI 形态根目录下通用模型保底扫描、`~` 路径展开、远程 `deploy.comfyui.note` 换行注入拒绝、远程 `llama_cpp.args` 白名单、`release`/`workflow` 尾随换行拒绝、Supabase URL 端口校验、未知磁盘容量、低配 hard 档排序、旧目录 NEW 抑制、扫描截断原因、macOS/Linux DRM 探测与 `check_vendor`；日志相关断言使用 `caplog`，不要假设 stderr 为空。

## 9. 参考实机开发注意

- 版本号只维护两处：`pyproject.toml` 与 `src/local_ai_hub/config.py` 的 `APP_VERSION`（前端版本由 `/api/v1/dashboard` 的 `app.version` 运行时注入，不再硬编码）。
- 参考实机（Intel i7-13700HX / RTX 5060 Laptop 8GB / 15.72GB 内存 / Windows 11）的路径信息只作为示例放在 `examples/local_overrides.example.json`：`model_roots / comfyui_dir / llama_cpp_dir / tools_root`（以及可选的 `local_match` 自定义文件名覆盖、`python_exe` 解释器覆盖）写入 `~/.local-ai-hub/local_overrides.json`（控制台「本机扫描」页可直接保存并热重扫），工具链占位符也可通过 `LAH_TOOLS_ROOT` / `LLAMA_CPP_DIR` / `COMFYUI_DIR` 环境变量覆盖（环境变量优先）。
- Qwen4 的实测调优参数（ncmoe=38、128K ctx、端口 8081）来自参考实机启动脚本注释，已写入目录条目的 deploy/description；修改前先核对脚本注释与基准日志，不要凭感觉降配。
- 修改扫描根目录时同步更新 `docs/ARCHITECTURE.md` 与测试夹具，避免文档漂移。