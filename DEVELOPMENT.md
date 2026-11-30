# 开发与发布

## 分支

- `dev`：日常开发，**只在本地提交，不 push 到线上**。
- `main`：发布分支，只接收从 `dev` 合并的发布提交。

## 日常开发

```powershell
git switch dev
# 修改、测试
git add .
git commit -m "..."
```

## 发布

```powershell
git switch main
git pull --ff-only
git merge --no-ff dev
git push origin main

git tag v0.1.3
git push origin v0.1.3
```

推送 `v*` tag 后，Actions 会构建并发布 `ASPA-win-x64.zip` 和 `.sha256`。

发布后回到开发分支，并把 main 合回来，避免长期分叉：

```powershell
git switch dev
git merge main
```

## 资料库（干员盟约 / 特质）

数据在 `spa_quicklook/data/covenants_operators_regulation.json`，打包时会带进 `_internal/spa_quicklook/data/`。
程序启动时从仓库 `main` 拉同名 json（`raw.githubusercontent.com/<repo>/main/spa_quicklook/data/...`），
和本地比较 `_meta.dataVersion`，有新版就问用户要不要更新；用户同意后存到 `%APPDATA%\SPAQuickLook\library.json`，
之后优先用这份（版本更高时）。检测和下载都走「设置 → 更新」里的代理。

换季只要改数据、不用发版：

1. 更新 `covenants_operators_regulation.json`（干员、盟约、`traitType` 等）。
2. 把 `_meta.dataVersion` 改成更大的值（日期即可，如 `2026-12-25`；同一天多次改动用 `2026-12-25.2`）。
3. 提交并 push 到 `main`。用户下次启动会收到更新提示。

注意：结构不能变（`covenants` / `operators` 两个数组，字段名同现有文件），否则会校验失败、按内置数据跑。
软件更新时包里自带当时的 json，所以「软件更新」和「资料库更新」两条路都能拿到最新数据。

## 本地构建

```powershell
python -m venv .build-venv
.\.build-venv\Scripts\python.exe -m pip install -r packaging\requirements-build.txt
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1 `
  -Version 0.2.5 -Repo Qiiamx/ArknightsStrongholdProtocolAssistant `
  -PythonExe .\.build-venv\Scripts\python.exe
```

产物：`dist\ASPA-win-x64.zip`、`dist\ASPA-win-x64.zip.sha256`。
