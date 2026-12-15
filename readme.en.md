# Low Price VPS Tracking

Implemented purely with the Python 3 standard library (zero third-party dependencies). This script automatically scans specified budget VPS plans hourly for stock availability and price changes. When criteria are met, it attempts to add the item to the WHMCS cart, create a support ticket, and send push notifications via **Bark**.

## Default Monitoring Targets

The following targets are pre-configured in `config.example.json`:

1. **RackNerd**: Promotional plans under `$20` (`< $20`)
2. **DMIT Eyeball TINY**: `1 vCore / 2GB / 20GB SSD / 1500GB / 2Gbps / $11.90/Monthly` (Monthly `<= $11.90`)
3. **DMIT Annual Plans**: Annual plans under `$40` (`< $40`)
4. **Bandwagon Host (BWH)**: Annual plans under `$50` (`< $50`)

> **Important Note on Cloudflare / CAPTCHA & 2FA**:  
> Login, cart, or ticket submission pages for certain providers (such as DMIT or Bandwagon Host) may occasionally trigger Cloudflare challenges, Turnstile, reCAPTCHA, or 2FA. This script **does not** bypass any anti-bot or human verification mechanisms. If a challenge page is detected, it will immediately halt the current add-to-cart or ticket action and send a direct link via Bark so you can complete it manually.

## Toggle & Configuration Options

You can control switches at any time via `config.json` or CLI arguments:

- **Global Master Switch**: `enabled` (`true`/`false`), or via CLI:
  - `python3 vps_monitor.py --enable` (Enable)
  - `python3 vps_monitor.py --disable` (Disable)
  - `python3 vps_monitor.py --status` (Check current status of all switches)
- **Per-Target Switch**: `targets[].enabled`
- **Action Switches**:
  - `actions.add_to_cart_enabled`: Whether to automatically add matching items to the cart
  - `actions.create_ticket_enabled`: Whether to automatically submit a support ticket (requires configuring `whmcs_accounts` or corresponding environment variables)
  - `actions.action_cooldown_hours`: Cooldown period in hours for the same plan (default: `24` hours to prevent repeated cart additions or ticket spam every hour)
- **Bark Notification Switches**:
  - `notifications.bark.enabled`
  - `notifications.notify_on_restock`
  - `notifications.notify_on_price_change`
  - `notifications.notify_on_ticket_created`

## Pushing to GitHub

```bash
cd /home/z/.gemini/antigravity/scratch/vps-stock-monitor
git remote add origin https://github.com/<your-username>/vps-stock-monitor.git
git branch -M main
git push -u origin main
```

*(Note: `config.json`, `state.json`, `monitor.log`, and `*.tar.gz` are already included in `.gitignore`, ensuring your passwords and Bark keys will not be pushed to GitHub.)*

## Deploying on a VPS (Hourly Checks)

**Option A: Clone from GitHub**

```bash
git clone https://github.com/<your-username>/vps-stock-monitor.git
cd vps-stock-monitor
bash install.sh
```

**Option B: Upload and extract the archive (`vps-stock-monitor.tar.gz`)**

```bash
tar -xzf vps-stock-monitor.tar.gz
cd vps-stock-monitor
bash install.sh
```

Next, edit `config.json` (fill in your Bark `device_key`, WHMCS credentials or environment variables for auto-cart/ticket actions, and specific `cart.php?gid=...` or `pid=...` URLs for DMIT / Bandwagon Host), then test notifications and run a dry run:

```bash
python3 vps_monitor.py --test-bark
python3 vps_monitor.py --dry-run
```

## Running Unit Tests

```bash
python3 -m unittest discover -s tests -v
```