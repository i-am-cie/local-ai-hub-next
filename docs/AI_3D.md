# AI 3D 建模（Blender bpy）

专业模式提供「AI 3D 建模」页面：用自然语言描述模型，由文本模型生成 Blender Python（bpy）建模脚本，在本机 Blender 中真实执行，输出预览图与 `.blend` / `.glb` / `.obj`，并可基于已有项目继续用自然语言修改。

## 依赖与配置

- **Blender**：需要本机安装 Blender（4.x / 5.x 桌面版）。页面「重新探测」会依次检查：
  - 环境变量 `LAH_BLENDER_PATH` / `BLENDER_PATH`
  - 已保存的配置路径
  - `PATH` 中的 `blender`
  - `Program Files\Blender Foundation\**\blender.exe`
  - 固定盘符下的 `AItools\Blender\blender.exe`
  - `LAH_TOOLS_ROOT\Blender\blender.exe`

  探测失败时可手动填写 `blender.exe` 路径并保存；路径必须是真实可执行的 Blender，且文件名须为 `blender.exe` 或 `blender`。
- **文本模型**：可以是本地 WorkbenchService 判定可用的文本模型（`local:<uid>`），或在「端点」中启用的 OpenAI 兼容 / Ollama 文本端点（`endpoint:<id>`，端点需配置模型名）。密钥只在服务内部读取，不会出现在状态、日志或界面中。
- **执行超时**：默认 120 秒，可在 10–600 秒之间配置。
- 缺少 Blender 或文本模型时页面会明确提示并禁用执行，不会用静态模板或 mock 冒充模型规划结果。

## 使用流程

1. 进入专业模式 →「AI 3D 建模」，确认 Blender 已探测成功并选择文本模型，点击「保存配置」。
2. 在「建模需求」中描述想要的对象、风格、材质或修改要求，点击「生成脚本预览」。
3. 服务会真实调用所选文本模型生成脚本，做静态安全校验后在只读框展示脚本与摘要。此时**尚未执行**。
4. 检查脚本后点击「确认并执行」。执行期间可点击「取消」；超时或取消都会终止 Blender 进程树。
5. 执行成功后会显示渲染预览图、执行结果与导出文件（`model.blend`、`model.glb`、`model.obj`；若当前 Blender 缺少内置 OBJ 导出算子，会按场景网格生成 OBJ 文本文件）。可点击「打开目录」查看产物。
6. 选中已有项目，在需求框继续输入修改要求，再次「生成脚本预览」→「确认并执行」，即可在前一版模型基础上迭代。
7. 每次执行前会自动备份已有脚本与产物（最多保留 5 份）；执行失败、超时或取消时自动恢复上一版备份，并在日志区显示错误摘要。

## 安全设计

- **真实执行，不干扰当前桌面**：使用独立 headless 进程 `blender --background --factory-startup --python <受信任 runner> -- <项目目录>`，从空白场景开始，不依赖、不修改你正在运行的 Blender GUI 或 blender-mcp 会话。
- **脚本白名单**：生成脚本经 Python AST 静态检查，只允许导入 `bpy`、`mathutils`、`math`；禁止 `os`、`sys`、`subprocess`、`socket`、`requests`、`urllib`、`shutil`、`pathlib`、`ctypes`、`importlib`、`open`、`eval`、`exec`、`compile`、`getattr`、`setattr` 等；禁止删除/卸载/外部资产/文件读写/导入导出类操作；`bpy.ops` 仅允许建模相关的有限算子白名单（基础网格、对象修饰与变换、材质基础操作等）；包含 `http(s)://`、`file://`、路径穿越或盘符绝对路径的脚本会被拒绝。
- **项目隔离**：项目 ID 经正则校验并解析在 `<outputs>/ai_3d/` 目录内，导出路径固定为项目目录下的 `model.blend`、`model.glb`、`model.obj`、`preview.png`，不会写入用户任意目录。
- **审批与二次确认**：`plan` 只生成待审批脚本，`execute` 必须携带最新 `plan_id` 且 `approved=true`，否则拒绝执行。
- **取消/超时/恢复**：超时或取消会终止 Blender 进程树并恢复备份；失败不破坏上一版可用结果。
- **与既有 MCP/Blender 能力的关系**：项目原有「外部 MCP / blender-mcp」入口仍保留在专业模式，用于连接用户自行配置的 Blender MCP 桥；AI 3D 建模不重复建设 MCP 服务，也不修改 MCP 配置，而是复用本机 Blender 可执行文件完成可审批的离线 bpy 执行。TRELLIS 等 3D 生成模型属于模型目录/ComfyUI 能力，与本页的自然语言 bpy 建模是不同路径。

## 实测范围（如实说明）

- 自动化测试覆盖：Blender 探测、缺少模型/Blender 提示、模型规划调用（测试注入假 LLM，生产代码走真实 HTTP/OpenAI/Ollama 客户端）、23 组恶意脚本拒绝、未审批/错误 `plan_id` 拒绝、路径越权拒绝、失败/取消/超时备份恢复、API 400/409 映射。
- 当前构建环境实测探测到本机 `D:\AItools\Blender\blender.exe`（Blender 5.3.0），并用真实 headless Blender 跑通最小 cube：生成 `model.blend`、`preview.png`、`model.glb`，`model.obj` 在 Blender 5.3 缺少原算子时由回退写入器生成。
- 构建时本机没有已部署/在线的文本模型或已启用端点，因此**未实测真实文本模型生成复杂建模脚本的质量**；生产代码不包含静态模板，真正使用时会调用所选模型。请在配置好本地文本模型或端点后按上述流程验证实际生成效果。