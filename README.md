# qwerty

**基于 Git 历史与 AST/libcst 静态分析的 Python 开源项目演化分析工具**

`qwerty` 面向 2026 年《开源软件基础》课程大作业：用 GitPython 读取本地完整克隆的 git 仓库，把提交记录、修复类提交、release tag、AST 指标、公有 API 签名与 z3 等价性验证结果写入 SQLite，并生成 HTML 报告、图表与 CSV。分析对象为 `psf/requests`、`pallets/flask`、`pallets/click`、`Textualize/rich` 四个纯 Python 开源项目。

## 命名说明（课程要求）

按课程要求，项目中的核心实体 / 类 / 数据库表命名为 **qwerty**：

- 包名：`qwerty/`，命令行入口 `python -m qwerty`；
- 核心实体类：`class qwerty`（`qwerty/models.py`），表示一条提交记录；
- SQLite 表：`qwerty`（建表语句 `CREATE TABLE IF NOT EXISTS qwerty` 位于 `qwerty/models.py`）。

## 功能模块

| 模块 | 文件 | 职责 | 使用的开源库 |
| --- | --- | --- | --- |
| 数据模型 | `qwerty/models.py` | `class qwerty` 与全部表结构、SQLite 连接 | sqlite3、dataclasses |
| 采集 | `qwerty/collector.py` | 遍历非合并提交、统计增删行与改动文件、解析 release tag | GitPython、git |
| 静态分析 | `qwerty/analyzer.py` | ast 统计模块/类/函数数、圈复杂度近似值；libcst 提取公有 API 签名并比较相邻版本 | ast、libcst |
| 修复热点 | `qwerty/bugfix.py` | 关键词正则识别修复提交；文件级热点与 diff hunk 函数级热点 | re、pandas |
| 动态追踪 | `qwerty/trace.py` | 给函数加 pysnooper 装饰器记录一次执行轨迹 | pysnooper |
| 等价性验证 | `qwerty/verify.py` | 将单 `return` 表达式函数转为 z3 表达式，判定等价或给出反例 | z3-solver |
| 报告 | `qwerty/report.py` | 聚合统计、绘图、渲染 HTML 与导出 CSV | pandas、matplotlib、jinja2 |
| 命令行 | `qwerty/cli.py` | `collect / analyze / verify / report / run` | argparse |

## 环境与安装

- Python 3.12（本机使用 `python` 创建虚拟环境）
- Git（读取历史与归档 tag 文件）

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

## 准备被分析仓库

数据目录默认是 `qwerty-data`（可用环境变量 `QWERTY_DATA_DIR` 或 `--data-dir` 覆盖），结构如下：

```text
qwerty-data/
  repos/requests  repos/flask  repos/click  repos/rich   # 完整克隆（含全部历史）
  db/qwerty.sqlite3
  reports/
```

```bash
git clone https://github.com/psf/requests.git qwerty-data/repos/requests
git clone https://github.com/pallets/flask.git qwerty-data/repos/flask
git clone https://github.com/pallets/click.git qwerty-data/repos/click
git clone https://github.com/Textualize/rich.git qwerty-data/repos/rich
```

## 运行

```bash
# 一键全流程（采集 → 静态分析 → z3 验证 → 报告）
.venv/Scripts/python.exe -m qwerty run

# 分步执行
.venv/Scripts/python.exe -m qwerty collect   [--repos requests,flask,click,rich]
.venv/Scripts/python.exe -m qwerty analyze   [--max-tags 20]
.venv/Scripts/python.exe -m qwerty verify
.venv/Scripts/python.exe -m qwerty report
```

也可以在 `run` 时指定单个仓库，例如 `--repos requests`。产物写入 `qwerty-data/reports/`：`index.html`、`report_<仓库>.html`（每个仓库一份）、`figures/*.png`、`summary_all.csv` 等 CSV 与 `summary.json` / `pipeline_summary.json`。

## 测试

```bash
.venv/Scripts/python.exe -m pytest -q --cov=qwerty --cov-report=term
```

测试覆盖圈复杂度、signature 提取、修复提交识别、z3 等价性判定、pysnooper 追踪、SQLite 模型，以及用临时 git 仓库跑的端到端集成测试（采集→分析→验证→报告→CLI）。

## 报告与结果

实验文档（《开源软件基础大作业.docx》）与模板位于工作区 `workspace`。项目仓库地址见课程提交文档文末。

## 许可证

本项目采用 MIT 许可证，见 `LICENSE`。第三方依赖的许可证：

- Git —— GPL-2.0（仅作为可执行程序调用）
- GitPython —— BSD-3-Clause
- libcst —— MIT
- z3-solver —— MIT
- PySnooper —— MIT
- pandas —— BSD-3-Clause
- matplotlib —— PSF-based Matplotlib License
- Jinja2 —— BSD-3-Clause
- pytest —— MIT
