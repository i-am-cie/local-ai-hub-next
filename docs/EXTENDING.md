# 扩展指南

> **历史参考文档**：本文基于早期 `app/` + Web 控制台源码结构编写，部分路径与接入方式已不适用于当前 `src/local_ai_hub/` 桌面版代码。当前架构请以 [`ARCHITECTURE.md`](ARCHITECTURE.md) 为准；新增模型、端点、Skill 与 MCP 的现行方式请参考 `lifecycle/` 与 `desktop/` 源码。

Local AI Hub 在模型目录、运行时适配器、扫描来源、MCP 工具、技能、工作流模板与前端页面七个层面预留了扩展接口。本文说明每类扩展的接入方式、示例与测试建议。

## 1. 新增模型（无需改代码）

编辑 `app/data/model_catalog.json`，在 `models` 数组追加对象。字段参考（以 `qwen3-8b` 为例）：

```json
{
  "id": "qwen3-8b",
  "name": "Qwen3 8B",
  "category": "text",
  "vendor": "Alibaba Qwen",
  "params_b": 8.2,
  "quant": "Q4_K_M",
  "size_gb": 5.2,
  "min_vram_gb": 6,
  "recommended_vram_gb": 8,
  "min_ram_gb": 12,
  "recommended_ram_gb": 16,
  "min_disk_gb": 15,
  "license": "Apache-2.0",
  "runtime": "ollama",
  "runtimes": ["ollama"],
  "capabilities": ["chat", "reasoning", "multilingual", "tool-calling"],
  "tags": ["中文优先", "综合首选", "工具调用"],
  "description": "通义千问 Qwen3 系列 8B 稠密模型，……",
  "highlights": ["中文问答与写作表现优秀", "……"],
  "quality_score": 8.6,
  "speed_score": 8.0,
  "release": "2025-04",
  "support_level": "ready",
  "source_url": "https://ollama.com/library/qwen3",
  "deploy": {
    "ollama": {
      "model": "qwen3:8b",
      "pull": "qwen3:8b",
      "default_port": 11434,
      "context_length": 32768
    }
  },
  "workbench": {
    "type": "chat",
    "defaults": {
      "temperature": 0.7,
      "max_tokens": 1024,
      "system_prompt": "你是一个运行在本地的中文 AI 助手。"
    }
  }
}
```

说明：

- `category` 必须是下列之一：`text`、`image`、`video`、`3d`。
- `runtime` / `runtimes` 对应 `app/deploy/adapters` 中已注册的适配器 id（默认 `ollama`、`comfyui`、`python`）。
- `deploy.<runtime>` 是适配器读取的配置；不同运行时的字段不同：
  - `ollama`：`model`（Ollama 模型名）、`pull`（拉取引用）、`default_port`、`context_length`；
  - `comfyui`：checkpoint / 下载地址、目标目录、自定义节点、端口等（参考现有 image / video 条目）；
  - `python`：源码仓库、安装方式、入口脚本、默认端口等（参考 `triposg` / `hunyuan3d-2` 条目）。
- `support_level`：`ready`（稳定可用）或 `experimental`（实验性，工作台可能返回不支持说明）。
- `workbench.type`：`chat` / `image` / `video` / `3d`；`defaults` 传给工作台作为默认参数。
- 保存后推荐引擎、模型广场、MCP `list_catalog_models` 与智能管家会自动识别新模型；无需重启（目录对象按实例加载，修改后重启服务最稳妥）。

## 2. 新增运行时适配器（`RuntimeAdapter`）

在 `app/deploy/adapters/` 新增模块，继承 `RuntimeAdapter`（`app/deploy/adapters/base.py`），实现 7 个部署阶段与生命周期方法，然后在 `app/deploy/adapters/__init__.py::default_adapters()` 注册。

