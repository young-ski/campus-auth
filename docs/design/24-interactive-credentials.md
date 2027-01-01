# 缺账号/密码时在终端里直接问

- 级别：S3 · 成本：1 天 · 标签：`dx` `config` · 已实现（1.12.1）
- 落点：`commands/_prompt.py`（新）、`config.save_credentials`、`commands/{auth,watch,selfservice,admin,setup}.py`

## 现象

```
C:\Users\YZQ>campus-auth devices
! 缺少必填项: account, password。可运行 `campus-auth init` 生成配置模板，或设 $CAMPUS_AUTH_PASSWORD。
```

新加的 `devices`/`info`/`usage` 全要账号密码，第一次用的人被挡在门口，还得先知道 `setup`
或手编 TOML。而 `setup` 自己已经有一整套问答逻辑，只是没被别的命令复用。

## 决定

1. **问到就用，验证过才存**。密码打错、服务端拒绝 → 什么都不写。只读命令（`status`）
   会问学号但不落盘：它验证不了密码。
2. **只在真终端里问**。`--json`、`--password-stdin`、管道、计划任务一律不问 ——
   脚本最怕命令卡在等输入。
3. **钥匙串优先**，存不进才写明文进配置文件（与 `setup` 同一套规则）。
4. 回写只动 `account` / `password` 两行，用户其他设置原样保留。

## 关键实现点

- `_prompt.can_prompt()` 一处判定"能不能停下来问"，所有命令共用。
- `_prompt.fill()` 把缺的填进 `Config`，返回 `"account"` / `"password"` / `"account+password"`；
  调用方把它挂在 `args._asked` 上，登录成功后再调 `commit()`。
- `commit()`：`credentials.set` 成功则配置里 `password = ""`（顺手清掉旧明文），失败才写明文。
- `save_credentials()` 认 `user` / `pass` 别名：改的是原来那个键，不会在下面多出一行。
- `setup` 改为复用 `_prompt.ask_account/ask_password`（`allow_stdin=True` 保住
  `install.cmd` 的管道用法），删掉自己那份 `_toml_str` / `_ask_*`。

## 失败断言（先红后绿，26 条）

`--json`/管道/`--password-stdin` 不提问；只问缺的那个；`@cmcc` 取前缀；三次填错放弃；
EOF 报"已取消"；拒绝登录不落盘；第二次运行不再问；`already_online` 只记学号不记密码；
别名行原地改写；密码转义；`clear_password` 清明文；`config_target` 三级取值。

## 验收

- 真实终端 `campus-auth devices` → 问学号、问密码 → 成功后写配置并打印「已记到 …」。
- 管道里跑 `login` → 0.2s 内以退出码 2 失败，不等待。
- `install.cmd` 的管道流程不受影响。537 个测试与 ruff 全绿。

## 边界

- 没配 `self_url` 时，问完凭据仍会报「适配层没有自助服务地址」—— 这是配置问题，不是提问逻辑。
- `--config` 指向一个不存在的文件仍然先报「配置文件不存在」：交互式提问只补凭据，不负责
  造配置文件（用 `setup` 或省略 `--config`）。
