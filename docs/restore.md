# 运行、恢复与验证

## 环境与目录

在 Windows 上使用同一个用户和同一份可写项目目录启动、提交和恢复任务。`python --version` 应为 3.13 或更高版本。若 aria2c.exe 不在 PATH，在启动窗口指定它的完整路径。

```powershell
$env:ARIA2C = 'C:\Tools\aria2\aria2c.exe'
python start.py
```

[start.py](../start.py) 检查端口，使用 [配置模板](../config/aria2.example.conf) 和随机 RPC 密钥生成本地配置。随后启动独立的普通 aria2c、[队列进程](../engine/queue_worker.py) 和 [监控服务](../monitor/monitor.py)。无需注册计划任务或安装 Python 扩展。已占用 6800 或 9395 时启动器会退出，不会接管已有服务。

| 位置 | 用途 |
| --- | --- |
| `127.0.0.1:6800/jsonrpc` | 受密钥保护的普通下载 RPC |
| `127.0.0.1:9395/`、`/api/status` | 本机下载面板和状态快照 |
| `runtime/` | 启动锁、含密钥的配置、普通任务会话 |
| `engine/queue/`、`engine/status.json` | 分段票据、确认归档、实时进度 |
| `engine/worker.log`、`engine/*.metrics` | 队列错误和单次分段统计 |
| `monitor/` 下的 SQLite 和 JSON | 下载历史、重试及进度状态 |
| 下载目录内的 `.<文件名>.segments` | 分段数据、校验值、区间布局和断点 |

面板会展示本地路径，仅供可信本机用户使用。不要对外转发端口。队列、归档、会话可能包含签名链接，分享故障信息前应脱敏。不要上传运行目录或在仓库内保存下载文件。

## 配置与恢复

- 普通任务默认 `-j16 -x8 -s8`。在 [模板](../config/aria2.example.conf) 调整普通下载选项后重启。保留回环地址、端口和认证逻辑。分段子进程使用独立参数，详见 [调度规则](scheduling.md)。
- 多个文件归为一个项目时，将 [项目模板](../config/project.example.json) 填入唯一 ID 和显示名称，以 UTF-8 无 BOM 保存到下载项目目录下的 `.aria2-download-project.json`。分段文件自动按一个目标记录。
- 普通任务由监控轮询记录。若需额外的单文件完成钩子，可在项目根目录使用 `csc.exe /target:exe /out:scripts\RecordCompletion.exe scripts\RecordCompletion.cs` 编译，并在模板中添加 `on-download-complete=` 后接生成程序的完整路径。启动器会向钩子传递 Python 路径。
- 尽量等合并和校验结束再按 Ctrl+C。重启使用原目录运行 `python start.py`。普通任务从会话文件恢复，分段任务读取原票据和断点。突然中断可能丢失最近进度，已完成段会重新校验。
- 长时间等待先检查 RPC 和 worker.log。若显示待处理，检查目标冲突、源版本、剩余空间和断点完整性。同路径提交可能复用已有票据。不要手工拼接有填充的段。已完成分段的临时目录送入 Windows 回收站后仍占用空间。

## 验证

在仓库根目录执行。第一条运行离线测试，第二条在 Windows 用真实 aria2c 与约 32 MiB 的合成数据进行回环下载。两者都不会访问实际下载源。

```powershell
python -B -m unittest discover -s tests -v
python -B -X utf8 tests\windows\native_smoke.py
```

原生测试成功会输出 SHA-256 OK。它绕过提交脚本和普通 RPC。完整验收需另用已获授权的 HTTPS 链接提交普通和分段任务，核对面板和 `Get-FileHash -Algorithm SHA256` 输出。`config/source-sha256.txt` 记录首个公开版本的核心源码摘要。
