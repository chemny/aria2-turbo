# aria2-turbo

Windows 大文件下载工具。用 PowerShell 提交链接，在浏览器里看下载进度、分段速度、剩余时间和历史记录。

普通任务交给本机 aria2c。支持 HTTPS 字节范围、有强 ETag 和可信 SHA-256 的文件可以动态拆分。某段先下完时，空出的槽位可接手其他段尚未下载的部分。下载完成后按原始顺序合并，校验通过才发布文件。

## 快速开始

准备 Windows、Python 3.13 或更高版本、原生 aria2c.exe 和 PowerShell。将 `python` 和 `aria2c` 加入 PATH。Python 部分只使用标准库。选择当前用户可写、其他用户无法访问的本地目录。

在项目根目录启动，保留这个窗口。

```powershell
python start.py
```

打开 [本地下载面板](http://127.0.0.1:9395/)。在项目根目录另开一个 PowerShell 窗口，把示例地址替换成实际下载地址。

```powershell
$url = 'https://example.org/model.bin'
.\scripts\Submit-Aria2Download.ps1 -Uri $url
```

默认保存到用户的 Downloads 目录。若发布方提供了 SHA-256，可指定校验值、目录和文件名。

```powershell
$sha = Read-Host 'SHA-256'
.\scripts\Submit-Aria2Download.ps1 -Uri $url -Sha256 $sha -Directory "$HOME\Downloads" -Out 'model.bin'
```

- `range-` 开头的返回值是分段票据，普通任务返回 aria2 GID。提交成功表示已入队。
- 支持批量 `-Uri @($url1, $url2)`。`-Out` 和 `-Sha256` 仅用于单个 URL。
- 未传摘要时，仅对满足元数据校验条件的 Hugging Face 链接尝试自动获取。空间不足、探测失败或不符合条件时回到普通下载。分段模式至少需要文件大小的 3 倍加 512 MiB 可用空间。
- 分段适配器最多同时运行 16 段，每段最多 8 个请求。并发受站点限制和普通任务占用影响。请遵守源站的并发与流量限制。
- 在启动窗口按 Ctrl+C 停止。配置、恢复和测试见 [运行指南](docs/restore.md)。

## 更多资料

[调度与重试](docs/scheduling.md) · [历史性能对比](docs/benchmark.md) · [变更记录](CHANGELOG.md)

[MIT](LICENSE) 许可适用于本项目代码。aria2c 由用户单独安装，遵循其自身许可证。
