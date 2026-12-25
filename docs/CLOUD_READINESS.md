# 云端扩展边界（Cloud Readiness）

> 适用版本：v0.15.0 起。Local AI Hub 仍然是**纯本地应用**：不引入登录、云账号或远端依赖。本文记录当前代码里为「以后要接云端同步 / 多端」预留的边界与扩展点，避免过度设计，同时保证将来不需要推翻重写。

## 1. 稳定标识（Stable IDs）

所有可被同步 / 备份 / 引用的实体都有不依赖本地路径的稳定 ID，前缀区分类型：

| 类型 | ID 形式 | 生成 / 来源 |
| --- | --- | --- |
| 生成图片 | `image:<genId>` | `WorksService` 基于 store 里的 generation 记录 ID 组装 |
| 生成文件 | `file:<sha12>` | 生成文件内容 SHA-256 前 12 位（同内容去重、跨机器一致） |
| 聊天会话 | `chat:<sid>` | SQLite `chat_sessions.id` |
| 漫剧项目 | `drama:<pid>` | 漫剧项目目录 meta 里的 project id |
| 模型记录 | store 的 `model_uid` | 模型库登记 ID（不是安装路径） |

`WorksService.export_index()` 导出的索引只包含上述 ID、标题、时间、大小、文件数、详情与相对文件名，不含绝对路径；后续云同步只需把 `files` 映射为对象存储 key，再把绝对路径还原为本地 `outputs/` 目录内的相对路径。

## 2. 时间与格式约定

- 所有落库 / 导出时间戳使用 **ISO-8601 UTC**（如 `2026-12-22T08:30:00Z`），由 `lifecycle/services/*.py` 的 `_now_iso()` 统一生成；不使用本地时区或模糊格式。
- 备份 bundle（`BackupService.export_bundle`）自带 `kind` 与 `schema_version`，新增段落只增不改；`works_index`、`drama_projects` 是 v0.15.0 新增的同步友好段（仅元数据，不含大二进制）。
- 设置文件 `settings.json` 的键路径即 API：`settings_service.DEFAULT_SETTINGS` 是默认值与校验的单一来源，旁路读取统一通过 `SettingsService.get()`。

## 3. 分层与解耦

```
UI (desktop/pages/*.py)  ──调用──▶  业务服务 (lifecycle/services/*.py, drama/service.py)
                                          │
                                          ├─▶ 数据访问 (lifecycle/store.py, drama/store.py, config.AppPaths)
                                          └─▶ 外部接口 (lifecycle/api/routes_*.py)
```

- **UI 不直接读写文件或 SQLite**：页面通过服务方法（`WorksService.list_works / delete_works / export_index`、`StorageService.usage / clean`、`DiagnosticsService.export_bundle_zip / migrate_data_dir`、`BackupService.export_bundle / export_to_file` 等）完成操作，服务是将来替换为远端实现的唯一接缝。
- **路径不硬编码**：数据位置统一来自 `AppPaths` / `container.paths`（`data_dir / outputs_dir / work_dir / logs_dir / ...`）；导出索引、备份与诊断包都使用相对路径或显式 `export` 目录，不写死 `C:\...` 或 `%LOCALAPPDATA%`。
- **REST 层可复用**：新增的 `/api/works`、`/api/storage/*`、`/api/diagnostics/bundle`、`/api/drama/projects/{id}/delete-preview` 等路由只返回纯 JSON / 文件流，桌面端与未来的 Web / 移动端可共用；云端同步可先作为新的 `SyncService` 实现同一批服务接口，而不改 UI。
- **删除语义统一**：作品删除先产出预览（将清理的文件、释放空间、影响范围），通过 `delete_*` 执行；将来云端删除只需复用同一 confirm_token / 预览结构，在前端多展示一项「远端副本」。

## 4. 备份 / 导出作为同步种子

- `BackupService.export_bundle(redact=True, include_drama=True, include_works=True)` 与 `WorksService.export_index()` 已覆盖「设置 + 模型登记 + 漫剧元数据 + 作品索引」。
- 备份导入采用保守策略（已有项目跳过不覆盖），适合作为增量同步的合并基线。
- 生成产物的大文件通过 `file:<sha12>` 内容寻址，便于对象存储去重；迁移数据目录（`DiagnosticsService.migrate_data_dir`）验证了「复制 + 校验 + 切换指向 + 保留旧目录」的迁移范式。

## 5. 当前不做 / 未来切入点

- 当前**不做**：账号体系、云端数据库、跨设备冲突合并 UI、远端推理。
- 未来接入云端时建议新增 `CloudSyncService`（实现上传 / 下载 / 冲突检测），配置放在 `settings.cloud`（默认空即禁用），敏感字段（令牌）沿用 `security.api_token` 的「设置 + 环境变量覆盖」模式；网络访问一律走 `settings.network.proxy` 镜像出的环境变量，下载仍须 SHA-256 / Ed25519 校验。
- 评测要点：同步后 `WorksService.list_works()` 的 ID 保持不变；`export_index()` 在无网络的本地模式仍可用；任何云端功能不可用时应用必须回退为纯本地且不阻塞启动。
