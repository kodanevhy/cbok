# CBoK - Career Body of Knowledge

# 安装依赖

宿主机推荐安装Python 3.12.10，配置虚拟环境，在项目根目录执行如下命令。

```shell
  python3 -m venv venv
  source venv/bin/activate
  pip3 install -r requirements.txt
  deactivate
```

# 客户端安装

客户端在生产与日常使用均为**可编辑安装**（不打包分发）：克隆/拷贝代码后在目标环境建 venv、装依赖、可选 `pip install -e .`，无需构建 wheel 等分发包。

一、 本地安装CBoK

部分功能在本地使用时，需要先在本地安装。这会在Python site中创建一个链接指向本地CBoK source。
```shell
  python3 -m site
  pip3 install -e .
```

二、生成配置文件

部分功能需要先声明配置，例如邮箱，用户应该尽量配置。若用户充分了解代码并明确暂时不需要相关功能，请将以下命令生成的 section 配置块整体注释掉，以不妨碍运行。
```shell
  python3 tools/generate_conf.py
```

# CodeGuard 个人评审收件箱

CodeGuard 通过 Django ORM 使用 CBoK 已配置的 MySQL / MariaDB 数据库。首次启用前，在 CBoK 项目目录用现有虚拟环境执行 `venv/bin/python manage.py migrate codeguard`。只需执行 CodeGuard 的迁移。

`cbok codeguard watch --open` 在前台监听 `zvf/zsvirt` 和 `zvf/zsvirt-utility` 的开放 MR。首次扫描后打开本机报告，之后每轮完成等 10 分钟再查。按 Ctrl+C 停止。查看新结果时刷新报告页。启动 CBoK 服务不会自动监听。

```shell
cbok codeguard scan --open                         # 单次 AI 初审
cbok codeguard scan --git-only                     # 仅做 Git 归属匹配
cbok codeguard watch --interval 600 --no-notify    # 只更新报告
cbok codeguard report --open                       # 查看最新报告，跳过 GitLab 和 Codex
cbok codeguard feedback 12 confirmed               # 将 12 换成报告里的评审编号
cbok codeguard replay 'zvf/zsvirt-utility!165' --open
cbok codeguard report --replay --open              # 查看上次历史回放
```

macOS 需要登录后自动监听时，可在个人 LaunchAgent 里用 `cbok` 的绝对路径执行 `codeguard scan --notify`，设置 `RunAtLoad` 为真、`StartInterval` 为 600 秒。启动前先退出同一目录的前台监听。后台运行时通过 `cbok codeguard report --open` 查看结果。

- 根据 CBoK 的工作区配置定位 `zs/zstack-workspace`。需要 Git、Node.js 18+、已构建的 `zstack-dev-mcp/dist` 和工作区 `.mcp.json` 中的 zdev 配置。该文件不存在时读取 `~/.codex/config.toml`。GitLab 和 Jira 仅读取数据。
- 跳过自己发起的 MR。按 MR 基线上的 Git 最后修改人邮箱匹配旧行，同时检查 Python、Java 同函数内的相关改动。浅克隆或本地缺少基线时读取 GitLab blame。可重复指定 `--project group/repo` 和 `--email` 补充历史邮箱。跨函数影响、重写历史和轮询间隔内合入的 MR 都可能漏掉。
- 默认调用已登录的 Codex CLI，消耗当前账号额度。发送命中的代码片段、提交信息、MR 标题与描述、关联 Jira 标题供分析。代码内容未经通用脱敏。使用 `scan --git-only` 或 `replay --git-only` 可跳过 Jira 和 Codex。
- macOS 监听时仅对 AI 能指出具体回归场景、且引用的增删行可核实的 MR 提醒。按基线、提交和目标分支去重。待确认、AI 失败及未发现问题的 MR 留在报告中。单次扫描用 `--notify` 开启提醒。回放不发提醒。
- 实时和回放分别使用 `docs/cache/codeguard/` 下的 `live.json`、`replay.json` 和同名 HTML。首次读取各自的旧 JSON 时导入数据库。之后以数据库为准，删除导出文件后可用 `report` 重建。数据库不可用时仍可打开已有本地报告，扫描与提醒暂停。旧独立版只写文件，迁移后应停用。不同的 `--out` 目录对应独立收件箱，相对路径以工作区为准。
- `codeguard_mr` 保存项目与 MR，`codeguard_hit` 保存命中行、原提交和代码片段，`codeguard_review` 按版本和证据保存评审，`codeguard_notification` 记录已提交到系统的提醒。数据库和报告均含内部代码，应限制访问权限。
- `codeguard_feedback` 为每个评审编号保留一条人工判断，状态支持 `confirmed`（确认问题）、`false-positive`（误报）、`fixed`（已修复）。新版本使用新的评审编号。反馈仅写入 CBoK，不会评论或修改 MR。指定过 `--out` 时，反馈命令也应使用同一目录。
- `codeguard_scan` 记录每轮扫描次数统计，报告显示本轮调用 Codex 的次数及复用的评审数。统计真实扫描时排除 `imported` 为真的迁移行，按 `mode` 区分实时和回放。每轮的 MR 总数包含重复出现的 MR，不能直接累加为去重数量。
- 复用未变更的分析，每轮重试分析失败的条目。用 `--refresh` 重新检查全部改动及命中的 AI 结论。扫描不完整、AI 或提醒失败时单次命令返回非零，持续监听会输出错误并继续下一轮。

# 服务端开发调试步骤

一、迁移数据库

如果没有数据库，可以使用Docker创建：
```shell
  docker run -d --name mariadb -e MYSQL_ROOT_PASSWORD=000000 -e MYSQL_DATABASE=cbok -p 3306:3306 -v mariadb_data:/var/lib/mysql mariadb:11.3
```

示例如下，执行命令后会在对应的app目录下生成`migrations`文件夹
```shell
  python3 manage.py makemigrations user
  python3 manage.py makemigrations <其他app...>
```

迁移进数据库命令如下，如果迁移失败，请删除所有app下的`migrations`文件夹重试。
```shell
  python3 manage.py migrate
```

二、运行服务

```shell
  python3 manage.py runserver --noreload
```

# 服务端上线步骤

TODO