```python
# app/deploy/adapters/my_runtime.py
from __future__ import annotations
from typing import Any

from app.deploy.adapters.base import RuntimeAdapter
from app.deploy.context import DeployContext, DeployError


class MyRuntimeAdapter(RuntimeAdapter):
    id = "my_runtime"
    label = "My Runtime"

    def stage_preflight(self, ctx: DeployContext) -> dict[str, Any]:
        cfg = (ctx.model.get("deploy") or {}).get("my_runtime") or {}
        ctx.log("检查 My Runtime 环境…")
        ctx.progress(20, "检查磁盘与依赖")
        rc, out, err = ctx.runner.run(
            ["my-runtime", "--check"],
            timeout=60,
            on_chunk=ctx.log_stream,
            cancel_event=ctx.cancel_event,
        )
        if rc != 0:
            raise DeployError(f"My Runtime 不可用：{err or out}")
        return {"detail": "预检通过"}

    def stage_prepare_runtime(self, ctx: DeployContext) -> dict[str, Any]:
        ctx.log("准备运行时…")
        return {"detail": "已就绪"}

    # stage_download / stage_configure / stage_install_deps / stage_start_service / stage_verify
    # 未实现的阶段直接返回 {"skipped": True} 即可。

    def start_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        return {"status": "running", "detail": "已启动"}

    def stop_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        return {"status": "stopped", "detail": "已停止"}

    def uninstall_model(self, record: dict[str, Any], settings: dict[str, Any], paths: Any, pm: Any) -> dict[str, Any]:
        return {"removed": True, "detail": "已卸载"}

    def refresh_status(self, record: dict[str, Any]) -> str | None:
        return None

    def logs(self, record: dict[str, Any], tail: int = 200) -> str:
        return ""
```

注册：

```python
# app/deploy/adapters/__init__.py
def default_adapters() -> dict[str, RuntimeAdapter]:
    return {
        "ollama": OllamaAdapter(),
        "comfyui": ComfyUIAdapter(),
        "python": PythonRuntimeAdapter(),
        "my_runtime": MyRuntimeAdapter(),
    }
```

`DeployContext`（`app/deploy/context.py`）提供的关键能力：

- `ctx.deployment_id`：当前部署任务 id；
- `ctx.model`：目录中的模型条目（`ctx.model["id"]`、`ctx.model["deploy"]` 等）；`ctx.options`：提交部署时的选项（如 `force`）；
- `ctx.paths`：数据 / 工作 / 环境目录；`ctx.settings`：当前设置字典；
- `ctx.runner` / `ctx.pm`：命令执行器与进程管理器；
- `ctx.log(message)` / `ctx.log_stream(chunk)` / `ctx.flush_stream()`：追加任务日志并把流式输出整理为行；
- `ctx.progress(percent, message)`：更新当前阶段进度；
- `ctx.stages_data`：阶段间共享数据字典（可跨阶段读写）；
- `ctx.result`：汇总结果字典（endpoint、port、runtime_model 等，供引擎写回模型记录）；
- `ctx.cancel_event` / `ctx.check_cancel()`：取消信号与检查辅助；长循环需主动检查或把 `cancel_event` 传给 `ctx.runner.run(...)`。

**注意**：在 Windows 上使用 `ctx.runner.run(cmd, on_chunk=...)` 会走流式 + 队列读取路径，取消时自动终止整个进程树（`taskkill /T /F`），无需自行处理静默子进程的阻塞问题。失败时抛 `DeployError("可读原因")`，引擎会把阶段标记为 `failed` 并记录错误。

测试：参考 `tests/test_deploy_engine.py` 中的 `FakeOllamaAdapter` 与 `StubHardwareDetector`，在 `tests/` 中用一个最小适配器构造 `DeploymentEngine` 即可离线验证 7 阶段、失败回滚与取消。

## 3. 新增扫描来源或扫描目录

### 3.1 追加默认扫描根目录

编辑 `app/services/discovery.py` 的 `DEFAULT_MODEL_ROOTS`（`(路径, 标签)` 列表），或让用户在专业模式中开启 `custom_scan_roots` 后通过设置追加 `scan.extra_roots`。`DiscoveryService.roots()` 会把默认根与已启用的额外根合并返回（附带 `exists` 状态）。

### 3.2 新增一类发现器

