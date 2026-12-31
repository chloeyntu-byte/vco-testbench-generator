# VCO TB Generator

[English](README.md)

为 LC VCO 生成 Virtuoso 测试电路和 Maestro 分析设置。

![终端中的离线示例](docs/screenshots/offline-plan.png)

## 功能

- 浏览 OA 库并读取 DUT 端口，供用户确认端口角色。
- 搭建含电源、电压或电流控制源的测试电路，用 Verilog-A 寄存器将多位控制的十进制输入转换为二进制电平。
- 生成 schematic 和 config，配置 HB、HBNOISE，并添加频率、相噪和电源功耗输出。
- 在已有 Maestro 设置中添加测试，或为 ISF 测试加入 HB、HBNOISE、HBXF 和选定探针。
- 生成交付测试（L-e）：功耗、摆幅、谐波、四个频偏的相噪与 FoM，每个码一个 corner，另有电源 pushing 和温漂。
- 生成测试组（suite）：同一测试电路上的 HB、噪声、起振、共模二次谐波阻抗、偏置和电容阵列测试，可由 Maestro 运行，也可写成 Spectre 网表在命令行运行，输出名相同。
- 为 Maestro Circuit Optimizer（MCO）准备测试台：三个码 corner、指标对应表和配置文件。
- 运行已保存的测试，核验必需输出、保存信号，以及 corner 和 sweep 的覆盖情况。

## 环境要求

Python 3.11+ 可离线验证输入和生成计划。原生操作需要自行准备有许可证的 Virtuoso IC6.1.8 级环境、Spectre、相应 PDK 和 OA 库映射。软件提供 CLI、Python 接口和基于 Tkinter 的编辑器，无第三方 Python 运行依赖。

现有 IC6.1.8 配置可继承保存的全局模型组工艺角。结果校验会核对模型文件、
section 和扫参变量。参见 [调用规则](docs/CALLING_RULES.md)。

## 安装与离线示例

在仓库根目录，使用 Python 3.11 或更新版本：

```sh
python -m pip install .
vco-tbgen plan examples/generic-request.json --json
```

安装时要构建软件包，需要 `setuptools>=77`，pip 通常会联网下载。离线机器请先在环境中备好它，再运行 `python -m pip install --no-build-isolation .`；或安装在别处预先构建的 wheel。

示例是虚构的 L-c 请求，计划返回 `status: ready`。规划阶段仅读取并验证请求，无需 Cadence、OA 库或模型文件。输入说明见[离线示例](examples/README.md)。

## 在 Cadence 中使用

提供 DUT 的 OA 标识、`cds.lib` 映射、可写工作区及自己的 [PDK 绑定文件](docs/BINDINGS.md)。如果可执行文件不在 `PATH`，可设置 `TBGEN_VIRTUOSO`。如需加载本地环境脚本，可设置 `TBGEN_ENVIRONMENT_SCRIPT`。这些和其他本地设置可以放进一个[站点设置文件](docs/SITE.md)（英文）。请求也可通过 `runtime` 指定。

支持已导出的 VCO Design Studio 工程、已有 Maestro 测试，以及为选定 DUT 新建测试电路。[API 指南](docs/API.md)描述了三种入口和供本地加锁或调度使用的可选命令模板。

用 `vco-tbgen ui --request REQUEST.json` 打开 Studio 生成的请求：核对 DUT 接口，编辑工作点，一键在工作库的同一个 cell 里生成三个视图（schematic、config、maestro）。请求格式见[工作库请求约定](docs/TB_REQUEST.md)（英文）。

### 与 VCO Design Studio、Flux Studio 配合

