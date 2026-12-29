# Digital Logic Agent · 数电实验专精离线助手

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

面向数字逻辑电路设计与面包板实验的 **离线优先（Offline-First）AI 电路工程工作台**。内置 31 种常见 74HC 芯片与外设精确引脚库、纯 Python 3.12 标准库 ERC 电气规则检查、组合/时序/半周期/自启动仿真器、矢量原理图与波形 SVG 渲染引擎及面包板逐脚接线表生成器，并支持 Windows / macOS 独立原生桌面窗口运行（不依赖外部浏览器与黑框命令行）。

> **重要声明（诚实能力边界）**
> 本项目仍处于持续打磨的**实验阶段**，尚未完善：
> - **简单与中等规模单电路**（如基本门电路、译码/选择器、全加器、计数型序列发生器、常见分频与基础计数器）成功率与完成速度尚可，但仍有提升空间；
> - **过度复杂的电路**（如多级大型混合时序系统、高约束复杂综合题、单板多子任务混搭）在 35B 本地模型下仍可能耗尽轮次或无法在限定时间内完成；
> - 仿真结果不等同于真实硬件实测，面包板通电前请务必自行核对芯片型号、供电引脚、去耦电容与极性。

---

## 一、实测硬件配置、推理速度与资源占用（请务必阅读）

以下全部数据均来自作者真实开发机的实测记录，并非理论推算：

