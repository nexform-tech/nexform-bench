[English](release.md) | 简体中文

本文说明一次提交如何变成一个带打包产物的发布。

# 发布与打包

## 什么时候跑

| 触发 | 工作流 | 做什么 |
| --- | --- | --- |
| PR / push | `CI` | 跑 `pytest`，构建 sdist + wheel，安装 wheel 并导入包 |
| push 到 `main` / `master` | `Release` | semantic-release 计算版本、打 tag、建 GitHub Release；`package` 作业构建并上传产物 |

本地 `git commit` 不会发布。只有提交进入默认分支后才触发发布。

## 版本

版本由中心的 `nexform-tech/workflows` 发布作业管理，读取 Conventional
Commit 前缀与 `.releaserc.json`：

- `feat:` -> minor
- `fix:` / `perf:` -> patch
- `chore:` / `docs:` / `test:` -> 单独不会发版

tag 是唯一版本来源。`package` 作业只在**工作区**把 tag 写进
`pyproject.toml` 的 `version` 和 `src/nexform_bench/__init__.py` 的
`__version__`；semantic-release 不会把版本号提交回仓库。`sed` 没匹配到就
直接失败，避免静默构建出旧版本。

## 产物

GitHub Release 会挂两个文件：

- `nexform_bench-<version>.tar.gz` —— 源码分发包，包含 `config/`、`items/`、
  `assets/`、`server/`、`docs/`，解压后就是可运行的测试台源码树。
- `nexform_bench-<version>-py3-none-any.whl` —— Python 包与控制台入口。

## PyPI

本仓库是内部产品，**不发布到 PyPI**：公开包会暴露内部测试台逻辑，还需要单独
配置 trusted publisher。如果以后需要，可参照 `litearm-python` 增加 `publish`
作业（OIDC trusted publishing，不存 API token）。

## 本地复现

```bash
python -m pip install --upgrade build
python -m build
python -m pip install --force-reinstall --no-deps dist/*.whl
python -c "import nexform_bench; print(nexform_bench.__version__)"
```

## 常见失败

- `pyproject.toml` 或 `MANIFEST.in` 坏了：PR 的 `Build the package` 步骤先红，
  tag 不会产生。
- 没有 `new_tag`：`package` 作业跳过，不发布。
- 缺少 Actions 的 `contents: write`：tag 已产生但产物上传失败；修好权限后
  重跑该作业。
