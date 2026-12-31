# 适配器

[内置实现](../scripts/adapters.py) 提供 CSVAdapter 与 ExcelAdapter。默认按文件后缀选择，--adapter csv 或 --adapter xlsx 可显式指定主表。--sheet、--bill-sheet、--review-sheet、--returns-sheet 分别指定对应文件的工作表。多页工作簿必须明确选择。CSV 用 UTF-8，可带 BOM，分隔符为逗号，序号按逻辑记录计。第一条非空记录作表头。

只改标题时用 [映射样例](../examples/mapping.json)。JSON 顶层键为 orders、bill、review、returns。每个子对象把精确原始标题映射到 [标准字段](schema.md)。未知字段或不存在的原列报错。重复目标列不择一使用。未识别的额外列保留在选中的原始页。

## 新增本地格式

实现 Adapter.read(path: Path, sheet: str | None = None) -> Table。在源码中把受信任的实现登记进 ADAPTERS，键为小写扩展名。比如，在 adapters.py 末尾增加下面的制表符适配器，即可默认读取 tsv。

```python
class TSVAdapter:
    def read(self, path, sheet=None):
        if sheet not in (None, "TSV"):
            raise ValueError("TSV 只有一个工作表")
        with path.open(encoding="utf-8-sig", newline="") as f:
            return table(path, "TSV", csv.reader(f, delimiter="\t", strict=True))

ADAPTERS["tsv"] = TSVAdapter()
```

Table 包含 source 文件名、sheet 页名、headers 元组和 rows 列表。每行是 (原始序号, 单元格元组)，保留空值、列顺序与原始类型。辅助函数 table 处理空行和长度检查。适配器只读文件，不负责付款判断、物流匹配或发送。schema.convert 统一映射，workflow.reconcile 只接收四类标准记录。不要从订单或 JSON 加载任意代码。可参考 [内存适配器测试](../tests/test_workbench.py)。