在 `DiscoveryService` 中新增私有方法 `_scan_<source>(...) -> list[dict]`，产出标准条目（`uid`、`name`、`model_id`、`category`、`source`、`runtime`、`runtime_model`、`status`、`endpoint`、`install_path`、`size_gb`、`metadata` 等），然后在 `scan()` 中调用并合并到结果：

```python
def _scan_my_source(self, stats: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for path in self._candidate_paths():
        # 读取元数据、判断 category、计算稳定 uid
        uid = _uid("mysource", str(path))
        item = {
            "uid": uid,
            "name": path.stem,
            "model_id": f"local-mysource-{uid[-6:]}",
            "category": classify_name(path.name) or "text",
            "source": "mysource",
            "runtime": "mysource",
            "runtime_model": str(path),
            "status": "stopped",
            "endpoint": "",
            "install_path": str(path),
            "size_gb": round(path.stat().st_size / 1024**3, 2),
            "metadata": {"discovered_at": _now()},
        }
        items.append(item)
    return items
```

要点：

- `uid` 必须稳定（建议基于路径 / 名称的 `sha1` 前 10 位，参考 `_uid(kind, key)`）；重复扫描通过 `upsert` 去重。
- 只读访问用户目录，禁止移动 / 删除文件；捕获 `OSError` 并把消息放入 `errors`，不要让单条坏路径中断整次扫描。
- 扫描结束后引擎会清理本次未出现的旧 discovered 记录（stale removal），无需手动删除。
- 如需前端显示新的来源徽标，在 `web/js/ui.js` 的 `sourceBadge` 与 `CATEGORY_META` 中补充映射即可。

## 4. 新增 MCP 工具 / 智能管家能力

`ToolRegistry`（`app/services/tools.py`）是所有工具（MCP + 智能管家）的唯一来源。在 `_register_all()` 中调用 `_add(...)`：

```python
self._add(
    "rename_model",
    "重命名统一模型库中某个模型的显示名称。",
    {"uid": {"type": "string", "description": "模型 uid"}, "name": {"type": "string", "description": "新名称"}},
    self._tool_rename_model,
    required=["uid", "name"],
    write=True,          # 受 mcp_write_access 门控；只读工具保持 False
)

def _tool_rename_model(self, args: dict[str, Any]) -> dict[str, Any]:
    record = self.c.store.get_model(args["uid"])
    if not record:
        raise ToolError(f"模型不存在：{args['uid']}")
    updated = self.c.store.upsert_model({"uid": record["uid"], "name": args["name"]})
    return {"ok": True, "model": _model_brief(updated)}
```

说明：

- 参数 schema 使用简化 JSON Schema（`type` 支持 `string` / `integer` / `number` / `boolean` / `object` / `array`）；`required` 列表必填。
- 执行器会自动校验未知参数、必填参数与处理函数签名中的关键字参数，并把 `KeyError`、`ValueError`、`TypeError`、`DeployError` 等包装为 `ToolError`，MCP 侧返回 `isError: true`。
- 写操作处理函数只会在 `allow_write=True` 时被调用（MCP 读取 `mcp_write_access`，智能管家固定 `allow_write=True` 由 `nl_control` 控制）。
- 新增工具后无需修改 MCP 服务或系统提示：`tools/list`、`GET /api/mcp/info`、智能管家提示词与工具计数（`tools_count`）自动更新。
- 测试：参考 `tests/test_mcp_assistant.py`，验证 `tools/list` 包含新工具、参数校验与 `mcp_write_access=false` 时的拒绝行为。

## 5. 新增技能（Skill）

1. 把完整技能目录放入 `skills/<skill_id>/`（如 `skills/my-skill/`），包含入口 `SKILL.md`、参考文档与脚本。
2. 在 `skills/registry.json` 的 `skills` 数组登记条目，字段参考现有 `ui-ux-pro-max` 条目：`id`、`name`、`version`、`description`、`kind`、`enabled`、`path`、`entrypoints`、`docs`、`capabilities`、`search`、`dataset`、`integrity`（`file_count`、关键文件 sha256 等）、`source`、`applied_to`、`tags`。
3. `SkillRegistryService` 会自动发现新条目并提供概览、详情、文档读取、启停与完整性校验；若技能提供独立检索脚本，需要在 `SkillRegistryService.search()` 中按其入口约定做适配（`ui-ux-pro-max` 使用子进程 + `cwd=脚本所在目录` + 参数白名单校验）。
4. 前端「技能管理」页按 registry 条目动态渲染，无需改前端即可显示新卡片与文档列表。

