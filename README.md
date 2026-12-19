# qwerty

基于 Git 历史与 AST/libcst 静态分析的 Python 开源项目演化分析工具，使用 GitPython、ast、libcst、PySnooper、z3-solver、pandas、matplotlib、jinja2 实现，分析 requests、flask、click、rich 四个 Python 开源项目。

核心数据模型为提交记录实体 `class qwerty` 与其对应的 SQLite 表 `qwerty`（见 `qwerty/models.py`）。

## 许可证

MIT
