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
pip install -r requirements.txt -r requirements-dev.txt
pip install -e .
```

```bash
# macOS / Linux
python3 -m venv .venv && source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt
pip install -e .
```

## 2. 运行与调试

```bash
# 启动服务和深色控制台
local-ai-hub serve --port 8765 --log-level debug

# 不安装包也可以从源码运行
$env:PYTHONPATH="src"; python -m local_ai_hub serve   # PowerShell
PYTHONPATH=src python -m local_ai_hub serve           # bash
```

调试建议：

- 用 `python -m local_ai_hub --data-dir .local-ai-hub-dev serve` 把运行时数据固定到仓库内（已在 `.gitignore` 屏蔽）。
- `GET /docs` 可直接调 API；`GET /api/v1/hardware?refresh=true` 会跳过 8 秒缓存。
- 前端是纯静态文件，改完刷新浏览器即可；若浏览器缓存了 `app.js`，用 `Ctrl+F5`。
- 模拟无 GPU 机器：在测试里构造 `hardware` dict，或在单元测试中传自定义 `hardware` 给 planner，不要改全局。

## 3. 测试与代码质量

```bash
ruff check src tests examples scripts
pytest -q
pytest --cov=local_ai_hub --cov-report=term-missing
```

测试必须离线、快速（目标 < 30 秒）且不触碰真实用户目录：

- 用 `AppPaths.resolve(data_dir=tmp_path)` 创建临时运行时目录；
- 用 `HubService(paths=paths)` 注入；
- 用 `httpx.MockTransport` 模拟 Supabase 响应，不请求真实网络；
- 扫描测试在 `tmp_path` 构造合成目录，必要时 monkeypatch `scanner.MIN_WEIGHT_BYTES`，不要依赖 `D:/ComfyUI` 是否存在。

CI（`.github/workflows/ci.yml`）在 Python 3.11/3.12/3.13 上执行 `ruff check` 与 `pytest -q`；提交前本地跑一遍可避免来回。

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
   - 本机已有模型加 `local_match.patterns`（要求每个 pattern 都能命中一个文件/路径；尽量使用独特文件名）；
   - 写 `deploy`（ollama / llama.cpp / comfyui / python）；
   - `source_url` 必须可核验，找不到就写 `local://...` 并说明，不要编造。
2. 如需让它在某档位优先，将它加入 `tiers.json` 的 `preferred[category]`（可多个，按顺序）；否则它仍会按 fit + `quality_score` 参与竞争。
3. 本地验证：

   ```bash
   local-ai-hub scan
   local-ai-hub tiers --tier extreme
   pytest -q
   ```

4. 发布到 Supabase（若已配置）：`python scripts/publish_catalog.py --dry-run` 后去掉 `--dry-run`。

## 6. 新增/调整一个档位

- `tiers.json` 的档位顺序被 `load_tiers()` 固定为 `easy/balanced/hard/extreme`；新增档位需同时更新 `TIER_ORDER`、前端 `meterMap` 与文档。
- 调整预算时注意三个变量互相制约：`ram_offload_gb`（有多少内存可借）、`disk_stream_gb`（是否允许 SSD 流式，需要 `disk_free >= size*1.15 + 8`）、`max_model_size_gb`（档位体积上限）。
- 改完后跑 `pytest -q`，并用 `local-ai-hub tiers` 检查四档位覆盖与警告是否符合预期。

## 7. 项目准入门槛（PR Checklist）

- [ ] `ruff check src tests examples scripts` 通过
- [ ] `pytest -q` 全绿
- [ ] 新增/修改接口有对应 API 测试
- [ ] 新增模型通过 `validate_catalog`，并填写真实 `source_url` 与许可证
- [ ] 不提交任何权重、缓存、`.env`、私钥或真实用户路径
- [ ] 用户可见文案为中文、深色模式对比度达标
- [ ] 如改变档位策略/目录版本，更新文档与 `changelog`

## 8. 发布流程

1. 更新 `pyproject.toml` 与 `src/local_ai_hub/config.py` 的版本号（当前 `0.2.0`）。
2. 本地 `scripts/build_dist.ps1` 或 `python -m build` 验证 sdist/wheel。
3. 打标签并推送：`git tag v0.2.0 && git push origin v0.2.0`。
4. `.github/workflows/release.yml` 自动创建 GitHub Release 并附加构建产物。
5. 若模型目录有更新，单独执行 `publish_catalog.py` 推到 Supabase，不需要发新版应用。

## 9. 参考实机开发注意

- 本机 Python 位于 `D:\AItools\python312\python.exe`；若有旧项目虚拟环境（如 `local-ai-hub/.venv`）可直接复用依赖跑测试，但提交前请确保 `requirements.txt` 自洽。
- 本机 ComfyUI 位于 `D:\ComfyUI\ComfyUI_windows_portable\ComfyUI`，llama.cpp 位于 `D:\llm\llama-win`，Qwen4 模型位于 `E:\llm\models`。这些路径只作为探测默认值/示例，**不要写死进核心逻辑**——新增逻辑必须支持环境变量或扫描结果驱动。
- Qwen4 的实测调优参数来自 `D:\llm\start-llama-server.ps1`（ncmoe=38、128K ctx、端口 8081），修改前先读脚本注释与基准日志，不要凭感觉降配。
- 修改扫描根目录时同步更新 `docs/ARCHITECTURE.md` 与测试夹具，避免文档漂移。