更多内容见 [`SKILLS.md`](SKILLS.md)。

## 6. 新增工作流模板（ComfyUI 图像 / 视频）

图像工作台当前使用 `app/data/workflows/checkpoint_txt2img.json`（ComfyUI API 格式）。要支持 `diffusion_models/unet` 或视频工作流：

1. 在 ComfyUI 中搭建并导出 **API 格式**工作流 JSON，把可变参数替换为占位符：
   `__CHECKPOINT__`、`__PROMPT__`、`__NEGATIVE__`、`__SEED__`、`__STEPS__`、`__CFG__`、`__WIDTH__`、`__HEIGHT__`（按需新增，如帧数、模型名）。
2. 把模板放到 `app/data/workflows/<name>.json`。
3. 在 `WorkbenchService._run_image()`（或新增 `_run_video()`）中根据模型 / 工作流类型选择模板并调用 `_fill_template()` 替换占位符；把生成文件写入 `data/outputs/workbench/` 并返回 `images` / `videos` 结构。
4. 在 `WorkbenchService.list_models()` 的 `support()` 中更新支持判定与不可用原因，确保「模型库」与「工作台」文案准确。

占位符替换是递归遍历 JSON 字符串与列表，无需改模板结构。

## 7. 新增前端页面 / 扩展视图

前端为零构建 ES Modules，新增页面只需要三步：

```javascript
// 1) 在 web/js/views_ext.js 导出一个视图函数
import { toast } from './ui.js';

export async function mypage(root, ctx) {
  root.innerHTML = `<div class="view-head">…</div><div class="card">…</div>`;
  const data = await api.get('/overview');
  toast('加载完成', 'success');
  // 使用 ctx.navigate('/mypage')、ctx.refreshMeta()、ctx.cleanup(() => clearInterval(timer))
}
```

```javascript
// 2) 在 web/js/app.js 的 ROUTES 中登记
import * as ext from './views_ext.js';
const ROUTES = {
  // …已有路由
  mypage: { title: '我的页面', sub: '说明文字', icon: 'box', render: ext.mypage, group: '平台' },
};
```

3）如需新图标，在 `web/js/ui.js` 的 `ICONS` 中加入 24×24 内联 SVG（遵循设计系统：stroke 风格、无 emoji）；如需新样式，写入 `web/css/app.css`，优先使用 `tokens.css` 中的颜色、间距与字体变量。

约定：

- 视图函数接收 `(root, ctx)`：`root` 是 `#view` 容器；`ctx` 提供 `state`、`hash`、`navigate(hash)`、`refreshMeta()`、`refreshActivity()`、`setMode(mode)`、`invalidatePlan()`、`cleanup(fn)`。
- 路由切换时框架会自动执行已注册的 `cleanup` 回调、关闭抽屉并刷新顶栏；轮询定时器、事件监听必须通过 `ctx.cleanup` 清理。
- 所有动态文本用 `esc()` 转义；交互元素必须是原生 `<button>` 或可键盘访问的控件，带 `cursor: pointer`（见设计系统）。
- API 调用统一走 `web/js/api.js` 的 `api.get/post/put/del`（自动 JSON 解析与错误对象）。

## 8. 测试与提交检查清单

扩展完成后请至少执行：

```powershell
# 后端回归
.\.venv\Scripts\python -m pytest -q

# 前端语法检查（如本机有 node）
node --check web/js/app.js
node --check web/js/views_core.js
node --check web/js/views_ext.js

# 实机启动
.\.venv\Scripts\python run.py --port 8765 --no-browser
# 访问 http://127.0.0.1:8765/ 与 /api/docs 手工冒烟
```

并按 [`BRANCHING.md`](BRANCHING.md) 在 `feature/*` 或 `fix/*` 分支提交，经 `--no-ff` 合并回 `develop` 后删除功能分支。