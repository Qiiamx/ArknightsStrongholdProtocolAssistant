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

## 分层更新（v0.2.6 起）

安装包拆成三层，发版只发变化的那层：

| 层 | 内容 | 位置 | 体积 | 多久变一次 |
|---|---|---|---|---|
| ① 固定依赖 | Python 运行时、numpy/opencv/onnxruntime/rapidocr、rapidocr 模型 | `_internal/` | ~150 MB | 几个月 |
| ①b 可选依赖 | ortools（求解器） | `extras/`（按需下载） | 23 MB | 几乎不变 |
| ② 核心程序 | `spa_quicklook/*.py` | `app.zip`（zipimport） | **63 KB** | 每次发版 |
| ③ 资源 | `data/*.json` | `data/` | 116 KB | 换季/调整，热更 |

**为什么能这么拆**：`packaging/ASPA.spec` 用 `bootstrap.py` 当入口并把
`spa_quicklook` 排除在 exe 之外，应用代码只存在于 `app.zip` 里；启动器把
`app.zip` 加进 `sys.path`，所以换代码 = 换一个 63 KB 的 zip。

**启动器 `bootstrap.py` 做三件事**

1. 上次下好的 `app.new.zip` → 覆盖 `app.zip`（旧版留 `app.prev.zip` 可回滚）
2. 把 `app.zip`、`extras/` 放进 `sys.path`
3. 后台线程读 release 的 `manifest.json`，比对 `appVersion`；
   `runtimeVersion`（= 依赖清单 + `ASPA.spec` + `bootstrap.py` 的哈希）一致才走增量，
   不一致说明依赖变了，留给完整包更新

**发版产物**（CI 自动构建，同一个 tag 下）

```
ASPA-win-x64.zip        完整包（含 app.zip + data/ + _internal）
ASPA-win-x64.zip.sha256
app.zip                 增量包，只有核心程序
manifest.json           {appVersion, runtimeVersion, appSha256, ...}
ortools-win-x64.zip     可选依赖，用户第一次点「成型」时下载
```

**只在改资源时**：不动版本号、不打 tag，直接改 `spa_quicklook/data/*.json`
里的 `_meta.dataVersion` 并 push 到 `main` —— 客户端启动时按
`library.active()` 那条路自己热更，不下载任何包。

**只在改代码时**：照常打 tag，客户端启动时后台下 63 KB 的 `app.zip`，
下次启动生效（不弹窗、不重启当前实例）。

**依赖变了**（`requirements-build.txt` 改动）：`runtimeVersion` 会变，
客户端检测到不一致就不做增量，走原来的完整包更新流程。

## 本地构建

```powershell
python -m venv .build-venv
.\.build-venv\Scripts\python.exe -m pip install -r packaging\requirements-build.txt
powershell -ExecutionPolicy Bypass -File packaging\build_release.ps1 `
  -Version 0.2.7 -Repo Qiiamx/ArknightsStrongholdProtocolAssistant `
  -PythonExe .\.build-venv\Scripts\python.exe
```

产物：`dist\ASPA-win-x64.zip`、`dist\ASPA-win-x64.zip.sha256`。
