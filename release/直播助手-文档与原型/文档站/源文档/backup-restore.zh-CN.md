# 试点备份与恢复

一次备份包含同一停写窗口内的 PostgreSQL 归档和私有媒体目录中的任务 WAV。数据库保存账号、授权、已发布内容、业务场次、设备回执和独立观众记录。音频留存工具已清理的 WAV 以备份时实际在盘的文件为准。备份材料包含历史评论及凭据摘要，存放在受限的加密位置，实例密钥使用独立的密钥存储。

## 1. 制作备份

在维护窗口确认设备已停止送音。停止本实例的 API、worker、独立告警投递和留存任务，暂停预热、授权录入和迁移。保持数据库运行。这样 PostgreSQL 的一致快照和文件复制处于同一个停写窗口。记录备份时间、代码提交及迁移版本。 [PostgreSQL 归档](https://www.postgresql.org/docs/17/app-pgdump.html)

在项目根目录执行。将变量换成实例的实际值。媒体目录与 `ZBZS_MEDIA_DIR` 一致，配置写相对路径时以 `backend` 目录换算。数据库密码使用受限的 PostgreSQL 密码文件，由 `PGPASSFILE` 指定。调用以源库名称、端口和角色确认备份对象。 [PostgreSQL 密码文件](https://www.postgresql.org/docs/17/libpq-pgpass.html)

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$backup = 'D:\private-backups\zbzs-20261130-0100'
$sourceMedia = 'D:\zbzs-media'
$sourceHost = '127.0.0.1'
$sourcePort = 5432
$sourceDb = 'zbzs_pilot'
$sourceUser = 'zbzs_app'
$env:PGPASSFILE = 'D:\private-config\zbzs-pgpass.conf'

if (Test-Path -LiteralPath $backup) { throw '请指定新的备份目录。' }
New-Item -Path $backup -ItemType Directory -ErrorAction Stop | Out-Null
$dump = Join-Path $backup 'database.dump'
$backupMedia = Join-Path $backup 'media'
& pg_dump.exe --host $sourceHost --port $sourcePort --username $sourceUser --dbname $sourceDb --format custom --file $dump
if ($LASTEXITCODE -ne 0) { throw '数据库归档失败。' }
& pg_restore.exe --list $dump | Out-Null
if ($LASTEXITCODE -ne 0) { throw '数据库归档目录不可读。' }
& robocopy.exe $sourceMedia $backupMedia '*.wav' /COPY:DAT /DCOPY:DAT /XJ /SL /R:1 /W:1
if ($LASTEXITCODE -ge 8) { throw '私有媒体复制失败。' }
& .\deploy\backup-manifest.ps1 -BackupDirectory $backup -Record
& .\deploy\backup-manifest.ps1 -BackupDirectory $backup
```

`manifest.json` 记录归档和每个 WAV 的文件名、大小与 SHA-256。`verified` 表示文件与清单一致。保留原文件修改时间，便于继续按留存期限处理。核对完成后可以恢复原实例的正常运行。 [Robocopy 参数](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/robocopy)

## 2. 恢复到独立目标

先校验整个备份。由数据库管理员准备已存在的恢复用应用角色，用它拥有一个全新的数据库。用同一角色恢复内容。备份归档属于原实例的应用数据，只恢复可信来源的归档。使用与源库兼容的 PostgreSQL 客户端，将目标库和媒体目录与原实例隔离。 [创建数据库](https://www.postgresql.org/docs/17/app-createdb.html) · [单事务恢复](https://www.postgresql.org/docs/17/app-pgrestore.html)

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$backup = 'D:\private-backups\zbzs-20261130-0100'
$dump = Join-Path $backup 'database.dump'
$backupMedia = Join-Path $backup 'media'
$env:PGPASSFILE = 'D:\private-config\zbzs-pgpass.conf'
$targetHost = '127.0.0.1'
$targetPort = 5432
$targetDb = 'zbzs_restore_20261130'
$targetAdmin = 'postgres'
$targetUser = 'zbzs_restore_app'
$targetMedia = 'D:\zbzs-media-restore-20261130'

& .\deploy\backup-manifest.ps1 -BackupDirectory $backup
if (Test-Path -LiteralPath $targetMedia) { throw '请指定新的恢复媒体目录。' }
New-Item -Path $targetMedia -ItemType Directory -ErrorAction Stop | Out-Null
& createdb.exe --host $targetHost --port $targetPort --username $targetAdmin --template template0 --owner $targetUser $targetDb
if ($LASTEXITCODE -ne 0) { throw '恢复目标建库失败。' }
& pg_restore.exe --host $targetHost --port $targetPort --username $targetUser --dbname $targetDb --single-transaction --no-owner --no-acl --no-tablespaces $dump
if ($LASTEXITCODE -ne 0) { throw '数据库恢复失败。' }
& robocopy.exe $backupMedia $targetMedia '*.wav' /COPY:DAT /DCOPY:DAT /XJ /SL /R:1 /W:1
if ($LASTEXITCODE -ge 8) { throw '恢复媒体复制失败。' }
& .\deploy\backup-manifest.ps1 -BackupDirectory $backup -RestoredMediaDirectory $targetMedia
```

## 3. 清理恢复后的旧运行状态

从密钥存储准备独立的恢复实例配置，例如 `backend/.env.restore`。填入恢复库连接、新媒体路径和新签名密钥。在恢复库启动任何 API、worker 和告警进程前，进入 `backend` 执行迁移及预处理。预处理还会核对数据库当前名称和迁移版本。先检查各项计数，再明确提交。

```powershell
cd backend
$python = '.\.venv\Scripts\python.exe'
& $python -m app.launch --env-file .env.restore migrate
if ($LASTEXITCODE -ne 0) { throw '恢复库迁移失败。' }
& $python -m app.launch --env-file .env.restore run prepare_restore --expect-database $targetDb
if ($LASTEXITCODE -ne 0) { throw '恢复预览失败。' }
& $python -m app.launch --env-file .env.restore run prepare_restore --expect-database $targetDb --apply
if ($LASTEXITCODE -ne 0) { throw '恢复准备失败。' }
```

预览状态为 `preview`，提交成功为 `applied`。预处理在一笔事务内撤销旧登录，使旧续期凭据和设备令牌失效，将未完结的场次标记为「从备份恢复，本场已中断」，释放旧租约并停止旧任务。旧设备在线信号、worker 心跳和进行中的告警投递状态一并收束。账号、安装实例、发布内容、已结束历史及回执仍可查询。保持停写时，重复执行的计数应全部为零。

## 4. 验证后切换

先在回环或隔离网络启动 API，暂缓评论订阅和外部告警。演练可另建 `.env.restore-check`，使用 `ZBZS_DEV_MODE=1`、`ZBZS_FIXTURE_SOURCE=1`、`ZBZS_DEMO_GRANTS=0`，在此文件将下游地址和凭据、语音与模型密钥以及告警地址留空，以覆盖进程里的同名设置。用该文件运行 `app.launch serve --host 127.0.0.1 --port 8010`。

核对 `/readyz`、旧会话失效、管理员和商户重新登录、同一 Android 安装再次登记、原场次与独立观众记录，以及恢复目录的 WAV 校验。Android 重新登录后可在商户网页核对旧场次。完成房间与设备检查后，从 Android 手动开启新场次。

切换到正式入口前，对照备份后的密码变更、账号停用、房间撤权和设备停用记录，在恢复库核对并补齐这些变化。确认新实例的评论源、音色和通知接收方，再按[现场联调与验收](field-acceptance.zh-CN.md)验证实际收评和送音。

每日调用用量随数据库恢复到备份时点。切换前在管理员页面核对备份之后的上限变更。若同一北京时间自然日内的备份后调用无法核对，可暂设相关供应商上限为 0，继续使用有效缓存，并在次日零点后恢复运营上限。
