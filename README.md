# GroupBuy Local · 开团工作台

面向社群团长与工厂的本地开团 Skill 和参考工具：整理订单、人工核款、导出核价表与工厂单，再核对物流并生成逐人回执。

- **表格模式**：导入 UTF-8 CSV 或 XLSX，不绑定腾讯文档或特定 AI。
- **临时收单模式**：可选 Flask 参考应用；默认只监听本机。公网使用需要操作者授权部署 HTTPS 网关、访问控制和私有数据存储。不是托管 SaaS。
- **核款边界**：付款截图不是到账证明；由团主核实，程序只生成草稿，不自动发厂或发送回执。

![流程示意，均为虚构数据](docs/flow.svg)

## 快速开始

安装 Python 3.12，按下方完整说明运行虚构示例和测试。可先用表格模式，再决定是否部署临时收单服务。

## 公开边界

此仓库不包含真实团员资料、付款截图、二维码或账号凭证。不要把真实订单、数据库或导出文件提交到 Git。上线前请按 references/intake.md 完成部署与安全检查。

---
# 开团工作台 · 表格与临时收单

把订单、入账明细、人工确认和快递回传整理为可追溯的工作簿。可直接读取自己维护的表格。腾讯文档、问卷星等仅是可选的导出来源。本地文件模式不联网，不要求平台账号、特定聊天工具、付费服务或套餐。

## 选择入口

- 已有表格时，直接按下方示例操作，无需安装 Web 依赖。
- 要让团员手机填单时，由你自己的 AI 根据 [临时收单指南](references/intake.md) 在你的环境里生成表单和后端。这里提供小规模单团参考实现，未提供托管账号或常驻服务。仅在你明确同意部署和访问范围后，才能开放经验证的 HTTPS 地址。

### 本机演练

仅用虚构数据。下面的命令在当前电脑启动服务，启动时在终端私下设置本次团长口令，至少 16 位。数据文件请放在项目外部的私人目录。

```sh
python -m pip install -r requirements-web.txt
python scripts/intake.py --db ../private/demo.sqlite --hours 24 --item 示例短袖 --price 39.00
```

在同一电脑的浏览器地址栏输入 `127.0.0.1:8765/` 模拟团员下单，另用一个隐私窗口打开 `127.0.0.1:8765/login` 模拟团长。两处本机地址都不能给外地团员使用。团长用真实账单核对后才可确认。后台可下载核价表、工厂单和独立确认表。演练后点「立即结束收单」，核实已导出，再退出登录并用 Ctrl+C 停止本机进程。过期只停收单，不自动清库。参考指南处理删除和备份。不要公开项目目录或数据库。

## 三分钟跑通虚构示例

解压后进入含本文件的 groupbuy-local 文件夹。用 Python 3.12，首次安装依赖需要可用的软件源或本地离线包，已有依赖可略过第一行。Windows 若有 py 启动器，可用 py -3.12 替换 python。

```sh
python -m pip install -r requirements.txt
python scripts/build_trial_workbench.py --input examples/orders.csv --mapping examples/mapping.json --bill examples/bill.csv --review examples/review.csv --returns examples/returns.csv --output output/demo.xlsx
python -B -m unittest discover -s tests -v
```

[订单](examples/orders.csv) 有两列自定义表头，按 [映射](examples/mapping.json) 归入统一字段。配套 [账单](examples/bill.csv)、[人工确认](examples/review.csv) 和 [物流回传](examples/returns.csv) 都是虚构的。

| 检查文件 | 预期结果 |
|---|---|
| output/demo.xlsx | 6 单，4 单人工已核款。A-04 只有原表声明和凭证，A-05 实收少 1 元，两单待复核 |
| output/demo_工厂单_待核对.xlsx | 只有 A-02，含内部订单与买家编号、商品规格、数量和收货信息 |
| output/demo_人工确认模板.xlsx | 6 行快照，确认列留空，供另存填写 |
| output/demo_逐人回执 | 2 份独立草稿，样例甲 2 单，样例戊 1 单。每份仅称呼和运单号 |

已有同名输出会停止，请换一个 --output。没有通过核验的回执时不建回执目录。不开启平台、不提交、不自动发送。支持目录式 Skill 的客户端可以加载整个 groupbuy-local 文件夹，入口为 [SKILL.md](SKILL.md)。也可只用命令行。

## 换成自己的文件

每次处理一个团、一种币种、一行一张订单。先读 [输入规范](references/schema.md)。买家编号可用团主自建代号，须稳定且能区分不同买家。请预先把编号设为文本，特别注意前导零。导入前备份、核对列名和源数据，仅使用可信文件。

**第一步，盘点订单。** 已按标准命名的多页 Excel 可这样运行。单页文件无需 --sheet。非标准表头增加 --mapping 指向自己的 JSON。

```sh
python scripts/build_trial_workbench.py --input orders.xlsx --sheet 订单 --output private/first.xlsx
```

先查看「字段映射」「异常复核」和选中页的原始文本，补正歧义。首轮不会推定付款。空的工厂草稿表示没有满足条件的订单。请勿将内部确认模板、账单或主簿发给外部。

**第二步，人工核账。** 把 first_人工确认模板.xlsx 另存为 verified.xlsx，保留订单快照不变。团主对照实际入账记录逐行填交易号、核款确认「已核款」及复核人。不能确认则留空。可用 --bill 附加整理过的入账表交叉检查，提供后应覆盖本团完整记录。无法导出账单时可省略该参数，团主仍须核实真实交易并填写交易号。

```sh
python scripts/build_trial_workbench.py --input orders.xlsx --sheet 订单 --bill bill.csv --review verified.xlsx --output private/second.xlsx
```

**第三步，核对发货。** 工厂单只包含已核款、无需暂缓且没有发厂或物流记录的订单。对外只用必要的内部代号，先检查整段地址中的多余隐私。由人决定是否发厂。实际发厂后请在下一轮原表副本标记「已发工厂」，避免重复。收到物流回传后，先执行下面命令看「物流核对」。复核人确认已发货，再在原有 verified.xlsx 的副本里补对应快递单号和发货确认「已核发货」。用该副本替换 --review，并换一个输出名再运行。每次都要提供当前整批有效文件，系统不会记忆上轮已发厂清单或合并上轮手工批注。

```sh
python scripts/build_trial_workbench.py --input orders.xlsx --sheet 订单 --bill bill.csv --review verified.xlsx --returns returns.xlsx --output private/shipment.xlsx
```

回执按买家编号分开，文件名为顺序编码。只依据本次主簿的「回执文件」找到相应草稿，不要跨批次沿用序号。请人工确认收件人、订单和运单，勿群发。只要有疑问就暂停。

## 边界和维护

- 表格适配器、可替换接口及扩展测试见 [适配器说明](references/adapters.md)。默认支持 UTF-8 CSV、XLSX。旧 XLS 需先另存。不会下载图片、识别截图或解析平台原始对账单。
- 每单限一笔交易和一个运单。拆单、合单、退款、重复、金额或身份冲突转人工。工作簿只保存所选页文本，其他工作表、样式、图片和公式计算结果不复制。临时测试和用户资料请放在包外。
- 脚本无法验证复核人身份、实际到账或物流真实性。请先控制确认文件的写入权限，核实实际明细。内部文件含敏感信息，由团主保管和处置。
- 使用 openpyxl 3.1.5 及其依赖 et-xmlfile 2.0.0，安装元数据均为 MIT，包内不含依赖源码。当前为本地候选包，项目授权与发布另行确认。
