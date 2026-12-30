# Digital Logic Agent（数电实验离线助手）

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

一个给数字逻辑电路设计和面包板实验用的离线桌面工具。自带 31 种常见 74HC 芯片和外设的引脚库、纯 Python 标准库写的 ERC 检查器、组合/时序仿真器、原理图/波形 SVG 渲染和面包板接线表生成，可以用原生窗口直接运行（Windows / macOS），不用开黑框命令行，也不依赖外部浏览器。

目前项目还在持续打磨：
- 常见的基础和中等难度单电路（门电路、译码/选择器、全加器、计数器、序列发生器、分频器等）成功率和速度都还可以，但还有提升空间；
- 太复杂的电路（多级混合时序、高约束综合题等）在本地 35B 小模型上经常会超时或做不完；
- 仿真通过只能说明逻辑和引脚接法对得上，真插面包板通电前还是得自己看一眼电源脚、限流电阻和正负极。

---

## 测试环境与实测性能

下面这些数据都是在作者自己的笔记本上实测的：

| 项目 | 配置 |
| :--- | :--- |
| 系统 | Windows 11 (x64) |
| CPU | Intel Core i7-13700HX |
| GPU | NVIDIA GeForce RTX 5060 Laptop GPU（8 GB 显存，驱动 `621.47`） |
| 内存 | 16 GB 单通道 DDR5（`4800 MT/s`） |
| 硬盘 | NVMe SSD（本地模型和转换包共占约 22.5 GB） |
| 推理引擎 | [Strata](https://github.com/Niko1221/Strata) `v0.2.42`（引擎 `0.1.94` + CPU 视觉 `strata-vision`） |
| 本地模型 | `Qwen4-35B-A3B` Compact（128K 预设） |

### 运行时占用与速度（128K 日常档）

| 指标 | 实测值 | 备注 |
| :--- | :---: | :--- |
| 显存占用 | ~7.2 GiB / 8.0 GiB | 跑起来后基本吃满 8 GB 显存，余量约 860 MiB |
| 内存占用 | ~5–6 GiB 锁页内存 | 16 GB 内存下比较紧，建议关掉高占用后台软件 |
| 13.2K 长上下文预填充 | ~1,175 tok/s | 首轮读入系统提示词和工具定义 |
| 实际生成速度 | 19–29 tok/s | 多轮调用工具时的日常速度 |
| 热缓存续问 | 28–34 tok/s | 命中前缀 KV 缓存后 |

如果你的电脑低于 **8 GB 独显 + 16 GB 内存 + NVMe SSD**（或 macOS Apple Silicon 24 GB 统一内存），跑本地 35B 模型会比较卡，甚至可能因为锁页内存不够起不来。配置不够的话，可以直接切到「纯工作台模式」手动编辑网表仿真出图，或者接一个更轻量的本地/外部模型。

---

## v0.3.3 本地综合与验收

新会话使用 Auto 时，符合支持语法的一位全加器、双三态选择器、12 小时计时器及分频器可走本地综合。可直接试用示例三和示例七。程序在隔离草稿中逐板校验并出图，全部通过再提交。含附件、附加条件或库存不符时不套用整批方案。

- 示例三按 8 行核对和与进位，两个选择器共用部分输入，S1 为高位。枚举 64 行核对选通与使能互斥，未模拟实物传播延迟。
- 示例七的静态四位显示需要 4 片 74HC48、4 只共阴数码管。新安装默认每类 IC 两片，请按实际库存设置。按每拍一分钟独立核验 00:00 到 11:59 及回零。分频器另板按半拍核验。
- Windows 自检可运行 DigitalLogicAgent.exe --check-runtime --check-designs，以临时会话验证两组内置设计及 SVG，不启动模型。

## 实测效果展示与近期突破（v0.3.2）

都在上面这台笔记本的本地 `Qwen4-35B-A3B` Compact（`effort="auto"`，原版课程题干零提示）上实测，结果均由独立仿真脚本逐拍核验真值与波形：

- **突破 1｜纯手工零捷径首次打通复杂多子题（示例五 3/3 全绿）**：依托每块新子板首轮自动恢复高思考预算（`initial_design_high`）与循环状态序列等价复验机制，本地 35B 小模型在完全不走题型捷径的前提下，25 轮自主完成 RS 消抖、异步加法 4 分频、4 盏 LED「3 亮 1 暗循环右移」流水灯三块独立子板搭建、归档拆板复用库存与出图（实测 3/3 独立真值全通过）。
- **突破 2｜「模型选方案 + 程序做确定性综合」范式落地（`msi_synth.py` / `selector_synth.py`）**：将三变量 SOP 译码/选择器映射、双工况 4/8 位计数寻址查表（按列香农化简为 `GND`/`ctrl`/`~ctrl`/`VCC`）等程序可 100% 确定计算的环节抽离给通用综合器，模型负责选方案、程序负责无错接线与双工况激励验收；示例六提速至 **1.2–4.5 s**（换任意 4/8 位序列均适用，0 硬编码答案），失败草稿回复「继续」可在 **0.36 s** 原子复验脱困。
- **突破 3｜通用死循环刹车与驱动锥诊断**：针对小模型陷入复读或重复只读查表原地打转的问题，新增可见输出复读熔断与连续 3 次无效操作自动触发的目标输出驱动锥分析（直接定位未参与输出的漏接器件并暂禁重复读工具）。

| 题目 | 限时 × 次数 | 独立核验通过 | 典型耗时 / 轮次 | 备注 |
| :--- | :---: | :---: | :---: | :--- |
| **示例五：触发器综合应用（三子题纯手工）**<br>（RS 消抖 + 4 分频 + 3 亮 1 暗右移流水灯） | 单次实测 | **3 / 3 子板全过** | 25 轮（约 14 min） | 零捷径纯 `patch_netlist` + `archive_subboard`，子题 3 五轮一把过 |
| **示例六：可控序列发生器（`counter_lut`）**<br>（`74HC161` + `74HC151` + `74HC04`，双工况查表） | 80s × 5 | **5 / 5** | **1.23–4.50 s** · 1 轮 | 4 位换题 4.69 s、失败存档「继续」脱困 0.36 s，48 组随机序列逐拍全过 |
| **示例七：多模分数分频器**<br>（含 `2.5` 等间隔分频与半周期相位整形） | 600s × 3 | **3 / 3** | — | 全部通过 Icarus 两相交叉验证（0 毛刺） |
| **多子板拆板复用验证（双子题）**<br>（限 1×`74HC74` 分别做异步加/减 4 分频） | 480s × 1 | 两板物理功能均通过 | 子题 1：107.0 s / 5 轮 | 自动归档拆板释放库存 |

下面是一次新版实测由本地模型离线自动生成的示例六原理图与仿真波形（已修复单通道悬空线尾、电源汇流错位与开关符号绘制）：

![示例六原理图](docs/assets/exp6_schematic.svg)

![示例六仿真波形](docs/assets/exp6_waveform.svg)

---

## 两种使用方式

桌面端是同一套程序，右上角「设置与参数」里可以直接切换：

### 1. 完整离线版（桌面端 + Strata + Qwen4）
- 因为 GitHub Releases 单文件有 2 GB 限制，而模型权重约 22.5 GB，客户端本体和模型包分开存放；以后在设置里点「手动检查更新」即可检测并打开新版客户端的下载链接，不用重下模型。
- 窗口右上角「设置与参数」里带了本机硬件检测、三档预设（8GB+16GB 128K / 低内存 32K / 高配 128K）、**下载与配置引导**，也开放了 Strata 的常用参数微调，写入 `server*.json` 前会自动留一份 `.last_good` 备份。
- Windows 下点击关闭按钮，默认会询问是最小化到系统托盘还是退出。完全退出时，会尝试停止由本程序启动且不再被其他实例使用的本地模型；勾选不再提示后下次按习惯执行。
- 离线打包整合脚本在 `packaging/package_complete_bundle.ps1`（用于自行组装网盘/U 盘离线完整包）。

#### 3 步自己配齐 Strata + Qwen4

1. **下载桌面客户端（约 14 MB）**：前往本仓库 [Releases 页面](https://github.com/dlooo21/digital-logic-agent/releases) 下载对应系统的压缩包或镜像，解压/安装后即可打开。
2. **安装 Strata 推理引擎**（NVIDIA RTX 50 系显卡需驱动 `>= 580.65` / CUDA 13）：
   - Windows PowerShell：
     ```powershell
     irm -TimeoutSec 120 https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 | iex
     ```
   - macOS / Linux：
     ```bash
     curl -fsSL https://github.com/Niko1221/Strata/releases/latest/download/install.sh | sh
     ```
   - 也可以直接到 [Niko1221/Strata Releases](https://github.com/Niko1221/Strata/releases) 手动下载。
3. **下载 `Qwen4-35B-A3B` Compact 权重（约 22.5 GB）并套用参数**：
   - 可以直接运行 `strata launch` 按交互引导拉取，也可以提前下载 `Qwen4-35B-A3B-Compact.strata` 和 `Qwen4-35B-A3B-PLE-Q4.gguf`：
     - 国内高速源（ModelScope）：[strata-engine/Qwen4-35B-A3B-Strata](https://www.modelscope.cn/models/strata-engine/Qwen4-35B-A3B-Strata)
     - 官方源（Hugging Face）：[strata-engine/Qwen4-35B-A3B-Strata](https://huggingface.co/strata-engine/Qwen4-35B-A3B-Strata)
   - 8 GB 显存 + 16 GB 内存调优好的参考配置模板见 [`packaging/server.example.json`](packaging/server.example.json)（也可以在软件「设置与参数 → 下载 / 配置引导」里一键复制）。启动 Strata 监听 `127.0.0.1:8080` 后，客户端右上角会自动变绿显示模型在线。

### 2. 独立 Harness 版（接自己的本地模型 / 纯工作台）
如果你手里已经有跑好的本地模型（Strata / Ollama / LM Studio / vLLM）或云端 OpenAI 兼容接口，直接跑客户端就行：
- **模型来源**和**护栏策略**是分开选的：接自己的 7B–35B 本地小模型时，默认保留全部针对小模型做的防跑偏提示词、防空思考和防重放逻辑；如果接的是大参数强模型，可以切成「轻量验证模式」，只保留芯片库、ERC、仿真器和一键出图/接线表；
- 也可以切成「无模型纯工作台」，直接粘贴或编辑网表 JSON，一键做 ERC、仿真、出图和接线表。

#### 如果你也用 Strata 跑 `Qwen4-35B-A3B` Compact（8GB 显存 + 16GB 内存调优参考）

| 参数 / 环境变量 | 推荐值 | 说明 |
| :--- | :--- | :--- |
| `--max-context` | `131072` | 128K 上下文 |
| `--kv` | `q4_0` | 压缩 KV 显存，8GB 卡跑 128K 比较稳 |
| `--kv-resident` | `20480` | 显存常驻窗口，超出部分走锁页内存 |
| `--prefill` | `2048` | 8GB 卡上预填充速度比较均衡的分块大小 |
| `--vram-reserve-mib` | `700` | 给系统桌面留一点显存余量 |
| `--ple-io` | `direct` | NVMe 直读 PLE-Q4，比 `mmap` 快不少 |
| `STRATA_RAM_KEEP_GIB` | `5` | 16GB 内存下给系统留 5 GiB，避免锁页分配失败 |
| `STRATA_Q4S_PCIE_TIER` | `0` | 16GB 内存下建议设 0，能避免命中率掉速 |
| `STRATA_NATIVE_DENSE_ARENA` / `STRATA_PREFILL_WARM` | `1` / `1` | 开稠密内存池和预填充预热 |
| `reasoning_loop_recovery` | `"recover"` | 配合 `presence_penalty: 0.5` 缓解思考复读 |
| `vision.gpu` | `false` | 视觉编码放 CPU，不抢文本显存 |

---

## 主要功能

### 用实物芯片搭建时序电路

`build_seq_module` 根据当前库存生成接线。计数查找表按输入数据自动生成激励和断言，其他模块由模型另行调用 `simulate_netlist`。所有模块均须通过功能验收才能交付。

| kind | 适用范围 |
| --- | --- |
| `counter_stage` | 同步模 N 计数级（支持 `74HC161` / `74HC191` 及自定义模值与进位反馈）。 |
| `counter_lut` | 以 74HC161 低位为地址，把两行 4 位或 8 位二进制表按列合并，映射到 74HC153 或 74HC151。需要时加入反相器，按两个控制条件逐拍复验。 |
| `display_driver` | BCD 译码与七段数码管显示级（`74HC48` + 限流电阻 + 共阴数码管）。 |
| `frequency_divider` | `74HC161` 同步计数与 `74HC74` 相位寄存。支持整数 2–16、半整数 1.5–7.5，可选 `duty_cycle`（高电平占整数个半拍）。 |

Auto 在草稿有明确失败记录、连续三次只读或无效修改时检查哪些器件没有参与目标输出，下一轮暂时停用重复查询。对于完整且无附加限制的双工况计数查找表，只有当同一网表、同一版本的输出序列失败且新方案通过原验收和出图检查时，才会替换草稿并保留检查点。其他任务保留原稿，由模型继续定位故障。

离散锁存器、异步级联计数器与移位流水灯等电路均由模型自主规划并通过 `patch_netlist` / `import_structural_verilog` 搭建与验证；多子题任务支持 `archive_subboard` 归档拆板释放库存。外部事件仿真的门延迟仅为示意值，桌面版可在可执行文件同级的 `runtime/iverilog/bin` 安装匹配的 Icarus 及其依赖。

### 其他功能

- **芯片库（`chips.py`）**：内置 31 种器件（16 颗常用 74HC + 9 颗扩展芯片 + 6 种外设），前端可以直接加自定义芯片、改物理片数上限和记避坑笔记。
- **仿真、静态语义与硬门禁（`simulator.py` / `logic_verifier.py` / `app.py`）**：支持 ERC 检查、151/153/138/194/374/573 静态禁能告警、组合/时序/半周期两相采样仿真、自启动检查、分数分频与同步向量断言、RS 消抖验证、LED 极性检查、多工况验收预检与多独立子题拆板归档（`archive_subboard`）；本机装了 Icarus Verilog 或 ModelSim 的话也支持交叉验证。
- **组合逻辑快速设计**（`msi_synth.py`）。Auto 新对话可直接综合明确指定 74HC138 或 74HC153 的三变量与或式，例如「用74HC153实现组合函数 F = A'BC + AB'C + ABC'」。程序逐一验证八种输入并出图。遇到其他约束、库存不足或任一子板验收失败时，整批退回常规设计流程。模板浏览仍可手动调用。
- **时序验收**。循环状态序列可以换起点或写多圈，非循环序列仍按原顺序比较。重新验收历史失败项时保留仿真长度和激励要求。
- **原理图、事实卡与接线表**（`svg_renderer.py` / `web/index.html`）。支持正交走线、跳线弧、浅深色主题、导出 SVG 和 2× PNG、复制 Markdown 接线表。最后一块子板归档后显示汇总事实卡，旧会话可按归档记录补显。

<details>
<summary>点击展开一段最小网表 JSON 示例（可在纯工作台模式直接粘贴出图）</summary>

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
</details>

---

## 从源码运行与打包

核心引擎只用 Python 3.12 标准库，不装任何第三方包就能直接跑网页版：

```bash
python app.py --port 8090 --open-browser
```

原生桌面窗口模式：

```bash
pip install -r packaging/requirements-desktop.txt
python desktop_app.py
```

本地打包：

```powershell
# Windows x64 -> dist/DigitalLogicAgent/DigitalLogicAgent.exe
pwsh -File packaging/build_windows.ps1
```

```bash
# macOS Apple Silicon -> dist/DigitalLogicAgent.app + .dmg
bash packaging/build_macos.sh
```

跑离线测试：

```powershell
$env:DLA_TEST_LIVE = "0"
python -m unittest tests.test_suite
```

---

## 数据与协议

- **本地数据**：程序默认完全离线运行，会话、自定义芯片和配置都存在本机用户目录（Windows 在 `%APPDATA%\DigitalLogicAgent`，macOS 在 `~/Library/Application Support/DigitalLogicAgent`；也可以在程序旁放一个 `desktop_config.json` 自定义数据目录）。只有手动点「检查更新」时才会请求 GitHub Releases；如果自行配置了远程 API，密钥会以本地配置文件保存在上述目录（前端仅显示掩码），健康检查和对话请求会发往你配置的服务商。
- **开源协议**：代码采用 [MIT License](LICENSE)，第三方组件说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
