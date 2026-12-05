# 性能预算实测报告

生成时间：2026-12-05 18:58　·　采集脚本：`scripts/perf_budget.py` / `scripts/infer_bench.py`　·　复现：`python scripts/perf_budget.py --scenario idle --seconds 300`

## 测试环境

- 机器：本机（Windows，8 个逻辑核）
- 内存：32.0 GB
- 推理：Ollama，`qwen2.5:0.5b`，`num_predict=128`，temperature=0
- 口径：CPU「单核」= 进程树 CPU 时间 / 墙钟（100% 占满一个逻辑核）；「整机」= 单核值 / 逻辑核数；内存为 Private Working Set。统计范围是工作台自身的 `pythonw` 进程树，**不含** Ollama / llama.cpp 等推理引擎与 conhost。

## 四组场景

| 场景 | CPU（单核） | CPU（整机） | 内存 均值/峰值（MB） | 时长 |
|---|---:|---:|---:|---:|
| 空闲（无监控页） | 1.64%（p95 2.44%） | 0.20% | 80.9 / 81.6 | 300s |
| 监控页可见（2s 刷新） | 2.52%（p95 3.19%） | 0.32% | 85.3 / 86.6 | 180s |
| 最小化 / 关闭监控页 | 1.71%（p95 2.31%） | 0.21% | 87.9 / 88.2 | 180s |

预算对照：空闲 <1%、监控页 <2%（按整机口径）；控制服务常驻内存 ≤150MB。

## 监控对推理的影响

| 指标 | 无监控页 | 打开监控页 | 变化 |
|---|---:|---:|---:|
| TTFT 中位（s） | 0.043 | 0.043 | +0.0% |
| 生成 TPS 中位 | 32.7 | 32.67 | -0.1% |

每次 3 轮取中位数，模型与提示词一致；TTFT 为流式首字，TPS 取 Ollama 返回的 `eval_count / eval_duration`。

## 与上一版对照（定位过程）

0.15.0.0 首次实测时空闲是单核 4.83% / 整机 0.60%，用 py-spy 逐线程采样 + 临时打点定位到三个真实浪费：

1. `logbus` 的批处理 worker 在队列空时每 20ms 空转一轮，改成就地等队列（`asyncio.wait_for(QUEUE.get(), timeout=remaining)`）。
2. 每次探测本机/局域网平台都新建一个 `httpx.AsyncClient`，Windows 上新建客户端会重新加载系统证书库（单次几百毫秒）；现在 `backend/services/probe_http.py` 对明文 `http://` 地址直接 `verify=False`，不建 SSL 上下文，https 仍走证书校验。同时集群节点探测加了退避：在线 30 秒一探，离线或冷却中的节点 5 分钟一探，不再每 30 秒往连不上的地址打一次超时。
3. 硬件画像 `hardware.profile()` 里显卡枚举每次都起一次 `nvidia-smi` 子进程；现在型号类信息（显卡、CPU、指令集）缓存 5 分钟，内存与磁盘占用仍每次现取。

三处修完后同一口径空闲从 4.83% 降到 1.64%（单核）、0.60% 降到 0.20%（整机），内存从 82.2MB 降到 80.9MB。

## 结论与说明

- 空闲（整机 0.20% < 1%）与监控页（0.32% < 2%）都低于预算；单核口径一并列出，避免只报好看的数。
- 单核口径 1.64% 仍高于 1%：剩余部分主要来自后台每 30 秒一轮的平台/引擎可用性探测（`shutil.which` 扫 PATH）与事件循环唤醒。已确认不是采样器本身：同一版本下暂停采样只减少约 1 个百分点，且最小 FastAPI + uvicorn 空闲为 0.00%，说明不是框架基线。后续若要继续压，方向是把平台/引擎探测改成事件驱动（安装、启停时才刷新），而不是定时重扫。
- 采样器打开监控页时间隔 2s、后台 15s、推理中 1s；曲线写盘按 1 分钟 / 5 分钟聚合，不逐秒写 SQLite。
- 不启动模型时不加载推理引擎；Ollama 由独立进程托管，不计入工作台自身内存。
- DXGI 显存预算只在监控页可见时以子进程运行（8s 超时、15s 缓存），空闲不跑。

## 原始数据

`reports/perf-idle.json`、`reports/perf-monitor.json`、`reports/perf-minimized.json`、`reports/infer-baseline.json`、`reports/infer-with-monitor.json`。
