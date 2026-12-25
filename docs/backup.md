# AgentHub 本机备份与恢复

在安装了 AgentHub 的环境中用命令行运行。以下 PowerShell 示例从源码目录使用项目的虚拟环境。将 `$homeDir` 改为控制台健康信息中数据库所在的 `data` 目录的上级目录。提前准备仅自己可访问的备份目录。

```powershell
$homeDir = 'D:\AgentHub'
$vault = 'D:\PrivateBackups'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$archive = Join-Path $vault "agenthub-$stamp.zip"
$restored = Join-Path $vault "restore-$stamp"
.\.venv\Scripts\python.exe -m agenthub.backup create $homeDir $archive
if ($LASTEXITCODE -ne 0) { throw '备份失败' }
Get-FileHash -LiteralPath $archive -Algorithm SHA256
.\.venv\Scripts\python.exe -m agenthub.backup restore $archive $restored
if ($LASTEXITCODE -ne 0) { throw '恢复失败' }
```

**备份含本机配置、运行日志和项目记录，可能含凭据或私有源码片段。ZIP 未加密。** 请存放在有访问控制的加密磁盘上，另存整包 SHA256 到独立可信位置。恢复前比较整包哈希并确认来源。包内清单能检测内容损坏，无法证明来源，也无法防止有人同时改写清单与文件。

## 备份范围

- 包含 `data/hub.db`、`data` 下的工程作业与报告等文件、`config` 和 `logs`。数据库用 SQLite 在线快照，包含已提交的 WAL 数据。排除临时的 WAL、SHM、回滚日志、实例锁和 PID 文件。
- 仓库、外部工程目录、`work` 工作树、外部模型和执行器、环境变量及环境中单独安装的依赖需要另行保存。恢复不重写配置中的绝对路径。空目录、ACL 和时间戳不归档。
- 数据库与目录中的普通文件分别读取。为使日志和求解产物与数据库对应，请等作业结束、暂停调度并停止其他写入后再操作。尽量在本机受信任的文件系统执行，避免其他进程同时改名或替换文件。
- 归档文件和恢复目录必须尚不存在，父目录必须存在。归档文件放在三个备份目录以外。路径中禁止链接、重解析点、设备名、备用数据流和跨目录跳转。每包最多 10 万个文件，解压总计最多 32 GiB，清单最多 32 MiB。请为归档、快照和恢复副本预留空间。

## 恢复验收

1. 在新目录演练恢复。命令先核对清单、逐文件的字节数和 SHA256，再对数据库执行 `PRAGMA integrity_check`。全部通过才将暂存目录改名为指定的新目录。命令不会启动服务。
2. 比较两次命令输出中的 `files`、`created_at` 和 `version`，抽查 `data/engineering` 的输入、日志和结果，确认外部项目与执行器的路径有效。可只读查询一份副本以检查关键记录数量。

   ```powershell
   .\.venv\Scripts\python.exe -c "import sqlite3,sys,pathlib; db=sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri()+'?mode=ro', uri=True); print(db.execute('SELECT count(*) FROM calls').fetchone())" (Join-Path $restored 'data\hub.db')
   ```

3. 确需切换时，先停止旧服务，核对副本内的项目权限、自动化规则和托管时段，再让启动器使用新目录作为 `AGENTHUB_HOME`。检查健康信息中的数据库路径、项目与报告。保留原目录以便回退，避免两个实例对同一批外部项目重复调度。
