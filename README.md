# qwerty

基于 Git 历史与 AST/libcst 静态分析的 Python 开源项目演化分析工具。

读取本地 Git 仓库历史，采集提交与 release tag、计算 AST 指标与公有 API 签名变化、统计修复热点、记录 PySnooper 执行轨迹、用 z3 做表达式等价性验证，并生成 HTML 报告、图表与 CSV。默认分析 requests、flask、click、rich 四个项目。

核心数据模型为提交记录实体 `class qwerty` 及其对应的 SQLite 表 `qwerty`，定义见 `qwerty/models.py`。

## 安装

Python 3.12+，并安装 Git。

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## 准备数据

默认数据目录为项目根目录下的 `qwerty-data`，可用环境变量 `QWERTY_DATA_DIR` 或 `--data-dir` 指定：

```bash
git clone https://github.com/psf/requests.git qwerty-data/repos/requests
git clone https://github.com/pallets/flask.git qwerty-data/repos/flask
git clone https://github.com/pallets/click.git qwerty-data/repos/click
git clone https://github.com/Textualize/rich.git qwerty-data/repos/rich
```

## 运行

```bash
# 全流程
.venv/Scripts/python.exe -m qwerty run

# 分步执行
.venv/Scripts/python.exe -m qwerty collect
.venv/Scripts/python.exe -m qwerty analyze [--max-tags 20]
.venv/Scripts/python.exe -m qwerty verify
.venv/Scripts/python.exe -m qwerty report
```

可用 `--repos` 只运行指定仓库，例如 `--repos requests,flask`。产物写入 `reports/`：`index.html`、`report_<仓库>.html`、`figures/*.png`、`summary_all.csv` 等 CSV，以及 `summary.json`。

## 测试

```bash
.venv/Scripts/python.exe -m pytest -q --cov=qwerty --cov-report=term
```

## 许可证

MIT
