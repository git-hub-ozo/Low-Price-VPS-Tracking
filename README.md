# VPS Hourly Stock & Price Monitor (`vps-stock-monitor`)

纯 Python 3 标准库实现（无第三方依赖），用于每小时自动扫描指定低价 VPS 的库存与价格变动，并在满足条件时尝试加入 WHMCS 购物车、创建工单，以及通过 **Bark** 发送通知。

## 默认监控目标

在 [config.example.json](file:///home/z/.gemini/antigravity/scratch/vps-stock-monitor/config.example.json) 中预设了以下目标：

1. **RackNerd**：`$20` 以下特价机器（`< $20`）
2. **DMIT Eyeball TINY**：`1 vCore / 2GB / 20GB SSD / 1500GB / 2Gbps / $11.90/Monthly`（月付 `<= $11.90`）
3. **DMIT 年付机型**：年付款 `< $40` 的机型
4. **Bandwagon Host (搬瓦工)**：年付款 `< $50` 的机型

> **关于 Cloudflare / 人机验证与 2FA 的重要说明**：  
> 部分商家（如 DMIT 或 Bandwagon Host）的登录、购物车或提交工单页面有时会开启 Cloudflare 质询、Turnstile、reCAPTCHA 或 2FA。本脚本**不会**绕过任何反爬/人机验证；遇到验证页面时会自动停止该次加购或提单动作，并立即通过 Bark 推送直达链接提醒你手动处理。

## 开关选项说明

可以在 `config.json` 或 CLI 参数中随时控制：

- **全局总开关**：`enabled` (`true`/`false`)，或运行：
  - `python3 vps_monitor.py --enable`（开启）
  - `python3 vps_monitor.py --disable`（关闭）
  - `python3 vps_monitor.py --status`（查看当前所有开关状态）
- **分站点开关**：`targets[].enabled`
- **动作开关**：
  - `actions.add_to_cart_enabled`：是否自动加入购物车
  - `actions.create_ticket_enabled`：是否自动创建工单（需配置对应商家的 `whmcs_accounts` 或环境变量）
  - `actions.action_cooldown_hours`：同一套餐动作冷却时间（默认 `24` 小时，避免每小时重复加购/刷工单）
- **Bark 推送开关**：
  - `notifications.bark.enabled`
  - `notifications.notify_on_restock`
  - `notifications.notify_on_price_change`
  - `notifications.notify_on_ticket_created`

## 上传到 GitHub

```bash
cd /home/z/.gemini/antigravity/scratch/vps-stock-monitor
git remote add origin https://github.com/<你的用户名>/vps-stock-monitor.git
git branch -M main
git push -u origin main
```

（注意：`config.json`、`state.json`、`monitor.log` 和 `*.tar.gz` 已写入 `.gitignore`，不会把你的密码和 Bark Key 推送到 GitHub。）

## 在 VPS 上拉取并一键部署（每小时检测）

方式 A：通过 GitHub 仓库拉取：

```bash
git clone https://github.com/<你的用户名>/vps-stock-monitor.git
cd vps-stock-monitor
bash install.sh
```

方式 B：直接上传打包文件 `vps-stock-monitor.tar.gz` 到 VPS 并解压：

```bash
tar -xzf vps-stock-monitor.tar.gz
cd vps-stock-monitor
bash install.sh
```

然后编辑 `config.json`（填入你的 Bark `device_key`、需要自动加购/提单的 WHMCS 账号密码或环境变量，以及 DMIT / Bandwagon Host 具体的 `cart.php?gid=...` 或 `pid=...` 链接），测试推送与空跑：

```bash
python3 vps_monitor.py --test-bark
python3 vps_monitor.py --dry-run
```

## 运行单元测试

```bash
python3 -m unittest discover -s tests -v
```
