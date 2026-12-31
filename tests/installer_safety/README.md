# 安装器卸载安全隔离回归（TEST-ONLY）

本目录把安装器卸载数据保护的隔离回归入口放进仓库，供以后改动 `installer/LocalAIHub.safety.iss` 或 `installer/LocalAIHub.iss` 时重复运行；每次运行都会新建独立临时目录，不触碰宿主真实安装、注册表或用户数据。

## 运行

前置：Windows、PowerShell 7（`pwsh`）、已安装的 Inno Setup 6（`ISCC.exe`）、项目根目录可用的 `.venv\Scripts\python.exe`（仅用于启动持有真实单实例字节锁的隔离 helper）。

```powershell
pwsh -File tests/installer_safety/run_isolated_installer_tests.ps1
```

入口不接受任何参数；传入路径等参数会直接报错。每次调用在系统临时目录创建新的 `lah-installer-safety-<GUID>` 目录（若已存在就拒绝复用），写入 `.lah-isolated-run` 标记，并把 `TEMP`/`TMP` 指向该目录。运行目录与其中的 `stub-results.txt`、`stub-summary.json` 会保留作为证据，不会自动删除；确认不再需要后可手动清理这些临时目录。

## 隔离边界

- 桩 `LocalAIHubInstallerSafetyStub.iss` 明确为 TEST-ONLY，`CreateAppDir=no`、`Uninstallable=no`、`CreateUninstallRegKey=no`，不含 `[Files]`/`[Registry]`/`[Icons]`/`[Dirs]`/`[Run]`/`[UninstallDelete]` 安装节；通过 `#include "..\..\installer\LocalAIHub.safety.iss"` 复用仓库同一段卸载安全逻辑。
- `InitializeSetup` 只在自己的新临时运行目录内创建夹具并写结果，随后返回 `False` 中止安装流程；以 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` 运行桩时退出码 `1` 是 Inno“安装被取消”的约定，不是安装或测试失败。结果以 `stub-results.txt` 与 `stub-summary.json` 为准。
- 真实 NTFS junction 夹具的链接与目标都只在本轮新运行目录内，并由 runner 验证链接指向仍在同一运行目录；不触碰外部路径。
- 持有单实例锁的 helper `lock_holder_helper.py` 只接受带 `.lah-isolated-run` 标记的当轮目录内的夹具，不读取用户配置、不写注册表、不启用字节码缓存；通过 stop 文件或超时后调用 `release()` 干净退出，不使用强制结束进程。
- 不注册、不安装、不写真实注册表、不读取密钥、不改动既有安装包/安装目录/版本/签名，也不运行正式安装器或卸载器。

## 覆盖范围与限制

桩内行为检查覆盖：GUID 归属令牌形状/同秒唯一性、路径规范化与逐级父目录检查（含“父级为 junction，下一层普通目录带相同归属标记和样本文件”的保留场景）、根目录 junction 与 `lifecycle` junction 保留链接目标、混用目录只删实际生成位置白名单且保留根 `settings.json`/位置不符文件/GGUF/作品/未知文件、归属翻转、同盘同名多目录只影响目标、既有时间戳令牌升级保留、真实字节锁持有/陈旧元数据/锁被占用、访问被拒 PID 与已退出 PID 区分、锁/元数据缺失或损坏为不确定、卸载确认后实例重新启动则跳过清理、干净退出后可清理以及非递归移除空目录。作用域隔离另由 `tests/test_installer_v0130.py` 的静态合约与清理前重核断言覆盖。

本桩**不是**真实安装/卸载/升级验证：它不执行主安装器的 `InitializeUninstall`、`CurUninstallStepChanged`、注册表读写或快捷方式/开机启动操作，也没有验证 `unins000.exe` 交互/静默流程。实际 `.iss` 的编译检查与证据记录见 `build/acceptance-0305/installer-safe/FINAL.md`；宿主上的正式安装、卸载与升级仍须在独立虚拟机或人工验收中完成。另需注意：当前 32 位 Inno 脚本 API 在经父级 junction 访问叶路径时可能直接返回路径不存在（夹具的实际磁盘形状由 runner 用 .NET 验证），这增加了拒绝路径的保护，但测试不依赖该未文档化行为来判断安全性。
