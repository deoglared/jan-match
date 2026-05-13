#!/bin/bash
set -e

VPS_USER="ubuntu"
VPS_IP="160.16.69.156"
APP_DIR="/home/ubuntu/jan-match"
LOCAL_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "================================================"
echo "  JAN-Match デプロイ開始"
echo "================================================"

# ── 1. ファイル転送 ──────────────────────────────
echo ""
echo "[1/5] ファイル転送中..."
rsync -av \
  --exclude='venv' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='.env' \
  --exclude='credentials.json' \
  --exclude='data' \
  "$LOCAL_DIR/" "$VPS_USER@$VPS_IP:$APP_DIR/"

echo "→ .env 転送中..."
scp "$LOCAL_DIR/.env" "$VPS_USER@$VPS_IP:$APP_DIR/"

if [ -f "$LOCAL_DIR/credentials.json" ]; then
  echo "→ credentials.json 転送中..."
  scp "$LOCAL_DIR/credentials.json" "$VPS_USER@$VPS_IP:$APP_DIR/"
fi

# ── 2. VPS側セットアップ ─────────────────────────
echo ""
echo "[2/5] VPS環境構築中..."
ssh "$VPS_USER@$VPS_IP" bash << 'ENDSSH'
set -e
APP_DIR="/home/ubuntu/jan-match"

# 必要パッケージ確認・インストール
echo "→ パッケージ確認..."
sudo apt install -y python3.11 python3.11-venv python3-pip nginx certbot python3-certbot-nginx 2>/dev/null

# データディレクトリ作成
mkdir -p "$APP_DIR/data"

# Python仮想環境
echo "→ Python環境構築..."
cd "$APP_DIR"
python3.11 -m venv venv
source venv/bin/activate
pip install --quiet -r requirements.txt
pip install --quiet gunicorn

echo "✓ Python環境 完了"
ENDSSH

# ── 3. systemd サービス ──────────────────────────
echo ""
echo "[3/5] systemd サービス設定中..."
ssh "$VPS_USER@$VPS_IP" bash << 'ENDSSH'
sudo tee /etc/systemd/system/jan-match.service > /dev/null << 'EOF'
[Unit]
Description=JAN-Match Flask App
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/jan-match
ExecStart=/home/ubuntu/jan-match/venv/bin/gunicorn \
    -w 2 \
    -b 127.0.0.1:8080 \
    --timeout 120 \
    --access-logfile /home/ubuntu/jan-match/access.log \
    --error-logfile /home/ubuntu/jan-match/error.log \
    app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable jan-match
sudo systemctl restart jan-match
sleep 2
sudo systemctl status jan-match --no-pager
echo "✓ systemd 完了"
ENDSSH

# ── 4. nginx 設定 ────────────────────────────────
echo ""
echo "[4/5] nginx 設定中..."
ssh "$VPS_USER@$VPS_IP" bash << 'ENDSSH'
sudo tee /etc/nginx/sites-available/jan-match > /dev/null << 'EOF'
server {
    listen 80;
    server_name jan-match.site www.jan-match.site;

    client_max_body_size 10M;

    location / {
        proxy_pass         http://127.0.0.1:8080;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Real-IP         $remote_addr;
        proxy_set_header   X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_read_timeout 120;
    }
}
EOF

sudo ln -sf /etc/nginx/sites-available/jan-match /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
echo "✓ nginx 完了"
ENDSSH

# ── 5. 完了 ─────────────────────────────────────
echo ""
echo "================================================"
echo "  デプロイ完了！"
echo "================================================"
echo ""
echo "  IPアドレスで確認: http://160.16.69.156"
echo ""
echo "  次のステップ:"
echo "  1. お名前.com でDNSを設定 (A: jan-match.site → 160.16.69.156)"
echo "  2. DNS反映後(〜24h)にSSLを設定:"
echo "     ssh ubuntu@160.16.69.156"
echo "     sudo certbot --nginx -d jan-match.site -d www.jan-match.site"
echo ""
