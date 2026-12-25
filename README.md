# Codex Token Monitor

**A lightweight, local-first Windows usage monitor for Codex Desktop.**  
Codex Token 用量分析：独立 Windows 工具，无需安装 Codex 插件。

[中文说明](#中文说明) · [License](LICENSE)

> Unofficial community tool. Not affiliated with or endorsed by OpenAI.

## Screenshots / 界面展示

**All screenshots use generated demonstration data; no actual user conversations or project information.**

以下均为虚构演示数据，不包含真实用户会话、公司项目或本地信息。

### Usage dashboard / 用量概览

![Usage dashboard - synthetic demonstration data](dashboard.png)

### Model & subagent breakdown / 模型与子代理分布

![Model and subagent breakdown - synthetic demonstration data](distribution.png)

### Floating window / 悬浮窗口

![Floating window - synthetic demonstration data](floating.png)

## Features

- Live token usage for the selected turn and conversation, including cached input, uncached input, cache writes, output and reasoning tokens.
- Model, configured reasoning effort, service tier, and request/token distributions.
- Optionally include locally attributable subagent requests, deduplicated by response ID.
- Estimated model/tool duration, time to first token and output throughput.
- Dark dashboard, draggable floating window, native Windows notification-area icon, click-to-restore and right-click menu.
- Read-only, incremental log monitoring; no API key, network requests, telemetry or startup registration.

## Download / 下载

**[Download Windows x64 portable ZIP (v0.1.0)](https://github.com/445461407/codex-token-monitor/releases/download/v0.1.0/CodexTokenMonitor-windows.zip)** · [Releases / SHA-256](https://github.com/445461407/codex-token-monitor/releases/latest)

Extract the ZIP, keep the included LICENSE and run CodexTokenMonitor.exe. No Python installation is needed for the portable package. The executable is unsigned; verify the published checksum before running.

Windows 64 位便携版：下载 ZIP 后解压，保留许可证并双击 EXE，无需安装 Python。该版本未进行代码签名，请核对发行页的 SHA-256 校验值。

## Quick start

Requirements: Windows 10/11, Python 3.10+ with Tkinter, and local Codex session logs. Tested on Windows 11 with Python 3.13.

1. Download or clone this repository.
2. Double-click `start.cmd`, or run:

   ```powershell
   python monitor.py
   ```

3. Start a Codex task. The dashboard refreshes as usage records are written. Select a conversation and turn to inspect its details.

The default data location is `%USERPROFILE%\.codex`; set `CODEX_HOME` or run `python monitor.py --home <path>` to use another authorized local Codex data directory.

Click the notification-area icon to restore the window; right-click it to open, switch to the floating view, or exit. Starting the tool again restores the existing instance. Windows may place the icon under the hidden-icons arrow.

For self-tests: `python monitor.py --self-test`. This uses synthetic data and does not need existing Codex logs.

A build script is included for creating a standalone Windows application using PyInstaller in an isolated virtual environment. Run `powershell -ExecutionPolicy Bypass -File .\build.ps1` from the repository directory, then locate the output in `dist`.

## Metric definitions and limitations

- Input tokens already include cached input. Total tokens = input + output. Reasoning tokens are a subset of output, not an additional charge.
- Cache hit rate = cached input / total input. Where cache-write fields cannot be safely partitioned, the remaining uncached input is marked unknown.
- Modern usage records are deduplicated by response ID. Older logs use cumulative differences and are identified as such.
- Model/effort/speed are taken from available response and configuration records; missing fields are marked unknown or identified as configuration-only. This tool cannot prove hidden server-side model routing.
- Subagent inclusion only covers locally attributable records. Combined conversation totals are presented as verified local sums; unverified inherited history is labeled rather than silently added. Parallel agent durations are cumulative, not wall-clock time.
- The displayed throughput and model/tool durations are estimates from completed log events. Usage is refreshed after Codex writes log entries, not token by token. These values are **not subscription-quota or billing statistics**.
- Recent sessions are monitored incrementally, with additional discovered subagent logs read for attribution. The log format is an implementation detail and may change in future Codex versions.

## Privacy

The tool reads local Codex log metadata and the local thread-title database in read-only mode. Short user-message previews are displayed only in the local UI; common API-key patterns are masked, but this is not a comprehensive secret-redaction system. Be careful when taking or sharing screenshots. It does not upload conversation content, store API keys, modify Codex sessions, or make API calls. Never include actual session logs, credentials, or company data in bug reports.

## 中文说明

这是独立的 Windows 本地 Codex 用量监控工具，不是 OpenAI 官方插件。

- 本轮和会话累计 Token、缓存读写、缓存命中率、推理 Token。
- 模型、推理档位（日志配置）、速度模式及请求数、Token 占比。
- 全局开关控制是否包含本地可关联子代理，避免响应重复计数。
- 估算模型耗时、工具调用耗时、首 Token 延迟和输出速率。
- 无系统标题栏的可拖动主窗口、悬浮窗口、系统托盘，点击恢复、右键退出。
- 不联网、不上传会话、不使用 API Key、不设置开机自启。

使用方式：安装带 Tkinter 的 Python 3.10+，下载源码后双击 `start.cmd` 或执行 `python monitor.py`。启动时需要读取近期日志，后续每约 2 秒增量刷新。Token 数据须等待 Codex 写入对应日志。

**统计的是日志所记载的 Token 用量，不是订阅额度或实际费用。** 推理档位与速度为日志配置，不能证明服务端未公开的内部路由；子代理也只统计可归属记录。

本地消息预览仅显示在本机，分享截图前请自行检查敏感信息。请勿在 Issue 中附上真实会话日志。

## Attribution

Original project: [445461407/codex-token-monitor](https://github.com/445461407/codex-token-monitor).

MIT-licensed. Copies or substantial portions must retain the copyright and license notice, including the original repository reference in the notice. If you publish a derivative, please also link to the upstream project in its README.

原作者：GitHub [@445461407](https://github.com/445461407)。再分发时请遵循 MIT 许可证，保留版权声明与许可证；欢迎在衍生项目 README 注明本仓库出处。

See [LICENSE](LICENSE).