| 项目 | 实测环境 |
| :--- | :--- |
| 操作系统 | Windows 11 (x64) |
| CPU | Intel Core i7-13700HX |
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU（**8 GB 显存**，Blackwell `sm_120`，驱动 `621.47`） |
| 内存 | **16 GB 单通道 DDR5**（实际运行 `4800 MT/s`） |
| 存储 | NVMe SSD（本地模型与转换包总计占用约 **22.5 GB**） |
| 推理引擎 | [Strata](https://github.com/Niko1221/Strata) `v0.2.42`（主引擎 `0.1.94` + CPU 视觉 `strata-vision`） |
| 本地模型 | `Qwen4-35B-A3B` Compact（`qwen4-35b-a3b-compact`，128K 预设） |

### 实测吞吐与运行时资源占用（128K 日常调优预设）

| 指标 | 实测数值 | 说明 |
| :--- | :---: | :--- |
| 显存占用（VRAM） | **~7.2 GiB / 8.0 GiB** | 热专家与常驻 KV 占满绝大部分显存（约剩 ~860 MiB 余量） |
| 主机锁页内存 | **~5–6 GiB** | 加上操作系统与应用自身占用，16 GB 内存已接近边界 |
| 13.2K 长上下文冷预填充 | **~1,175 tok/s** | 首轮冷启动读入完整系统提示词与工具 Schema |
| 日常生成速度（Decode） | **19–29 tok/s** | 实际多轮工具调用场景（取决于桌面显存占用与缓存命中） |
| 热缓存续问（Decode） | **28–34 tok/s** | 命中前缀 KV 缓存（98%+ 命中率）时 |

> **硬件门槛警示**：**低于上述配置（8 GB 独显 + 16 GB 内存 + NVMe SSD，或 macOS Apple Silicon 24 GB+ 统一内存）的设备运行本地 35B 模型体验可能明显卡顿、触发锁页内存不足，甚至直接无法启动！**
> 如果你的电脑配置低于此基线，建议：① 在软件右上角「设置与参数」切换为**无模型纯工作台模式**（零显存占用，直接导入网表/结构化 Verilog 仿真出图）；或 ② 使用**独立 Harness 版**接入更轻量的本地模型或外部 OpenAI 兼容服务。

---

## 二、真实基准测试记录与成果展示

以下基准均在**上述单机本地 `Qwen4-35B-A3B` Compact（`effort="auto"`，单次 900 秒上限）**下运行，并由独立于 Agent 的真值脚本逐一核验仿真波形与功能：

| 测试任务 | 限时 × 轮数 | 独立功能正确率 | 耗时（平均 / 最快 / 最慢） | 轮次（平均 / 范围） | 引脚冲突 / 假通过 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **示例六：可控序列信号发生器**<br>（`74HC161` + 数据选择器，`x=0: 01100011`，`x=1: 11001010`） | 900s × 5 | **5 / 5** | **288.9 s**<br>（93.4 s – 590.1 s） | **10.6 轮**<br>（6 – 16 轮） | **0 / 0** |
| **示例五（旧单板方案，复杂三子题）**<br>（RS 消抖 + 异步加法 4 分频 + 4 盏 3 亮 1 暗右移流水灯） | 900s × 5 | **0 / 5** | 超时 | — | 0 假通过 |
| **多子板拆板复用验证（双子题）**<br>（限 1×`74HC74` 独立完成异步加法 4 分频 + 异步减法 4 分频） | 480s × 1 | 子题 1 107s 自动归档拆板；两板物理功能均正确 | 子题 1：**107.0 s / 5 轮** | — | 已实现拆板释放库存 |

### 示例六实测交付成果样例

由 Agent 在本机 100% 离线自动完成芯片选型、ERC 校验、双分支序列断言验证与矢量出图：

![示例六矢量原理图](docs/assets/exp6_schematic.svg)

![示例六时序波形图](docs/assets/exp6_waveform.svg)

---

## 三、两种体验与分发路线

本项目面向不同硬件与使用习惯，提供**同一套桌面核心、两种体验路线**（且均内置**手动检查更新**，点击后同步作者发布的最新稳定版本，绝不后台静默更新）：

### 路线一：一体化完整版（桌面应用 + Strata 引擎 + Qwen4 模型）
适合希望“开箱即用、100% 离线运行本地大模型”且硬件满足基线的用户：
- **为什么采用“应用本体 + 运行时/模型包”分层分发**：GitHub Releases 对单个文件有 **2 GiB** 硬上限，而 `Qwen4-35B-A3B` Compact 权重与词表约 **22.5 GB**；同时将桌面应用与 22.5 GB 权重解耦，后续你点击**「手动检查更新」**同步新版稳定版应用时，只需更新几十 MB 的客户端，无需重复下载模型。
- **开箱内置能力**：
  - **独立原生桌面窗口**：双击 `DigitalLogicAgent.exe`（Windows）或 `DigitalLogicAgent.app`（macOS）直接启动，无需外部浏览器、无黑框命令行。
  - **可视化运行时调参**：点击右上角「设置与参数」，支持一键本机硬件自检、切换预设档位（8GB+16GB 128K 基线 / 低内存 32K / 高配 128K），并自由调节 `max-context`、`kv`、`kv-resident`、`prefill`、`vram-reserve-mib`、`ple-io`、`STRATA_RAM_KEEP_GIB`、`STRATA_Q4S_PCIE_TIER`、`presence_penalty` 等参数；写入本机 `server*.json` 前自动备份 `.last_good` 便于恢复（为防命令注入，Web 界面不直接执行任意外部脚本）。
  - **手动检查稳定版更新**：在设置弹窗点击「手动检查更新」，按需同步作者发布的最新稳定 Release。
- 离线整包组装脚本见 `packaging/package_complete_bundle.ps1`（自动生成全文件 SHA-256 `manifest.json`）。

### 路线二：独立 Harness 框架版（自带本地模型 / 纯工作台 / 可选云端）
适合已有本地模型服务（Strata / Ollama / LM Studio / vLLM）或仅需纯离线数电工作台的用户：
- **模型来源与护栏策略相互独立（可自由组合）**：
  - **小模型强化护栏模式（所有本地模型默认开启）**：即便你导入的是自己的 7B–35B 本地小模型，也会完整保留我们针对小模型打磨的全部提示词、防空思考恢复、只读重放防火墙与分阶段搭建引导；
  - **轻量验证模式（适合强云端/大参数模型）**：精简面向小模型的保姆级提示词与干预，但 **100% 保留确定性芯片物理引脚库、库存约束、ERC、组合/时序/半周期仿真、功能断言与一键原理图/波形/接线表生成**；
  - **无模型纯工作台模式**：无需任何模型或 API Key，直接在右侧「网表 JSON」页签粘贴/编辑网表，一键完成 ERC + 仿真 + 矢量出图 + 面包板接线表。

#### 如果你也使用 Strata 运行 `Qwen4-35B-A3B` Compact（8GB 显存 + 16GB 内存推荐调优参数）

以下是我们在 RTX 5060 Laptop 8GB + 16GB 单通道 DDR5 实测最稳、最快的 Strata `v0.2.42`（引擎 `0.1.94`）参数组合：

| 参数 / 环境变量 | 推荐值 | 调优原因 |
| :--- | :--- | :--- |
| `--max-context` | `131072` | 128K 上下文上限，支撑多轮复杂电路排查 |
| `--kv` | `q4_0` | 较 `fp16`/`k8v4` 显著压缩 KV 显存以适配 8GB 显存（128K 实测稳定） |
| `--kv-resident` | `20480` | 固定显存常驻窗口 + 锁页内存流式溢出，稳定跨页不崩 |
| `--prefill` | `2048` | 8GB 显存预填充吞吐甜点，避免大缓冲挤走热专家 |
| `--vram-reserve-mib` | `700` | 给系统桌面与 DMA 缓冲留出稳定余量 |
| `--ple-io` | `direct` | NVMe SSD 直读 PLE-Q4 词表，13K 预填充显著快于 `mmap` |
| `STRATA_RAM_KEEP_GIB` | `5` | 16GB 内存下为系统保留 5 GiB 余量，防锁页启动失败 |
| `STRATA_Q4S_PCIE_TIER` | `0` | **关键防坑**：16GB 内存下关闭自动小池防命中率断崖掉速 |
| `STRATA_NATIVE_DENSE_ARENA` / `STRATA_PREFILL_WARM` | `1` / `1` | 启用稠密内存池与预填充预热 |
| `reasoning_loop_recovery` | `"recover"` | 配合 `sampling.presence_penalty: 0.5`，大幅缓解思考复读死循环 |
| `vision.gpu` | `false` | 视觉编码强制走 CPU（0 MiB 显存），避免拖垮文本生成速度 |

---

## 四、核心技术特性

- **31 种器件精确引脚库**（`chips.py`）：16 颗常用 74HC 逻辑/时序芯片 + 9 颗扩展芯片（含开漏 `74HC01/03/12`、三态总线、20 脚锁存/寄存器及 `CD4007UB`）+ 6 种外设（`LED`、`RES`、`SEG7_CC`、`SEG7_CA`、`SW`、`PULLUP`），支持前端自定义扩展器件与物理库存上限。
- **确定性自检闭环（15 工具）**：包含 `lookup_chip`、`patch_netlist`、`import_structural_verilog`、`synthesize_comb`、`build_seq_module`、`get_netlist_state`、`restore_draft`、`simulate_netlist`、`simulate_subcircuit`、`verify_logic`（含 `timing_plan`）、`verify_transition`、`render_schematic`、`archive_subboard`（多独立子题拆板归档复用库存）、`list_lab_templates`、`propose_chip_note`。
- **强验收门禁**：支持半周期两相采样、精确分数分频（`freq_div`）、同步多输出向量移位断言（`output_vector_sequence`）、RS 消抖正向功能验证、LED 阳/阴极真实物理极性亮灭判定、多子题独立作用域与持久化矛盾台账，以及可选本机离线 Icarus Verilog / ModelSim 交叉验证。
- **矢量原理图与面包板接线表**（`svg_renderer.py`）：IEEE/ANSI 标准门符号、DIP 物理引脚号、正交 Manhattan 走线与跨线圆弧跳线、浅/深色双主题、无损 `.svg` / 2× `.png` 导出与一键复制 Markdown 接线表。

### 统一网表 JSON 示例（可在纯工作台模式直接粘贴出图）

```json
{
  "title": "74HC74 二分频示例",
  "description": "Q_N 反馈至 D 构成上升沿 T' 触发器，低有效异步清零 RST_N",
  "components": [
    {"id": "U1A", "chip": "74HC74", "unit": "A", "label": "FF0", "value": ""}
  ],
  "inputs": [
    {"name": "CLK", "kind": "clock", "default": 0},
    {"name": "RST_N", "kind": "reset_n", "default": 1}
  ],
  "outputs": [
    {"name": "Q0", "net": "Q0"}
  ],
  "nets": [
    {"name": "CLK", "nodes": ["CLK", "U1A.CLK"]},
    {"name": "RST_N", "nodes": ["RST_N", "U1A.CLR_N"]},
    {"name": "VCC", "nodes": ["VCC", "U1A.PRE_N"]},
    {"name": "Q0", "nodes": ["U1A.Q"]},
    {"name": "Q0_N", "nodes": ["U1A.Q_N", "U1A.D"]}
  ]
}
```

---

## 五、从源码运行与打包（Windows / macOS）

### 1. 纯标准库直接运行（无需任何 pip 依赖）

```bash
# 仅需 Python 3.12+
python app.py --port 8090 --open-browser
```

### 2. 以原生桌面窗口运行（Windows WebView2 / macOS WKWebView）

```bash
pip install -r packaging/requirements-desktop.txt
python desktop_app.py
```

### 3. 构建独立可执行程序

- **Windows x64**（生成 `dist/DigitalLogicAgent/DigitalLogicAgent.exe`）：
  ```powershell
  pwsh -File packaging/build_windows.ps1
  ```
- **macOS Apple Silicon**（生成 `dist/DigitalLogicAgent.app` 与 `.dmg`）：
  ```bash
  bash packaging/build_macos.sh
  ```
  > 注：macOS 站外分发需在真机环境配合 Apple Developer ID 完成签名与公证，且 Apple Silicon 统一内存的 Strata 参数与 Windows 独立显存不同，建议在 macOS 真机实测后再启用完整版预设。

### 4. 运行离线自动化测试套件

```bash
# Windows PowerShell
$env:DLA_TEST_LIVE = "0"
python -m unittest tests.test_suite

# macOS / Linux
DLA_TEST_LIVE=0 python3 -m unittest tests.test_suite
```

---

## 六、开源协议与隐私说明

- 本项目代码采用 **[MIT License](LICENSE)** 开源。
- 第三方组件与权重再分发说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 离线隐私与数据本地化说明见 [PRIVACY.md](PRIVACY.md)。