在 [VCO Design Studio](https://github.com/chloeyntu-byte/vco-design-studio) 里点 **Advanced tools** > **Open VCO TB Generator**，会把设计、控制码和带 EM 模型的各 cell 视图一起交过来。EM 模型来自 [Flux Studio](https://github.com/chloeyntu-byte/flux-studio)，先在 Design Studio 里导入。1.10.0 与 Design Studio 1.4.0、Flux Studio 1.5.0 配套。流程说明见[工具配合](https://rf-fieldwork.com/vco/#flow)。

## CLI

| 命令 | 输入与输出 |
| --- | --- |
| `browse --cds-lib PATH` | 读取库及 cell 列表 |
| `describe --cds-lib PATH --lib LIB --cell CELL` | 读取 symbol 端口 |
| `classify DESCRIPTOR.json` | 离线建议端口角色及总线顺序 |
| `dut-only REQUEST.json` | 原生读取 L-a DUT |
| `ui [--request REQUEST.json]` | 编辑工作库请求并生成 L-c |
| `from-design-lab REQUEST.json --level L-c` | 根据工作库请求、导出数据或工程生成 spec。`L-b` 只生成测试电路，`L-e` 增加交付指标和 corner（`--delivery OPTIONS.json`），`suite` 生成多个命名测试。`--mco FILE` 给 L-c 或 L-e 加 MCO 配置。 |
| `delivery-summary RUN.json --spec SPEC.json` | 汇总 L-e 的码、电源和温度扫描点 |
| `plan SPEC.json` | 离线校验并返回计划与 spec 哈希 |
| `materialize SPEC.json --plan PLAN.json` | 原生生成 schematic/config 或 Maestro 测试 |
| `run MATERIALIZED.json` | 运行指定的已保存 Maestro 测试；suite 可用 `--test`、`--corner`、`--profile` 选择 |
| `run SPEC.json --backend spectre --test OSC_HB --output DIR` | 把同一测试写成 Spectre 网表并运行、测量；可加 `--set NAME=VALUE`、`--parallel N`、`--command-wrapper ARGV` |
| `netlist SPEC.json --test OSC_PN --corner CODE_08 --output DIR` | 只写网表 |
| `catalog SPEC.json` | 列出 suite 的测试、分析、输出和 corner |
| `results RECEIPT.json` | 读取结果或查询后台运行状态 |

## 调用规则

- [宿主程序调用规则](docs/CALLING_RULES.md)（英文）：如何找到生成器、完整度等级、调用流程、写入规则，以及 VCO ISF Explorer 的调用方式。

## 限制

原生流程此前在一套 Virtuoso IC6.1.8 与 Spectre 18.1 环境中覆盖三种 CMOS 工艺验证，工艺名不公开。示例采用虚构绑定和合成输入。已有测试保留机制仅验证了 setupdb v6 和 statedb v5。生成器负责准备和核验测试电路及结果。振荡器设计、其它版本的兼容性验证和签核由用户负责。

L-a 至 L-e、suite、MCO 配置、会话保留和结果核验详见[规范](docs/SPEC.md)。

## 未随仓库提供的内容

以下内容不随本仓库提供：

- 真实 PDK 的绑定文件和示例。`examples/generic-binding.json` 是虚构的，请按 [docs/BINDINGS.md](docs/BINDINGS.md) 自己编写。
- 你自己的 Cadence Virtuoso、Maestro、Spectre 安装，以及 OA 库、模型和许可证；所有原生步骤都需要。
- 振荡器设计与签核。生成器只负责建立和检查测试台，不做尺寸设计，也不验证电路。
- 真实工艺的验证数据。示例请求和快照都是合成的。

需要其中某一项，或想为你的环境要一个示例，请在 [GitHub Issues](https://github.com/chloeyntu-byte/vco-testbench-generator/issues) 提出，维护者会在那里回复。

## RF-FIELDWORK

- 总站（全部工具、演示片与项目进展）：https://rf-fieldwork.com/?lang=zh
- 本工具介绍页：https://rf-fieldwork.com/tbgen/?lang=zh

其他开源工具：

- [Flux Studio](https://github.com/chloeyntu-byte/flux-studio)：参数化射频无源器件、EMX 扫参、多目标优化与 SNPFit 拟合
- [Tank Scan Lab](https://github.com/chloeyntu-byte/tank-scan-lab)：LC 谐振腔扫描（f0、Rp、gm、起振裕量、损耗分摊）、电容阵列 C/Q 与谐振
- [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer)：三维阅读版图、定位 pin、追踪连接
- [VCO ISF Explorer](https://github.com/chloeyntu-byte/vco-isf-explorer)：ISF、闪烁噪声上变频与相噪贡献
- [VCO Design Studio](https://github.com/chloeyntu-byte/vco-design-studio)：LC VCO 结构包（自带 Class-B）、分层原理图与原生导出

## 许可证

[MIT](LICENSE)
